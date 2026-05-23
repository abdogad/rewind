# rewind

> Like git for your entire computer. Continuous, local, encrypted snapshots of your screen — searchable by keyword **and** by meaning.

`rewind` is an open-source, self-hosted alternative to [Rewind.ai](https://www.rewind.ai/) and Microsoft Recall. A small daemon takes deduplicated screenshots in the background, encrypts them on disk, runs OCR + sentence embeddings locally, and exposes a web UI where you can scrub through your past or ask things like *"that error message about a missing API key I saw yesterday"*.

**Nothing leaves your machine.** Frames are encrypted at rest with a passphrase-derived key. Embeddings and OCR run locally. There is no telemetry, no cloud, no account.

---

## Status

This is an MVP. It works on Linux/macOS/Windows where the dependencies install cleanly. Expect rough edges. Contributions welcome.

## Features

- **Continuous capture** of your primary display, every few seconds. Auto-detects the best backend (PipeWire portal → spectacle → grim → gnome-screenshot → mss).
- **Perceptual-hash deduplication** — identical / near-identical frames are skipped.
- **Encryption at rest** with AES-256-GCM, key derived from your passphrase via scrypt. Frames stored as encrypted WebP.
- **OCR** of every frame via [Tesseract](https://github.com/tesseract-ocr/tesseract).
- **Semantic search** over OCR text via local sentence embeddings (optional extra).
- **SQLite FTS5** keyword search out of the box.
- **Privacy controls**:
  - App / window title blocklist (1Password, banking, incognito, …)
  - One-click pause / resume
  - Purge the last N minutes
- **Web UI** with timeline view, search, and a frame viewer.

## Install

Requires Python 3.10+ and a working [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html) binary.

```bash
git clone <this repo> rewind && cd rewind
pip install -e .
# optional: enable semantic ("vibes") search
pip install -e '.[semantic]'
```

Linux notes:
- `xdotool` is used for active-window detection (the blocklist).
- On Wayland, frame capture goes through the xdg-desktop-portal ScreenCast API for speed. This needs PyGObject + python-dbus + GStreamer with the PipeWire plugin installed at the system level. If those aren't present, `rewind` falls back to `spectacle` (KDE), `grim` (wlroots), or `gnome-screenshot` — install whichever matches your desktop.

## Quick start

```bash
rewind init              # one-time: pick a passphrase, create storage dir
rewind run               # starts capture daemon + worker + web UI
```

Open <http://127.0.0.1:7878>.

By default everything lives in `~/.rewind/` (override with `--data-dir` or `REWIND_HOME`). Set `REWIND_PASSPHRASE` to skip the prompt for `rewind run` (e.g. when running under a process manager).

## Commands

```
rewind init              initialize storage and key
rewind run               capture + worker + UI in one process
rewind capture           run only the capture daemon
rewind process           run only the OCR + embeddings worker
rewind serve             run only the web UI
rewind status            print storage stats
rewind pause / resume    toggle capture
rewind purge --minutes N delete frames captured in the last N minutes
```

## Architecture

```
              ┌────────────┐         ┌────────────┐
   screen ─►  │ capture    │ ──────► │  encrypted │
              │  + phash   │         │  frames/   │
              └────┬───────┘         └────────────┘
                   │ metadata
                   ▼
              ┌────────────┐         ┌──────────────────┐
              │   sqlite   │ ◄────── │ worker:          │
              │  + fts5    │         │  tesseract OCR   │
              └────┬───────┘         │  + embeddings    │
                   │                 └──────────────────┘
                   ▼
              ┌────────────┐
              │ FastAPI UI │ — timeline, search, viewer
              └────────────┘
```

- Frames are stored as AES-GCM-encrypted WebP blobs under `~/.rewind/frames/YYYY/MM/DD/`. Older Fernet-encrypted JPEG blobs from earlier versions are still decryptable transparently.
- Metadata + OCR text + embeddings live in `~/.rewind/rewind.sqlite3`.
- The web UI fetches images via `/api/frame/{id}/image`, which decrypts on the fly.

## Privacy & threat model

- **At rest**: encrypted with AES-256-GCM, key derived from your passphrase via scrypt. Lose the passphrase, lose the data.
- **In memory**: decrypted bytes are held only long enough to OCR or stream to the local browser.
- **Network**: `127.0.0.1` only by default. The bind address is configurable but you should keep it local.
- **Blocklist**: best-effort active-window match. Don't rely on it for high-stakes secrecy — pause capture instead.
- **Purge**: deletes both DB rows and on-disk blobs. There is no audit trail.

## Development

```bash
pip install -e '.[dev]'
pytest
```

## License

MIT.
