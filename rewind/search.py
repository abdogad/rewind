from __future__ import annotations

import logging
import threading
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


# Module-level embedding-matrix cache. Re-vstacking thousands of fp32 blobs on
# every query is wasteful when the only thing that changes between queries is
# usually a handful of newly-embedded frames at the tail.
class _EmbCache:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.matrix: np.ndarray | None = None  # shape (N, D)
        self.ids: np.ndarray | None = None     # shape (N,) int64
        self.last_id: int = 0

    def invalidate(self) -> None:
        with self.lock:
            self.matrix = None
            self.ids = None
            self.last_id = 0

    def refresh(self, db: DB) -> tuple[np.ndarray | None, np.ndarray | None]:
        with self.lock:
            # If purge ran (max id went down) we'd miss it. Detect and rebuild.
            current_max = db.max_frame_id()
            if self.matrix is not None and current_max < self.last_id:
                self.matrix = None
                self.ids = None
                self.last_id = 0

            new_rows = db.embeddings_after(self.last_id)
            if not new_rows and self.matrix is not None:
                return self.matrix, self.ids

            new_vecs: list[np.ndarray] = []
            new_ids: list[int] = []
            for r in new_rows:
                blob = r["embedding"]
                if blob is None:
                    continue
                try:
                    new_vecs.append(np.frombuffer(blob, dtype=np.float32))
                    new_ids.append(int(r["id"]))
                except Exception:
                    continue

            if not new_vecs and self.matrix is None:
                return None, None

            if new_vecs:
                added = np.stack(new_vecs)
                added_ids = np.asarray(new_ids, dtype=np.int64)
                if self.matrix is None:
                    self.matrix = added
                    self.ids = added_ids
                else:
                    self.matrix = np.vstack([self.matrix, added])
                    self.ids = np.concatenate([self.ids, added_ids])
                self.last_id = int(self.ids[-1])
            return self.matrix, self.ids


_emb_cache = _EmbCache()


def invalidate_embedding_cache() -> None:
    """Call this after purges or other bulk DB mutations."""
    _emb_cache.invalidate()


def semantic_search(cfg: Config, db: DB, query: str, limit: int = 50) -> list[Hit]:
    if not have_embeddings():
        return []
    qvec = encode([query], cfg.embedding_model)
    if qvec is None:
        return []
    q = qvec[0]

    matrix, ids = _emb_cache.refresh(db)
    if matrix is None or matrix.size == 0:
        return []

    # Embeddings are already L2-normalized -> cosine similarity == dot.
    scores = matrix @ q
    n = scores.shape[0]
    k = min(limit, n)
    if k == n:
        order = np.argsort(-scores)
    else:
        # argpartition is O(n); we only need to fully order the top-k.
        part = np.argpartition(-scores, k - 1)[:k]
        order = part[np.argsort(-scores[part])]

    top_ids = [int(ids[int(i)]) for i in order]
    top_scores = {int(ids[int(i)]): float(scores[int(i)]) for i in order}

    rows = db.get_frames_by_ids(top_ids)
    by_id = {int(r["id"]): r for r in rows}

    hits: list[Hit] = []
    for fid in top_ids:
        frame = by_id.get(fid)
        if frame is None:
            continue
        text = (frame["ocr_text"] or "").strip().replace("\n", " ")
        snippet = (text[:200] + "…") if len(text) > 200 else text
        hits.append(Hit(
            frame_id=fid,
            captured_at=float(frame["captured_at"]),
            app_name=frame["app_name"],
            window_title=frame["window_title"],
            score=top_scores[fid],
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
