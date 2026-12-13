"""PNG encoding for the existing QR library's monochrome module matrix."""
from __future__ import annotations

import re
import struct
import zlib

from qrcode import QRCode
from qrcode.constants import ERROR_CORRECT_M

from app.services.payments.policy import format_xmr

_ADDRESS = re.compile(r"[1-9A-HJ-NP-Za-km-z]{95}")


def payment_uri(address: str, amount_atomic: int) -> str:
    if not _ADDRESS.fullmatch(address) or type(amount_atomic) is not int or not 0 < amount_atomic < (1 << 63):
        raise ValueError("Invalid invoice QR input")
    return f"monero:{address}?tx_amount={format_xmr(amount_atomic)}"


def _chunk(kind: bytes, content: bytes) -> bytes:
    return struct.pack(">I", len(content)) + kind + content + struct.pack(">I", zlib.crc32(kind + content))


def qr_png(address: str, amount_atomic: int) -> bytes:
    qr = QRCode(error_correction=ERROR_CORRECT_M, border=4)
    qr.add_data(payment_uri(address, amount_atomic))
    qr.make(fit=True)
    matrix = qr.get_matrix()
    scale = 8
    dimensions = len(matrix) * scale
    pixels = b"".join((b"\x00" + b"".join(bytes((0 if dark else 255,)) * scale for dark in row)) * scale
                      for row in matrix)
    header = struct.pack(">IIBBBBB", dimensions, dimensions, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(pixels)) + _chunk(b"IEND", b"")
