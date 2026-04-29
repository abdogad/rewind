from __future__ import annotations

import logging
import time

from .config import Config
from .crypto import KeyMaterial
from .db import DB
from .embeddings import run_embed_batch
from .ocr import run_ocr_batch

log = logging.getLogger(__name__)


def worker_loop(cfg: Config, db: DB, key: KeyMaterial, stop_event=None) -> None:
    log.info("worker loop starting")
    backoff = 1.0
    while True:
        if stop_event is not None and stop_event.is_set():
            break
        try:
            ocr_done = run_ocr_batch(cfg, db, key, batch=8)
            emb_done = run_embed_batch(cfg, db, batch=16)
        except Exception:
            log.exception("worker iteration failed")
            ocr_done = emb_done = 0

        if ocr_done == 0 and emb_done == 0:
            sleep_for = min(backoff, 30.0)
            backoff = min(backoff * 1.5, 30.0)
        else:
            backoff = 1.0
            sleep_for = 0.1

        if stop_event is not None:
            if stop_event.wait(sleep_for):
                break
        else:
            time.sleep(sleep_for)
