from __future__ import annotations

import base64
import getpass
import json
import os
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt


SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1

# AES-GCM frame format: <magic 3 bytes><nonce 12 bytes><ciphertext+tag>
# Magic starts with NUL so it can't collide with a Fernet token, which is
# always URL-safe-base64 ASCII. Lets decrypt() route old (Fernet) and new
# (AES-GCM) blobs without an explicit version field per row.
_AESGCM_MAGIC = b"\x00R1"
_NONCE_LEN = 12


@dataclass
class KeyMaterial:
    fernet: Fernet
    aesgcm: AESGCM

    def encrypt(self, plain: bytes) -> bytes:
        nonce = os.urandom(_NONCE_LEN)
        ct = self.aesgcm.encrypt(nonce, plain, None)
        return _AESGCM_MAGIC + nonce + ct

    def decrypt(self, token: bytes) -> bytes:
        if token[:3] == _AESGCM_MAGIC:
            nonce = token[3 : 3 + _NONCE_LEN]
            ct = token[3 + _NONCE_LEN :]
            return self.aesgcm.decrypt(nonce, ct, None)
        return self.fernet.decrypt(token)


def _derive(passphrase: str, salt: bytes) -> bytes:
    """Return the raw 32-byte key. Same key bytes back both AES-GCM and Fernet."""
    kdf = Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return kdf.derive(passphrase.encode("utf-8"))


def _materialize(raw_key: bytes) -> KeyMaterial:
    fernet_key = base64.urlsafe_b64encode(raw_key)
    return KeyMaterial(fernet=Fernet(fernet_key), aesgcm=AESGCM(raw_key))


def init_key(key_path: Path, passphrase: str | None = None) -> KeyMaterial:
    """Create and persist new key material. Existing file is refused."""
    if key_path.exists():
        raise FileExistsError(f"key file already exists at {key_path}")
    if passphrase is None:
        passphrase = _prompt_new_passphrase()
    salt = os.urandom(16)
    raw = _derive(passphrase, salt)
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
    return _materialize(raw)


def load_key(key_path: Path, passphrase: str | None = None) -> KeyMaterial:
    if not key_path.exists():
        raise FileNotFoundError(f"no key file at {key_path}; run `rewind init` first")
    raw = json.loads(key_path.read_text())
    salt = base64.b64decode(raw["salt"])
    if passphrase is None:
        passphrase = os.environ.get("REWIND_PASSPHRASE") or getpass.getpass("rewind passphrase: ")
    km = _materialize(_derive(passphrase, salt))
    # Sanity-check: try decrypting a small probe stored alongside the key, if present.
    probe = raw.get("probe")
    if probe is not None:
        try:
            km.fernet.decrypt(probe.encode("ascii"))
        except InvalidToken as exc:
            raise ValueError("wrong passphrase") from exc
    else:
        token = km.fernet.encrypt(b"rewind-ok").decode("ascii")
        raw["probe"] = token
        key_path.write_text(json.dumps(raw, indent=2))
        os.chmod(key_path, 0o600)
    return km


def _prompt_new_passphrase() -> str:
    while True:
        a = getpass.getpass("new passphrase: ")
        b = getpass.getpass("confirm: ")
        if a == b and a:
            return a
        print("passphrases don't match (or empty); try again")
