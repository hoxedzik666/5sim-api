"""Keccak-256 and Monero refund address validation (plan task 2.4, 01 §3.6, D-18).

Vector provenance:
- Keccak-256 digests below were checked against OpenSSL 3.5 `openssl dgst -keccak-256` (an independent
  implementation) when the test was written; the empty, "abc" and "quick brown fox" digests are also the
  widely published Keccak-256 (pre-FIPS) vectors.
- `DONATION` is the Monero project's published mainnet donation address. Its checksum passing is an
  independent check of keccak256 + base58 together.
- Every other address is DERIVED: the donation address's 64 key bytes re-encoded with another network
  byte (and, for integrated addresses, an 8-byte payment id) and a checksum computed by our own keccak256.
  Those check prefix handling and the codec round trip, not Keccak itself. Real stagenet vectors from the
  owner's wallet can be added in task 3.6.
"""
from __future__ import annotations

import hashlib

import pytest

from app.services.payments.keccak import keccak256
from app.services.payments.refunds import (
    INTEGRATED_PREFIXES,
    AddressError,
    base58_decode,
    base58_encode,
    validate_address,
)

DONATION = ("44AFFq5kSiGBoZ4NMDwYtN18obc8AemS33DBLWs3H7otXft3XjrpDtQGv7SqSsaBYBb98uNbr2VBBEt7f2wfn3RVGQBEP3A")
KEYS = base58_decode(DONATION)[1:65]
PAYMENT_ID = bytes(range(1, 9))


def _derive(prefix: int, extra: bytes = b"") -> str:
    payload = bytes([prefix]) + KEYS + extra
    return base58_encode(payload + keccak256(payload)[:4])


def _code(address: str, network: str) -> str:
    with pytest.raises(AddressError) as caught:
        validate_address(address, network=network)  # type: ignore[arg-type]
    assert isinstance(caught.value, ValueError)
    assert str(caught.value) == caught.value.code  # the message is the code, never the address
    return caught.value.code


def _pattern(n: int) -> bytes:
    return bytes(i % 251 for i in range(n))


def test_keccak256_empty_vector():
    assert keccak256(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"


def test_keccak256_differs_from_sha3():
    for data in (b"", b"abc", _pattern(136)):
        assert keccak256(data) != hashlib.sha3_256(data).digest()
    assert hashlib.sha3_256(b"").hexdigest().startswith("a7ffc6f8")  # FIPS 202 padding 0x06


@pytest.mark.parametrize(("data", "digest"), [
    (b"abc", "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45"),
    (b"The quick brown fox jumps over the lazy dog",
     "4d741b6f1eb29cb2a9b9911c82f56fa8d73b04959d3d9d222895df6c0b28aa15"),
    # rate is 136 bytes: 135 puts both padding bits in one byte (0x81), 136 and 137 need a second block
    (_pattern(135), "cbdfd9dee5faad3818d6b06f95a219fd290b0e1706f6a82e5a595b9ce9faca62"),
    (_pattern(136), "7ce759f1ab7f9ce437719970c26b0a66ff11fe3e38e17df89cf5d29c7d7f807e"),
    (_pattern(137), "ac73d4fae68b8453f764007c1a20ce95994187861f0c3227a3a8e99a73a3b1db"),
    (_pattern(271), "27eceb59ebc3dc8a04a5b135be641591a7278540e4556a2ba9f408194e666ec3"),
    (_pattern(272), "8e2476e65823b24d96ebe239f2c1534cdf763e689e2410c3b1cb0c74e6177bfc"),
    (_pattern(273), "3f02f134370e4debb95140ef49ddd3aed8c65ff1ed83a43f1b269421f179c5f9"),
    (_pattern(1000), "af692982e84a5a9688359025660a7857cd28ee7c8d867cfa1677baf2e6d1f63b"),
])
def test_keccak256_long_vectors(data, digest):
    assert keccak256(data).hex() == digest


def test_base58_round_trip_and_partial_blocks():
    assert base58_encode(base58_decode(DONATION)) == DONATION
    for n in range(0, 20):  # every final-block size 0..7 plus full blocks
        data = _pattern(n)
        assert base58_decode(base58_encode(data)) == data
    assert len(base58_encode(bytes(69))) == 95
    assert len(base58_encode(bytes(77))) == 106


@pytest.mark.parametrize(("network", "prefix", "first_char"), [
    ("mainnet", 18, "4"), ("mainnet", 42, "8"),
    ("stagenet", 24, "5"), ("stagenet", 36, "7"),
    ("testnet", 53, "9"), ("testnet", 63, "B"),
])
def test_validate_address_vectors(network, prefix, first_char):
    assert validate_address(DONATION, network="mainnet") == DONATION  # independent vector
    address = _derive(prefix)
    assert len(address) == 95
    assert address[0] == first_char
    assert validate_address(address, network=network) == address
    assert validate_address(f"  {address}\n", network=network) == address  # surrounding whitespace stripped


@pytest.mark.parametrize(("network", "prefix"), [("mainnet", 19), ("stagenet", 25), ("testnet", 54)])
def test_rejects_integrated(network, prefix):
    assert prefix in INTEGRATED_PREFIXES
    address = _derive(prefix, PAYMENT_ID)
    assert len(address) == 106
    # Integrated addresses (correct checksum, own network) get `wrong_network`: the spec has no separate code.
    assert _code(address, network) == "wrong_network"
    # A 77-byte payload with a standard prefix is not an address type we accept either.
    standard = {"mainnet": 18, "stagenet": 24, "testnet": 53}[network]
    assert _code(_derive(standard, PAYMENT_ID), network) == "invalid_length"


def test_wrong_network():
    assert _code(DONATION, "stagenet") == "wrong_network"
    assert _code(DONATION, "testnet") == "wrong_network"
    assert _code(_derive(24), "mainnet") == "wrong_network"
    assert _code(_derive(36), "mainnet") == "wrong_network"
    assert _code(_derive(42), "stagenet") == "wrong_network"
    assert _code(_derive(63), "stagenet") == "wrong_network"
    assert _code(_derive(0x7F), "mainnet") == "wrong_network"  # unknown prefix, valid checksum
    with pytest.raises(LookupError):
        validate_address(DONATION, network="regtest")  # type: ignore[arg-type]


def test_bad_checksum():
    raw = bytearray(base58_decode(DONATION))
    raw[-1] ^= 0x01  # checksum byte flipped
    assert _code(base58_encode(bytes(raw)), "mainnet") == "bad_checksum"
    raw = bytearray(base58_decode(DONATION))
    raw[10] ^= 0x01  # key byte flipped, checksum kept
    assert _code(base58_encode(bytes(raw)), "mainnet") == "bad_checksum"
    typo = DONATION[:40] + ("A" if DONATION[40] != "A" else "B") + DONATION[41:]
    assert _code(typo, "mainnet") == "bad_checksum"
    # The network byte is covered by the checksum: changing only the prefix breaks it.
    raw = bytearray(base58_decode(DONATION))
    raw[0] = 24
    assert _code(base58_encode(bytes(raw)), "stagenet") == "bad_checksum"


def test_invalid_chars_and_length():
    for bad_char in ("0", "O", "I", "l", "-", " ", "Ą"):
        assert _code(DONATION[:50] + bad_char + DONATION[51:], "mainnet") == "invalid_chars"
    # an 11-char block whose value does not fit 8 bytes ("zzzzzzzzzzz" > 2**64 - 1)
    assert _code("z" * 11 + DONATION[11:], "mainnet") == "invalid_chars"
    assert _code("", "mainnet") == "invalid_length"
    assert _code(DONATION[:-1], "mainnet") == "invalid_length"
    assert _code(DONATION + "1", "mainnet") == "invalid_length"
    assert _code(DONATION[:94] + DONATION[:12], "mainnet") != "invalid_length"  # 106 chars are decoded
    with pytest.raises(AddressError):
        base58_decode("1" * 12)  # 1 char after a full block is never a valid final block
