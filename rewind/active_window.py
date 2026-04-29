"""Best-effort active-window detection.

Returns (app_name, window_title) tuples; either component may be None.
Cross-platform support is intentionally lazy: failures fall back to (None, None)
so capture can keep running on any OS without extra setup.
"""
from __future__ import annotations

import shutil
import subprocess
import sys


def active_window() -> tuple[str | None, str | None]:
    try:
        if sys.platform == "darwin":
            return _macos()
        if sys.platform.startswith("linux"):
            return _linux()
        if sys.platform == "win32":
            return _windows()
    except Exception:
        pass
    return None, None


def _macos() -> tuple[str | None, str | None]:
    script = (
        'tell application "System Events"\n'
        '  set frontApp to name of first application process whose frontmost is true\n'
        '  try\n'
        '    set frontWin to name of front window of (first application process whose frontmost is true)\n'
        '  on error\n'
        '    set frontWin to ""\n'
        '  end try\n'
        '  return frontApp & "||" & frontWin\n'
        'end tell'
    )
    out = subprocess.run(
        ["osascript", "-e", script], capture_output=True, text=True, timeout=2
    )
    if out.returncode != 0:
        return None, None
    parts = out.stdout.strip().split("||", 1)
    app = parts[0] or None
    title = (parts[1] if len(parts) > 1 else "") or None
    return app, title


def _linux() -> tuple[str | None, str | None]:
    if not shutil.which("xdotool"):
        return None, None
    try:
        wid = subprocess.run(
            ["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=2
        ).stdout.strip()
        if not wid:
            return None, None
        title = subprocess.run(
            ["xdotool", "getwindowname", wid], capture_output=True, text=True, timeout=2
        ).stdout.strip() or None
        cls = subprocess.run(
            ["xdotool", "getwindowclassname", wid],
            capture_output=True, text=True, timeout=2,
        ).stdout.strip() or None
        return cls, title
    except Exception:
        return None, None


def _windows() -> tuple[str | None, str | None]:
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None, None
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None, None
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value or None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    app = None
    try:
        import psutil  # type: ignore
        app = psutil.Process(pid.value).name()
    except Exception:
        pass
    return app, title
