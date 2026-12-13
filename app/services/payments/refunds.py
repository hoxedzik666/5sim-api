"""Customer refunds (docs/superpowers/specs/xmr/01-backend-data-model-and-services.md §3.6).

For now only `validate_address` (plan task 2.4); phase 11 adds the refund requests. Callers never log,
audit or put a refund address into a job: errors carry only a short code.
"""
from __future__ import annotations

from typing import Literal

from app.services.payments.keccak import keccak256

Network = Literal["mainnet", "stagenet", "testnet"]

# Monero base58: Bitcoin alphabet (no 0 O I l), but encoded in independent 8-byte blocks of 11 chars
# each; a final partial block of n bytes takes _ENCODED_BLOCK_SIZES[n] chars.
_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_INDEX = {char: i for i, char in enumerate(_ALPHABET)}
_FULL_BLOCK = 8
_FULL_ENCODED = 11
_ENCODED_BLOCK_SIZES = (0, 2, 3, 5, 6, 7, 9, 10, 11)
_DECODED_BLOCK_SIZES = {size: n for n, size in enumerate(_ENCODED_BLOCK_SIZES)}

# Network byte (a one-byte varint for every value below) + spend key + view key + 4-byte checksum.
_KEYS_SIZE = 64
_CHECKSUM_SIZE = 4
_ADDRESS_SIZE = 1 + _KEYS_SIZE + _CHECKSUM_SIZE  # 69 bytes = 95 chars
_ADDRESS_CHARS = 95
_INTEGRATED_CHARS = 106  # + 8-byte payment id: 77 bytes

# Accepted prefixes per network (cryptonote_config.h): standard and subaddress only.
ACCEPTED_PREFIXES: dict[str, frozenset[int]] = {
    "mainnet": frozenset({18, 42}),
    "testnet": frozenset({53, 63}),
    "stagenet": frozenset({24, 36}),
}
# Integrated address prefixes (mainnet, testnet, stagenet): always rejected.
INTEGRATED_PREFIXES = frozenset({19, 54, 25})

ERROR_CODES = ("invalid_length", "invalid_chars", "wrong_network", "bad_checksum")


class AddressError(ValueError):
    """A refund address failed validation. `code` is one of `ERROR_CODES`; the address is never included."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _decode_block(chunk: str, size: int) -> bytes:
    value = 0
    for char in chunk:
        value = value * 58 + _INDEX[char]
    if value >> (8 * size):
        raise AddressError("invalid_chars")  # block value does not fit its byte size: not a valid encoding
    return value.to_bytes(size, "big")


def base58_decode(text: str) -> bytes:
    """Monero base58 to bytes. Raises AddressError(invalid_chars | invalid_length)."""
    if any(char not in _INDEX for char in text):
        raise AddressError("invalid_chars")
    full, rest = divmod(len(text), _FULL_ENCODED)
    if rest not in _DECODED_BLOCK_SIZES:
        raise AddressError("invalid_length")
    out = bytearray()
    for i in range(full):
        out += _decode_block(text[i * _FULL_ENCODED:(i + 1) * _FULL_ENCODED], _FULL_BLOCK)
    if rest:
        out += _decode_block(text[full * _FULL_ENCODED:], _DECODED_BLOCK_SIZES[rest])
    return bytes(out)


def base58_encode(data: bytes) -> str:
    """Bytes to Monero base58 (the inverse of `base58_decode`)."""
    parts: list[str] = []
    for offset in range(0, len(data), _FULL_BLOCK):
        block = data[offset:offset + _FULL_BLOCK]
        value = int.from_bytes(block, "big")
        chars = []
        for _ in range(_ENCODED_BLOCK_SIZES[len(block)]):
            value, digit = divmod(value, 58)
            chars.append(_ALPHABET[digit])
        parts.append("".join(reversed(chars)))
    return "".join(parts)


def validate_address(address: str, *, network: Network) -> str:
    """Check a customer's refund address for `network` and return it (surrounding whitespace stripped).

    Accepts only standard and subaddress addresses of the given network. Order of checks and codes
    (`AddressError`, a `ValueError` subclass, with `.code`):
    - `invalid_chars`: a character outside the Monero base58 alphabet, or a block that is not a valid encoding;
    - `invalid_length`: not 95 characters (106 is decoded only to report an integrated address as below);
    - `bad_checksum`: the last 4 bytes are not the first 4 bytes of Keccak-256 of the rest;
    - `wrong_network`: the network byte is not a standard/subaddress prefix of `network`. This covers
      another network's address, an unknown prefix and an **integrated address of any network** (the spec
      defines no separate code; the bot maps every code to the same message);
    - `invalid_length` again for a 106-character string whose prefix is a standard/subaddress one.

    The public keys are not checked to be valid ed25519 points; the wallet does that when sending.
    """
    if network not in ACCEPTED_PREFIXES:
        raise LookupError("unknown network")  # configuration error, not customer input (not a ValueError)
    text = address.strip()
    if any(char not in _INDEX for char in text):
        raise AddressError("invalid_chars")
    if len(text) not in (_ADDRESS_CHARS, _INTEGRATED_CHARS):
        raise AddressError("invalid_length")
    raw = base58_decode(text)
    payload, checksum = raw[:-_CHECKSUM_SIZE], raw[-_CHECKSUM_SIZE:]
    if keccak256(payload)[:_CHECKSUM_SIZE] != checksum:
        raise AddressError("bad_checksum")
    prefix = raw[0]
    if prefix not in ACCEPTED_PREFIXES[network]:
        raise AddressError("wrong_network")
    if len(raw) != _ADDRESS_SIZE:
        raise AddressError("invalid_length")
    return text
