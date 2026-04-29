from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path


def default_data_dir() -> Path:
    env = os.environ.get("REWIND_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".rewind"


@dataclass
class Config:
    data_dir: Path
    capture_interval: float = 3.0
    # Skip frames whose perceptual hash differs from the previous by <= this many bits.
    dedup_phash_threshold: int = 4
    # Don't capture if the active window/app title matches any of these (case-insensitive substring).
    app_blocklist: list[str] = field(default_factory=lambda: [
        "1password", "bitwarden", "keychain", "incognito", "private browsing",
    ])
    # JPEG quality for stored frames.
    jpeg_quality: int = 70
    # Resize captured frames to this max width before storing (0 = keep original).
    max_width: int = 1600
    # Embedding model. Loaded lazily; only used if the `semantic` extra is installed.
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    # Web UI bind address.
    host: str = "127.0.0.1"
    port: int = 7878

    @property
    def frames_dir(self) -> Path:
        return self.data_dir / "frames"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "rewind.sqlite3"

    @property
    def key_path(self) -> Path:
        return self.data_dir / "key.json"

    @property
    def pause_flag(self) -> Path:
        return self.data_dir / ".paused"

    @property
    def config_path(self) -> Path:
        return self.data_dir / "config.json"

    def save(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        d = asdict(self)
        d["data_dir"] = str(self.data_dir)
        self.config_path.write_text(json.dumps(d, indent=2))

    @classmethod
    def load(cls, data_dir: Path | None = None) -> "Config":
        data_dir = Path(data_dir) if data_dir else default_data_dir()
        cfg_path = data_dir / "config.json"
        if cfg_path.exists():
            raw = json.loads(cfg_path.read_text())
            raw["data_dir"] = Path(raw["data_dir"])
            return cls(**raw)
        return cls(data_dir=data_dir)
