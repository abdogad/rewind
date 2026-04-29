from __future__ import annotations

import io
import logging
import secrets
import time
from pathlib import Path

import imagehash
from PIL import Image

from .active_window import active_window
from .config import Config
from .crypto import KeyMaterial
from .db import DB
from .grab import ScreenGrabber, make_grabber

log = logging.getLogger(__name__)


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

    grabber = make_grabber()
    last_phash = db.latest_phash()

    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            loop_start = time.monotonic()
            try:
                if not cfg.pause_flag.exists():
                    _capture_once(cfg, db, key, grabber, last_phash_ref=[last_phash])
                    latest = db.latest_phash()
                    if latest:
                        last_phash = latest
            except Exception:
                log.exception("capture iteration failed")
            elapsed = time.monotonic() - loop_start
            sleep_for = max(0.05, cfg.capture_interval - elapsed)
            if stop_event is not None:
                if stop_event.wait(sleep_for):
                    break
            else:
                time.sleep(sleep_for)
    finally:
        grabber.close()


def _capture_once(
    cfg: Config, db: DB, key: KeyMaterial,
    grabber: ScreenGrabber, last_phash_ref: list[str | None],
) -> None:
    app, title = active_window()
    if _is_blocked(cfg.app_blocklist, app, title):
        log.debug("skipping blocked window: %s / %s", app, title)
        return

    img = grabber.grab()
    img = _resize(img, cfg.max_width)
    phash = str(imagehash.phash(img))

    last = last_phash_ref[0]
    if last and _hamming(last, phash) <= cfg.dedup_phash_threshold:
        log.debug("dedup: phash too similar to previous (d<=%d)", cfg.dedup_phash_threshold)
        return

    buf = io.BytesIO()
    # WebP at quality 55 is ~half the size of JPEG q=70 with comparable visual quality.
    img.save(buf, format="WEBP", quality=55, method=4)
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
