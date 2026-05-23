from __future__ import annotations

import logging
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .config import Config
from .crypto import KeyMaterial
from .db import DB
from .embeddings import have_embeddings
from .search import invalidate_embedding_cache, keyword_search, search, semantic_search

log = logging.getLogger(__name__)


def create_app(cfg: Config, db: DB, key: KeyMaterial) -> FastAPI:
    app = FastAPI(title="rewind", version="0.1.0")
    static_dir = Path(__file__).parent / "static"

    @app.get("/", response_class=HTMLResponse)
    def index() -> Response:
        return FileResponse(static_dir / "index.html")

    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/api/stats")
    def stats():
        s = db.stats()
        s["semantic_enabled"] = have_embeddings()
        s["paused"] = cfg.pause_flag.exists()
        return s

    @app.get("/api/timeline")
    def timeline(
        start: float | None = None,
        end: float | None = None,
        limit: int = Query(200, ge=1, le=1000),
    ):
        rows = db.timeline(start=start, end=end, limit=limit)
        return [
            {
                "id": r["id"],
                "captured_at": r["captured_at"],
                "app_name": r["app_name"],
                "window_title": r["window_title"],
                "preview": _preview(r["ocr_text"]),
            }
            for r in rows
        ]

    @app.get("/api/search")
    def api_search(
        q: str,
        mode: str = Query("hybrid", pattern="^(hybrid|fts|semantic)$"),
        limit: int = Query(50, ge=1, le=200),
    ):
        if not q.strip():
            return []
        if mode == "fts":
            hits = keyword_search(db, q, limit=limit)
        elif mode == "semantic":
            hits = semantic_search(cfg, db, q, limit=limit)
        else:
            hits = search(cfg, db, q, limit=limit)
        return [
            {
                "id": h.frame_id,
                "captured_at": h.captured_at,
                "app_name": h.app_name,
                "window_title": h.window_title,
                "score": h.score,
                "snippet": h.snippet,
                "mode": h.mode,
            }
            for h in hits
        ]

    @app.get("/api/frame/{frame_id}")
    def frame_meta(frame_id: int):
        row = db.get_frame(frame_id)
        if row is None:
            raise HTTPException(404, "frame not found")
        return {
            "id": row["id"],
            "captured_at": row["captured_at"],
            "app_name": row["app_name"],
            "window_title": row["window_title"],
            "width": row["width"],
            "height": row["height"],
            "ocr_text": row["ocr_text"],
        }

    @app.get("/api/frame/{frame_id}/image")
    def frame_image(frame_id: int):
        row = db.get_frame(frame_id)
        if row is None:
            raise HTTPException(404, "frame not found")
        path = cfg.data_dir / row["image_path"]
        if not path.exists():
            raise HTTPException(404, "frame data missing")
        try:
            plain = key.decrypt(path.read_bytes())
        except Exception as exc:
            raise HTTPException(500, f"decrypt failed: {exc}") from exc
        # Frames may be JPEG (old) or WebP (new) — detect from magic bytes.
        mime = "image/webp" if plain[:4] == b"RIFF" else "image/jpeg"
        # Frame bytes for a given id never change; let the browser keep them.
        headers = {"Cache-Control": "private, max-age=31536000, immutable"}
        return Response(content=plain, media_type=mime, headers=headers)

    @app.post("/api/pause")
    def pause():
        cfg.pause_flag.write_text(str(time.time()))
        return {"paused": True}

    @app.post("/api/resume")
    def resume():
        cfg.pause_flag.unlink(missing_ok=True)
        return {"paused": False}

    @app.post("/api/purge")
    def purge(minutes: int = Query(..., ge=1, le=60 * 24 * 7)):
        cutoff = time.time() - minutes * 60
        paths = db.paths_after(cutoff)
        db.delete_after(cutoff)
        invalidate_embedding_cache()
        removed = 0
        for rel in paths:
            p = cfg.data_dir / rel
            try:
                p.unlink(missing_ok=True)
                removed += 1
            except Exception:
                log.exception("failed to remove %s", p)
        return {"deleted_frames": removed, "since_minutes": minutes}

    return app


def _preview(text: str | None) -> str:
    if not text:
        return ""
    t = " ".join(text.split())
    return (t[:140] + "…") if len(t) > 140 else t


def serve(cfg: Config, db: DB, key: KeyMaterial) -> None:
    import uvicorn
    app = create_app(cfg, db, key)
    log.info("rewind UI at http://%s:%d", cfg.host, cfg.port)
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")
