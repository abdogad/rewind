from __future__ import annotations

import logging
from typing import Optional

import numpy as np

from .config import Config
from .db import DB

log = logging.getLogger(__name__)

_model = None
_model_name: Optional[str] = None


def have_embeddings() -> bool:
    try:
        import sentence_transformers  # noqa: F401
        return True
    except ImportError:
        return False


def get_model(model_name: str):
    """Lazy-load the sentence-transformers model. Returns None if the dep is missing."""
    global _model, _model_name
    if _model is not None and _model_name == model_name:
        return _model
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        log.info("sentence-transformers not installed; semantic search disabled")
        return None
    log.info("loading embedding model %s", model_name)
    _model = SentenceTransformer(model_name)
    _model_name = model_name
    return _model


def encode(texts: list[str], model_name: str) -> np.ndarray | None:
    model = get_model(model_name)
    if model is None:
        return None
    vecs = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    return np.asarray(vecs, dtype=np.float32)


def run_embed_batch(cfg: Config, db: DB, batch: int = 16) -> int:
    rows = db.pending_embeddings(limit=batch)
    if not rows:
        return 0

    if not have_embeddings():
        with db.tx():
            for row in rows:
                db.set_embedding(int(row["id"]), None)
        return len(rows)

    texts = [(row["ocr_text"] or "").strip() for row in rows]
    non_empty_set = {i for i, t in enumerate(texts) if t}
    if non_empty_set:
        vecs = encode([texts[i] for i in sorted(non_empty_set)], cfg.embedding_model)
    else:
        vecs = None
    # Single transaction: ~16 fsync events become 1.
    with db.tx():
        j = 0
        for i, row in enumerate(rows):
            if vecs is not None and i in non_empty_set:
                blob = vecs[j].tobytes()
                j += 1
                db.set_embedding(int(row["id"]), blob)
            else:
                db.set_embedding(int(row["id"]), None)
    return len(rows)
