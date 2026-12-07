"""Fernet encryption for values stored at rest (TOTP seeds).

Keys come from `FERNET_KEY_FILE` (one key per line; the first encrypts, all decrypt, so a key can
be rotated by prepending a new line and re-enrolling or re-encrypting). Plaintexts are never
logged; decryption errors surface as InvalidToken without the ciphertext.
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from panels.common import runtime

__all__ = ["InvalidToken", "decrypt", "encrypt", "fernet_from_keys"]


def fernet_from_keys(keys: tuple[str, ...]) -> MultiFernet:
    if not keys:
        raise RuntimeError("FERNET_KEY_FILE holds no key")
    return MultiFernet([Fernet(k.encode()) for k in keys])


def _fernet() -> MultiFernet:
    return fernet_from_keys(runtime.config().fernet_keys)


def encrypt(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str) -> str:
    return _fernet().decrypt(ciphertext.encode()).decode()
