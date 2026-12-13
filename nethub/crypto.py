"""Credential encryption (Fernet). The key lives outside the database."""
import json
import os

from cryptography.fernet import Fernet

from . import config

_f = None


def _fernet():
    global _f
    if _f is None:
        kf = config.KEY_FILE
        if not kf.exists():
            kf.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(kf, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(Fernet.generate_key())
        _f = Fernet(kf.read_bytes().strip())
    return _f


def reset_for_tests():
    global _f
    _f = None


def enc(obj) -> str:
    return _fernet().encrypt(json.dumps(obj).encode()).decode()


def dec(token) -> dict:
    return json.loads(_fernet().decrypt(token.encode())) if token else {}
