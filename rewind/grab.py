"""Screen capture backends.

Priority order (auto-detected at startup):
  1. PipeWire via xdg-desktop-portal ScreenCast  — persistent stream, ~1ms/frame
  2. spectacle --background                       — subprocess per frame, ~550ms
  3. grim                                         — wlroots Wayland, ~80ms
  4. gnome-screenshot -f                          — GNOME Wayland
  5. mss                                          — X11 fallback

The PipeWire backend opens one portal session (may show a one-time KDE
permission dialog) and then streams frames into a shared buffer that the
capture loop reads from without any subprocess overhead.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import threading
from typing import Optional

from PIL import Image

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

class ScreenGrabber:
    """Unified grabber. Call grab() to get the latest PIL Image."""

    def grab(self) -> Image.Image:
        raise NotImplementedError

    def close(self) -> None:
        pass


def make_grabber() -> ScreenGrabber:
    """Detect environment and return the best available grabber."""
    is_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    if is_wayland:
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
        # Try PipeWire portal first (fastest; works on KDE, GNOME, etc.)
        try:
            g = PipeWireGrabber()
            g._start()
            log.info("screenshot backend: PipeWire portal")
            return g
        except Exception as exc:
            log.info("PipeWire backend unavailable (%s); trying subprocess fallback", exc)

        if "KDE" in desktop and shutil.which("spectacle"):
            log.info("screenshot backend: spectacle")
            return SpectacleGrabber()
        if shutil.which("grim"):
            log.info("screenshot backend: grim")
            return GrimGrabber()
        if shutil.which("gnome-screenshot"):
            log.info("screenshot backend: gnome-screenshot")
            return GnomeGrabber()
        log.warning(
            "Wayland detected but no native screenshot tool found; "
            "falling back to mss (may produce black frames). "
            "Install spectacle (KDE) or grim (wlroots)."
        )
    log.info("screenshot backend: mss (X11)")
    return MssGrabber()


# ---------------------------------------------------------------------------
# PipeWire backend
# ---------------------------------------------------------------------------

class PipeWireGrabber(ScreenGrabber):
    """
    Opens an xdg-desktop-portal ScreenCast session once, streams frames via
    PipeWire + GStreamer into a shared numpy array. grab() is a near-zero-cost
    memory read — no subprocess, no IPC per frame.
    """

    def __init__(self) -> None:
        self._frame: Optional[bytes] = None   # raw RGB bytes
        self._frame_wh: tuple[int, int] = (0, 0)
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._pipeline = None
        self._thread: Optional[threading.Thread] = None
        self._gloop = None
        self._stop = threading.Event()
        self._session_handle: Optional[str] = None

    def _start(self) -> None:
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst, GLib
        import dbus
        import dbus.mainloop.glib

        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        Gst.init(None)

        node_id, pw_fd = self._open_portal_session()

        # Build GStreamer pipeline
        pipe_str = (
            f"pipewiresrc fd={pw_fd} path={node_id} "
            f"do-timestamp=true keepalive-time=1000 resend-last=true ! "
            f"videoconvert ! video/x-raw,format=RGB ! "
            f"appsink name=sink max-buffers=1 drop=true emit-signals=true sync=false"
        )
        pipeline = Gst.parse_launch(pipe_str)
        sink = pipeline.get_by_name("sink")

        def on_sample(appsink):
            sample = appsink.emit("pull-sample")
            if not sample:
                return Gst.FlowReturn.OK
            buf = sample.get_buffer()
            caps = sample.get_caps()
            st = caps.get_structure(0)
            w, h = st.get_value("width"), st.get_value("height")
            ok, mi = buf.map(Gst.MapFlags.READ)
            if ok:
                raw = bytes(mi.data)
                buf.unmap(mi)
                with self._lock:
                    self._frame = raw
                    self._frame_wh = (w, h)
                self._ready.set()
            return Gst.FlowReturn.OK

        sink.connect("new-sample", on_sample)
        self._pipeline = pipeline
        self._gloop = GLib.MainLoop()

        def run_glib():
            pipeline.set_state(Gst.State.PLAYING)
            self._gloop.run()
            pipeline.set_state(Gst.State.NULL)

        self._thread = threading.Thread(target=run_glib, name="pipewire-glib", daemon=True)
        self._thread.start()

        # Wait for at least one frame (up to 8s)
        if not self._ready.wait(timeout=8):
            self._gloop.quit()
            raise RuntimeError("PipeWire stream produced no frames within 8s")

    def _open_portal_session(self) -> tuple[int, int]:
        """Run the xdg-desktop-portal ScreenCast handshake. Returns (node_id, pw_fd)."""
        import random, string
        import dbus
        from gi.repository import GLib

        bus = dbus.SessionBus()
        portal = bus.get_object("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop")
        screencast = dbus.Interface(portal, "org.freedesktop.portal.ScreenCast")

        raw_sender = bus.get_unique_name()
        sender = raw_sender.lstrip(":").replace(".", "_")

        def make_token() -> str:
            return "".join(random.choices(string.ascii_lowercase, k=10))

        def wait_response(token: str, timeout: int = 20) -> dict:
            handle_path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
            result: dict = {}
            loop = GLib.MainLoop()

            def on_response(response, results, **_):
                result["response"] = int(response)
                result["results"] = {str(k): v for k, v in results.items()}
                loop.quit()

            sub = bus.add_signal_receiver(
                on_response, "Response", "org.freedesktop.portal.Request", path=handle_path
            )
            GLib.timeout_add(timeout * 1000, loop.quit)
            loop.run()
            sub.remove()
            if not result:
                raise RuntimeError("portal response timed out")
            if result["response"] != 0:
                raise RuntimeError(f"portal request denied (response={result['response']})")
            return result["results"]

        # CreateSession
        t1, st = make_token(), make_token()
        screencast.CreateSession(
            dbus.Dictionary({"handle_token": t1, "session_handle_token": st}, "sv")
        )
        r = wait_response(t1)
        session_handle = r["session_handle"]
        self._session_handle = session_handle

        # SelectSources — monitor only, no UI prompt on KDE if already granted
        t2 = make_token()
        screencast.SelectSources(
            session_handle,
            dbus.Dictionary({"handle_token": t2, "types": dbus.UInt32(1), "multiple": False}, "sv"),
        )
        wait_response(t2)

        # Start — may show a one-time permission dialog
        t3 = make_token()
        screencast.Start(
            session_handle, "",
            dbus.Dictionary({"handle_token": t3}, "sv"),
        )
        r = wait_response(t3, timeout=30)

        streams = r["streams"]
        node_id = int(streams[0][0])

        pw_fd_obj = screencast.OpenPipeWireRemote(session_handle, dbus.Dictionary({}, "sv"))
        pw_fd = pw_fd_obj.take()
        return node_id, pw_fd

    def grab(self) -> Image.Image:
        self._ready.wait(timeout=3)
        with self._lock:
            raw = self._frame
            w, h = self._frame_wh
        if raw is None or w == 0:
            raise RuntimeError("no frame available yet")
        import numpy as np
        arr = np.frombuffer(raw, dtype="uint8").reshape(h, w, 3)
        return Image.fromarray(arr, "RGB")

    def close(self) -> None:
        if self._gloop is not None:
            self._gloop.quit()
        if self._thread is not None:
            self._thread.join(timeout=3)


# ---------------------------------------------------------------------------
# Subprocess backends (fallbacks)
# ---------------------------------------------------------------------------

class SpectacleGrabber(ScreenGrabber):
    def grab(self) -> Image.Image:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            path = f.name
        try:
            subprocess.run(
                ["spectacle", "--background", "--nonotify", "--fullscreen", "--output", path],
                capture_output=True, timeout=8, check=True,
            )
            return Image.open(path).convert("RGB")
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass


class GrimGrabber(ScreenGrabber):
    def grab(self) -> Image.Image:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            path = f.name
        try:
            subprocess.run(["grim", path], capture_output=True, timeout=8, check=True)
            return Image.open(path).convert("RGB")
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass


class GnomeGrabber(ScreenGrabber):
    def grab(self) -> Image.Image:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            path = f.name
        try:
            subprocess.run(
                ["gnome-screenshot", "-f", path],
                capture_output=True, timeout=8, check=True,
            )
            return Image.open(path).convert("RGB")
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass


class MssGrabber(ScreenGrabber):
    def grab(self) -> Image.Image:
        import mss as _mss
        with _mss.MSS() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            shot = sct.grab(mon)
            return Image.frombytes("RGB", shot.size, shot.rgb)
