import base64
import logging

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import current_app

log = logging.getLogger(__name__)

__all__ = ["InvalidToken", "decrypt", "encrypt", "generate_key", "legacy_panel_fernet", "hint"]


def _derive(secret: str, info: bytes) -> bytes:
    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(secret.encode())
    return base64.urlsafe_b64encode(raw)


def generate_key() -> str:
    return Fernet.generate_key().decode()


def _fernet() -> MultiFernet:
    cfg = current_app.config
    derived = Fernet(_derive(cfg["SECRET_KEY"], b"5sim-hub-secrets"))
    keys = []
    if cfg.get("APP_ENCRYPTION_KEY"):
        keys.append(Fernet(cfg["APP_ENCRYPTION_KEY"].encode()))
    elif not current_app.extensions.get("hub_key_warned"):
        log.warning("APP_ENCRYPTION_KEY is not set; secrets use a key derived from FLASK_SECRET_KEY")
        current_app.extensions["hub_key_warned"] = True
    # The derived key stays as a fallback so secrets written before APP_ENCRYPTION_KEY
    # was set remain readable; `flask security rotate-encryption` re-encrypts them.
    keys.append(derived)
    return MultiFernet(keys)


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str) -> str:
    return _fernet().decrypt(ciphertext.encode()).decode()


def rotate(ciphertext: str) -> str:
    return _fernet().rotate(ciphertext.encode()).decode()


def legacy_panel_fernet(secret_key: str) -> Fernet:
    """Key used by the old single-password panel for `panel_auth` (migration only)."""
    return Fernet(_derive(secret_key, b"5sim-panel-totp"))


def hint(plaintext: str, *, reveal_tail: bool = True) -> str:
    """Masked hint for the UI. The last 4 characters are shown only for long random tokens; never for
    short values or for composite secrets such as basic-auth `user:password`."""
    if not reveal_tail or len(plaintext) < 20:
        return "••••"
    return f"••••{plaintext[-4:]}"
