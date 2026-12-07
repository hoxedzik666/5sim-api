"""Signing-key tool: `python -m panels.waf_panel.keys generate --out-dir <dir> --key-id <id>`.

Writes `<dir>/<key_id>.pem` (Ed25519 PKCS#8 PEM, mode 0600, never overwritten) for the
`waf_config_signing_key` secret and `<dir>/<key_id>.pub` (one line: base64 of the raw 32-byte public
key, the format of `waf/keys/<key_id>.pub`). Prints only the two file paths.

`python -m panels.waf_panel.keys public --key <pem> --out <file>` re-derives the public file.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from panels.waf_panel.snapshot import SnapshotError, load_private_key, public_key_line

_KEY_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _write_new(path: Path, data: bytes, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    os.chmod(path, mode)


def generate(out_dir: Path, key_id: str) -> tuple[Path, Path]:
    if not _KEY_ID.match(key_id):
        raise SnapshotError("key id must match [A-Za-z0-9_-]{1,32}")
    out_dir.mkdir(parents=True, exist_ok=True)
    pem_path, pub_path = out_dir / f"{key_id}.pem", out_dir / f"{key_id}.pub"
    for p in (pem_path, pub_path):
        if p.exists():
            raise SnapshotError(f"{p} exists; refusing to overwrite")
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    _write_new(pem_path, pem, 0o600)
    _write_new(pub_path, (public_key_line(key.public_key()) + "\n").encode(), 0o644)
    return pem_path, pub_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m panels.waf_panel.keys")
    sub = parser.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="new Ed25519 signing key pair")
    g.add_argument("--out-dir", required=True, type=Path)
    g.add_argument("--key-id", required=True)
    p = sub.add_parser("public", help="write the .pub line for an existing private key")
    p.add_argument("--key", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "generate":
            pem_path, pub_path = generate(args.out_dir, args.key_id)
            print(pem_path)
            print(pub_path)
        else:
            key = load_private_key(args.key.read_bytes())
            if args.out.exists():
                raise SnapshotError(f"{args.out} exists; refusing to overwrite")
            _write_new(args.out, (public_key_line(key.public_key()) + "\n").encode(), 0o644)
            print(args.out)
    except (SnapshotError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
