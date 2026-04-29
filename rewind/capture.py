from __future__ import annotations

import io
import logging
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import imagehash
from PIL import Image

from .active_window import active_window
from .config import Config
from .crypto import KeyMaterial
from .db import DB

log = logging.getLogger(__name__)

# Resolved once at import time so we don't pay the detection cost every frame.
_GRAB_BACKEND: str | None = None


def _detect_backend() -> str:
    """Pick the best available screenshot backend for the current environment."""
    is_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    if is_wayland:
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
        if "KDE" in desktop and shutil.which("spectacle"):
            return "spectacle"
        if shutil.which("grim"):
            return "grim"
        if shutil.which("gnome-screenshot"):
            return "gnome-screenshot"
        # Last resort: try X11 via mss anyway (works on some Wayland setups with XWayland)
        log.warning("Wayland detected but no native screenshot tool found; falling back to mss (may produce black frames). Install spectacle (KDE) or grim (wlroots).")
    return "mss"


def _get_backend() -> str:
    global _GRAB_BACKEND
    if _GRAB_BACKEND is None:
        _GRAB_BACKEND = _detect_backend()
        log.info("screenshot backend: %s", _GRAB_BACKEND)
    return _GRAB_BACKEND


def _grab_primary() -> Image.Image:
    backend = _get_backend()
    if backend == "spectacle":
        return _grab_spectacle()
    if backend == "grim":
        return _grab_grim()
    if backend == "gnome-screenshot":
        return _grab_gnome()
    return _grab_mss()


def _grab_mss() -> Image.Image:
    import mss as _mss
    with _mss.MSS() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        shot = sct.grab(mon)
        return Image.frombytes("RGB", shot.size, shot.rgb)


def _grab_spectacle() -> Image.Image:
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


def _grab_grim() -> Image.Image:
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


def _grab_gnome() -> Image.Image:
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


def _hamming(a: str, b: str) -> int:
    try:
        return imagehash.hex_to_hash(a) - imagehash.hex_to_hash(b)
    except Exception:
        return 64


def _resize(img: Image.Image, max_width: int) -> Image.Image:
    if max_width <= 0 or img.width <= max_width:
        return img
    ratio = max_width / img.width
    return img.resize((max_width, int(img.height * ratio)), Image.LANCZOS)


def _is_blocked(blocklist: list[str], app: str | None, title: str | None) -> bool:
    needle = " ".join(filter(None, [app, title])).lower()
    if not needle:
        return False
    return any(b.lower() in needle for b in blocklist)


def capture_loop(cfg: Config, db: DB, key: KeyMaterial, stop_event=None) -> None:
    cfg.frames_dir.mkdir(parents=True, exist_ok=True)
    log.info("capture loop starting (interval=%.2fs)", cfg.capture_interval)
    last_phash = db.latest_phash()

    while True:
        if stop_event is not None and stop_event.is_set():
            break
        loop_start = time.monotonic()
        try:
            if not cfg.pause_flag.exists():
                _capture_once(cfg, db, key, last_phash_ref=[last_phash])
                latest = db.latest_phash()
                if latest:
                    last_phash = latest
        except Exception:
            log.exception("capture iteration failed")
        elapsed = time.monotonic() - loop_start
        sleep_for = max(0.1, cfg.capture_interval - elapsed)
        if stop_event is not None:
            if stop_event.wait(sleep_for):
                break
        else:
            time.sleep(sleep_for)


def _capture_once(cfg: Config, db: DB, key: KeyMaterial, last_phash_ref: list[str | None]) -> None:
    app, title = active_window()
    if _is_blocked(cfg.app_blocklist, app, title):
        log.debug("skipping blocked window: %s / %s", app, title)
        return

    img = _grab_primary()
    img = _resize(img, cfg.max_width)
    phash = str(imagehash.phash(img))

    last = last_phash_ref[0]
    if last and _hamming(last, phash) <= cfg.dedup_phash_threshold:
        log.debug("dedup: phash too similar to previous (d<=%d)", cfg.dedup_phash_threshold)
        return

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=cfg.jpeg_quality, optimize=True)
    plain = buf.getvalue()
    token = key.fernet.encrypt(plain)

    ts = time.time()
    rel = _frame_path(cfg.frames_dir, ts)
    rel.parent.mkdir(parents=True, exist_ok=True)
    rel.write_bytes(token)

    db.insert_frame(
        captured_at=ts,
        image_path=str(rel.relative_to(cfg.data_dir)),
        phash=phash,
        width=img.width,
        height=img.height,
        app_name=app,
        window_title=title,
    )
    last_phash_ref[0] = phash
    log.debug("captured frame -> %s (%dx%d)", rel.name, img.width, img.height)


def _frame_path(frames_dir: Path, ts: float) -> Path:
    t = time.gmtime(ts)
    sub = frames_dir / f"{t.tm_year:04d}" / f"{t.tm_mon:02d}" / f"{t.tm_mday:02d}"
    name = f"{int(ts*1000)}-{secrets.token_hex(4)}.bin"
    return sub / name
