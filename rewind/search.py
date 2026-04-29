from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

from .config import Config
from .db import DB
from .embeddings import encode, have_embeddings

log = logging.getLogger(__name__)


@dataclass
class Hit:
    frame_id: int
    captured_at: float
    app_name: str | None
    window_title: str | None
    score: float
    snippet: str | None
    mode: str  # "fts" or "semantic"


def _escape_fts(query: str) -> str:
    """Escape user query for FTS5: quote each token, drop non-printables."""
    tokens = [t for t in query.replace('"', " ").split() if t]
    if not tokens:
        return '""'
    return " ".join(f'"{t}"' for t in tokens)


def keyword_search(db: DB, query: str, limit: int = 50) -> list[Hit]:
    rows = db.fts_search(_escape_fts(query), limit=limit)
    return [
        Hit(
            frame_id=int(r["id"]),
            captured_at=float(r["captured_at"]),
            app_name=r["app_name"],
            window_title=r["window_title"],
            score=0.0,
            snippet=r["snippet"],
            mode="fts",
        )
        for r in rows
    ]


def semantic_search(cfg: Config, db: DB, query: str, limit: int = 50) -> list[Hit]:
    if not have_embeddings():
        return []
    qvec = encode([query], cfg.embedding_model)
    if qvec is None:
        return []
    q = qvec[0]

    rows = db.all_embeddings()
    if not rows:
        return []

    vecs = []
    ids = []
    for r in rows:
        blob = r["embedding"]
        if blob is None:
            continue
        try:
            vecs.append(np.frombuffer(blob, dtype=np.float32))
            ids.append(int(r["id"]))
        except Exception:
            continue
    if not vecs:
        return []
    M = np.vstack(vecs)
    # Embeddings are already L2-normalized -> cosine similarity == dot.
    scores = M @ q
    top = np.argsort(-scores)[:limit]

    hits: list[Hit] = []
    for idx in top:
        fid = ids[int(idx)]
        frame = db.get_frame(fid)
        if frame is None:
            continue
        text = (frame["ocr_text"] or "").strip().replace("\n", " ")
        snippet = (text[:200] + "…") if len(text) > 200 else text
        hits.append(Hit(
            frame_id=fid,
            captured_at=float(frame["captured_at"]),
            app_name=frame["app_name"],
            window_title=frame["window_title"],
            score=float(scores[int(idx)]),
            snippet=snippet,
            mode="semantic",
        ))
    return hits


def search(cfg: Config, db: DB, query: str, limit: int = 50) -> list[Hit]:
    """Hybrid: try semantic first if available, fall back to keyword."""
    if have_embeddings():
        sem = semantic_search(cfg, db, query, limit=limit)
        if sem:
            return sem
    return keyword_search(db, query, limit=limit)
