from __future__ import annotations

import io
import logging
from pathlib import Path

from PIL import Image

from .config import Config
from .crypto import KeyMaterial
from .db import DB

log = logging.getLogger(__name__)


def _load_image(cfg: Config, key: KeyMaterial, rel: str) -> Image.Image:
    path = cfg.data_dir / rel
    token = path.read_bytes()
    plain = key.fernet.decrypt(token)
    return Image.open(io.BytesIO(plain))


def run_ocr_batch(cfg: Config, db: DB, key: KeyMaterial, batch: int = 8) -> int:
    try:
        import pytesseract
    except ImportError:  # pragma: no cover
        log.warning("pytesseract not installed; skipping OCR")
        return 0

    rows = db.pending_ocr(limit=batch)
    if not rows:
        return 0
    done = 0
    for row in rows:
        try:
            img = _load_image(cfg, key, row["image_path"])
            text = pytesseract.image_to_string(img)
            db.set_ocr(int(row["id"]), text.strip())
            done += 1
        except Exception:
            log.exception("OCR failed for frame %s", row["id"])
            db.set_ocr(int(row["id"]), "")
    return done
