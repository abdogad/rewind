from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


SCHEMA = """
CREATE TABLE IF NOT EXISTS frames (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at   REAL    NOT NULL,
    image_path    TEXT    NOT NULL,
    phash         TEXT,
    width         INTEGER,
    height        INTEGER,
    app_name      TEXT,
    window_title  TEXT,
    ocr_text      TEXT,
    ocr_done      INTEGER NOT NULL DEFAULT 0,
    embedding     BLOB,
    embedding_done INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_frames_captured_at ON frames(captured_at);
CREATE INDEX IF NOT EXISTS idx_frames_ocr_done ON frames(ocr_done);
CREATE INDEX IF NOT EXISTS idx_frames_emb_done ON frames(embedding_done);

CREATE VIRTUAL TABLE IF NOT EXISTS frames_fts USING fts5(
    ocr_text,
    content='frames',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS frames_ai AFTER INSERT ON frames BEGIN
    INSERT INTO frames_fts(rowid, ocr_text) VALUES (new.id, coalesce(new.ocr_text, ''));
END;
CREATE TRIGGER IF NOT EXISTS frames_au AFTER UPDATE OF ocr_text ON frames BEGIN
    INSERT INTO frames_fts(frames_fts, rowid, ocr_text) VALUES('delete', old.id, coalesce(old.ocr_text, ''));
    INSERT INTO frames_fts(rowid, ocr_text) VALUES (new.id, coalesce(new.ocr_text, ''));
END;
CREATE TRIGGER IF NOT EXISTS frames_ad AFTER DELETE ON frames BEGIN
    INSERT INTO frames_fts(frames_fts, rowid, ocr_text) VALUES('delete', old.id, coalesce(old.ocr_text, ''));
END;
"""


class DB:
    """Thread-safe SQLite wrapper. One connection per thread."""

    def __init__(self, path: Path):
        self.path = path
        self._local = threading.local()
        self._ensure_schema()

    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(str(self.path), isolation_level=None, timeout=30.0)
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.row_factory = sqlite3.Row
            self._local.conn = c
        return c

    def _ensure_schema(self) -> None:
        conn = self._conn()
        conn.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._conn()
        conn.execute("BEGIN")
        try:
            yield conn
        except Exception:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        return self._conn().execute(sql, params)

    def insert_frame(
        self,
        captured_at: float,
        image_path: str,
        phash: str | None,
        width: int,
        height: int,
        app_name: str | None,
        window_title: str | None,
    ) -> int:
        cur = self.execute(
            """INSERT INTO frames(captured_at, image_path, phash, width, height, app_name, window_title)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (captured_at, image_path, phash, width, height, app_name, window_title),
        )
        return int(cur.lastrowid)

    def latest_phash(self) -> str | None:
        row = self.execute(
            "SELECT phash FROM frames ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row["phash"] if row and row["phash"] else None

    def pending_ocr(self, limit: int = 16) -> list[sqlite3.Row]:
        return self.execute(
            "SELECT id, image_path FROM frames WHERE ocr_done = 0 ORDER BY id ASC LIMIT ?",
            (limit,),
        ).fetchall()

    def set_ocr(self, frame_id: int, text: str) -> None:
        self.execute(
            "UPDATE frames SET ocr_text = ?, ocr_done = 1 WHERE id = ?",
            (text, frame_id),
        )

    def pending_embeddings(self, limit: int = 32) -> list[sqlite3.Row]:
        return self.execute(
            """SELECT id, ocr_text FROM frames
               WHERE embedding_done = 0 AND ocr_done = 1
               ORDER BY id ASC LIMIT ?""",
            (limit,),
        ).fetchall()

    def set_embedding(self, frame_id: int, blob: bytes | None) -> None:
        self.execute(
            "UPDATE frames SET embedding = ?, embedding_done = 1 WHERE id = ?",
            (blob, frame_id),
        )

    def stats(self) -> dict:
        row = self.execute(
            """SELECT COUNT(*) AS total,
                      SUM(ocr_done) AS ocr,
                      SUM(embedding_done) AS emb,
                      MIN(captured_at) AS first,
                      MAX(captured_at) AS last
               FROM frames"""
        ).fetchone()
        return dict(row) if row else {}

    def get_frame(self, frame_id: int) -> sqlite3.Row | None:
        return self.execute("SELECT * FROM frames WHERE id = ?", (frame_id,)).fetchone()

    def timeline(self, start: float | None, end: float | None, limit: int = 200) -> list[sqlite3.Row]:
        clauses = []
        params: list = []
        if start is not None:
            clauses.append("captured_at >= ?")
            params.append(start)
        if end is not None:
            clauses.append("captured_at <= ?")
            params.append(end)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        # SUBSTR caps payload — server-side _preview() trims to 140 chars after
        # whitespace collapsing, so 600 is plenty of headroom and avoids dragging
        # tens-of-KB OCR docs across the SQLite -> JSON boundary per row.
        return self.execute(
            f"""SELECT id, captured_at, app_name, window_title,
                       SUBSTR(ocr_text, 1, 600) AS ocr_text
                FROM frames {where} ORDER BY captured_at DESC LIMIT ?""",
            tuple(params),
        ).fetchall()

    def fts_search(self, query: str, limit: int = 50) -> list[sqlite3.Row]:
        return self.execute(
            """SELECT f.id, f.captured_at, f.app_name, f.window_title,
                      snippet(frames_fts, 0, '<mark>', '</mark>', '…', 12) AS snippet
               FROM frames_fts
               JOIN frames f ON f.id = frames_fts.rowid
               WHERE frames_fts MATCH ?
               ORDER BY rank
               LIMIT ?""",
            (query, limit),
        ).fetchall()

    def all_embeddings(self) -> list[sqlite3.Row]:
        return self.execute(
            "SELECT id, embedding FROM frames WHERE embedding IS NOT NULL"
        ).fetchall()

    def embeddings_after(self, last_id: int) -> list[sqlite3.Row]:
        """For incremental cache refresh — only rows newer than what's cached."""
        return self.execute(
            "SELECT id, embedding FROM frames WHERE id > ? AND embedding IS NOT NULL ORDER BY id ASC",
            (last_id,),
        ).fetchall()

    def max_frame_id(self) -> int:
        row = self.execute("SELECT MAX(id) AS m FROM frames").fetchone()
        return int(row["m"]) if row and row["m"] is not None else 0

    def get_frames_by_ids(self, ids: list[int]) -> list[sqlite3.Row]:
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        return self.execute(
            f"SELECT * FROM frames WHERE id IN ({placeholders})",
            tuple(ids),
        ).fetchall()

    def delete_after(self, ts: float) -> int:
        cur = self.execute("SELECT image_path FROM frames WHERE captured_at >= ?", (ts,))
        paths = [r["image_path"] for r in cur.fetchall()]
        self.execute("DELETE FROM frames WHERE captured_at >= ?", (ts,))
        return len(paths)

    def paths_after(self, ts: float) -> list[str]:
        return [
            r["image_path"]
            for r in self.execute(
                "SELECT image_path FROM frames WHERE captured_at >= ?", (ts,)
            ).fetchall()
        ]
