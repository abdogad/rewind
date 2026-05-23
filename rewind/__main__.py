from __future__ import annotations

import logging
import threading
from pathlib import Path

import click

from .config import Config
from .crypto import init_key, load_key
from .db import DB


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    )


@click.group(help="rewind — local-first encrypted screen history.")
@click.option("--data-dir", type=click.Path(path_type=Path), default=None, help="override storage directory")
@click.option("-v", "--verbose", is_flag=True)
@click.pass_context
def cli(ctx: click.Context, data_dir: Path | None, verbose: bool) -> None:
    _setup_logging(verbose)
    ctx.obj = Config.load(data_dir)


@cli.command(help="Initialize a fresh storage directory and create encryption key.")
@click.pass_obj
def init(cfg: Config) -> None:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.frames_dir.mkdir(parents=True, exist_ok=True)
    cfg.save()
    if cfg.key_path.exists():
        click.echo(f"key already exists at {cfg.key_path}; nothing to do")
        return
    init_key(cfg.key_path)
    DB(cfg.db_path)  # forces schema creation
    click.echo(f"initialized rewind at {cfg.data_dir}")


@cli.command(help="Run capture, OCR/embeddings worker, and web UI together.")
@click.pass_obj
def run(cfg: Config) -> None:
    key = load_key(cfg.key_path)
    db = DB(cfg.db_path)

    from .capture import capture_loop
    from .server import serve
    from .worker import worker_loop

    stop = threading.Event()
    threads = [
        threading.Thread(target=capture_loop, args=(cfg, db, key, stop), name="capture", daemon=True),
        threading.Thread(target=worker_loop, args=(cfg, db, key, stop), name="worker", daemon=True),
    ]
    for t in threads:
        t.start()
    try:
        serve(cfg, db, key)
    finally:
        stop.set()


@cli.command(help="Run only the capture daemon.")
@click.pass_obj
def capture(cfg: Config) -> None:
    from .capture import capture_loop
    key = load_key(cfg.key_path)
    db = DB(cfg.db_path)
    capture_loop(cfg, db, key)


@cli.command(help="Run only the OCR + embeddings worker.")
@click.pass_obj
def process(cfg: Config) -> None:
    from .worker import worker_loop
    key = load_key(cfg.key_path)
    db = DB(cfg.db_path)
    worker_loop(cfg, db, key)


@cli.command("serve", help="Run only the web UI.")
@click.pass_obj
def serve_cmd(cfg: Config) -> None:
    from .server import serve
    key = load_key(cfg.key_path)
    db = DB(cfg.db_path)
    serve(cfg, db, key)


@cli.command(help="Show storage stats.")
@click.pass_obj
def status(cfg: Config) -> None:
    db = DB(cfg.db_path)
    s = db.stats()
    paused = "yes" if cfg.pause_flag.exists() else "no"
    click.echo(f"data dir   : {cfg.data_dir}")
    click.echo(f"paused     : {paused}")
    click.echo(f"frames     : {s.get('total') or 0}")
    click.echo(f"OCR done   : {s.get('ocr') or 0}")
    click.echo(f"embeddings : {s.get('emb') or 0}")
    if s.get("first") and s.get("last"):
        click.echo(f"span       : {s['first']:.0f} → {s['last']:.0f}")


@cli.command(help="Pause capture (creates flag file).")
@click.pass_obj
def pause(cfg: Config) -> None:
    cfg.pause_flag.write_text("paused")
    click.echo("paused")


@cli.command(help="Resume capture.")
@click.pass_obj
def resume(cfg: Config) -> None:
    cfg.pause_flag.unlink(missing_ok=True)
    click.echo("resumed")


@cli.command(help="Delete frames captured in the last N minutes.")
@click.option("--minutes", type=int, required=True)
@click.pass_obj
def purge(cfg: Config, minutes: int) -> None:
    import time as _time
    from .search import invalidate_embedding_cache
    db = DB(cfg.db_path)
    cutoff = _time.time() - minutes * 60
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
            pass
    click.echo(f"removed {removed} frames")


if __name__ == "__main__":  # pragma: no cover
    cli()
