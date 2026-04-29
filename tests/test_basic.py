from __future__ import annotations

import time
from pathlib import Path

import pytest

from rewind.config import Config
from rewind.crypto import init_key, load_key
from rewind.db import DB


def make_cfg(tmp_path: Path) -> Config:
    cfg = Config(data_dir=tmp_path)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.frames_dir.mkdir(parents=True, exist_ok=True)
    return cfg


def test_db_roundtrip(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    db = DB(cfg.db_path)
    fid = db.insert_frame(
        captured_at=time.time(),
        image_path="frames/x.bin",
        phash="0" * 16,
        width=100, height=80,
        app_name="firefox", window_title="mozilla.org",
    )
    assert fid > 0
    db.set_ocr(fid, "hello world this is a test")
    rows = db.fts_search('"hello"')
    assert any(r["id"] == fid for r in rows)
    stats = db.stats()
    assert stats["total"] == 1
    assert stats["ocr"] == 1


def test_crypto_roundtrip(tmp_path: Path) -> None:
    key_path = tmp_path / "key.json"
    km = init_key(key_path, passphrase="hunter2")
    msg = b"some screenshot bytes"
    token = km.fernet.encrypt(msg)
    km2 = load_key(key_path, passphrase="hunter2")
    assert km2.fernet.decrypt(token) == msg
    with pytest.raises(ValueError):
        load_key(key_path, passphrase="wrong")


def test_purge(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    db = DB(cfg.db_path)
    now = time.time()
    db.insert_frame(now - 3600, "frames/old.bin", None, 1, 1, None, None)
    new_id = db.insert_frame(now, "frames/new.bin", None, 1, 1, None, None)
    paths = db.paths_after(now - 60)
    assert paths == ["frames/new.bin"]
    deleted = db.delete_after(now - 60)
    assert deleted == 1
    rows = db.timeline(None, None, 100)
    assert all(r["id"] != new_id for r in rows)


def test_search_escapes_quotes(tmp_path: Path) -> None:
    cfg = make_cfg(tmp_path)
    db = DB(cfg.db_path)
    fid = db.insert_frame(time.time(), "x", None, 1, 1, None, None)
    db.set_ocr(fid, 'hello "world" foo')
    from rewind.search import keyword_search
    hits = keyword_search(db, 'world "bar', limit=10)
    # must not raise even though the query has stray quotes
    assert isinstance(hits, list)
