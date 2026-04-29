from __future__ import annotations

import base64
import getpass
import json
import os
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1


@dataclass
class KeyMaterial:
    fernet: Fernet


def _derive(passphrase: str, salt: bytes) -> bytes:
    kdf = Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def init_key(key_path: Path, passphrase: str | None = None) -> KeyMaterial:
    """Create and persist new key material. Existing file is refused."""
    if key_path.exists():
        raise FileExistsError(f"key file already exists at {key_path}")
    if passphrase is None:
        passphrase = _prompt_new_passphrase()
    salt = os.urandom(16)
    key = _derive(passphrase, salt)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(json.dumps({
        "version": 1,
        "kdf": "scrypt",
        "n": SCRYPT_N,
        "r": SCRYPT_R,
        "p": SCRYPT_P,
        "salt": base64.b64encode(salt).decode("ascii"),
    }, indent=2))
    os.chmod(key_path, 0o600)
    return KeyMaterial(fernet=Fernet(key))


def load_key(key_path: Path, passphrase: str | None = None) -> KeyMaterial:
    if not key_path.exists():
        raise FileNotFoundError(f"no key file at {key_path}; run `rewind init` first")
    raw = json.loads(key_path.read_text())
    salt = base64.b64decode(raw["salt"])
    if passphrase is None:
        passphrase = os.environ.get("REWIND_PASSPHRASE") or getpass.getpass("rewind passphrase: ")
    key = _derive(passphrase, salt)
    fernet = Fernet(key)
    # Sanity-check: try decrypting a small probe stored alongside the key, if present.
    probe = raw.get("probe")
    if probe is not None:
        try:
            fernet.decrypt(probe.encode("ascii"))
        except InvalidToken as exc:
            raise ValueError("wrong passphrase") from exc
    else:
        # Write a probe on first successful load so future loads can fail fast.
        token = fernet.encrypt(b"rewind-ok").decode("ascii")
        raw["probe"] = token
        key_path.write_text(json.dumps(raw, indent=2))
        os.chmod(key_path, 0o600)
    return KeyMaterial(fernet=fernet)


def _prompt_new_passphrase() -> str:
    while True:
        a = getpass.getpass("new passphrase: ")
        b = getpass.getpass("confirm: ")
        if a == b and a:
            return a
        print("passphrases don't match (or empty); try again")
