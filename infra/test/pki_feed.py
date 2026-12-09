"""v2test only: run an interactive command (infra/pki/pki.sh) on a pseudo-terminal and answer every
passphrase prompt with the throwaway passphrase from the file named by $V2TEST_PKI_PASS_FILE.

pki.sh deliberately accepts passphrases only on the terminal (never argv/env); this wrapper is how
the automated test feeds them without weakening the script. The passphrase is never printed: the
child's terminal echo is off for openssl prompts, and this wrapper filters the line if it ever
appears. Exit code = the child's exit code.

    python3 pki_feed.py <command> [args...]
"""

from __future__ import annotations

import os
import pty
import re
import sys

PROMPT = re.compile(rb"(pass ?phrase|password)[^\n]*:\s*$", re.IGNORECASE)


def main(argv: list[str]) -> int:
    with open(os.environ["V2TEST_PKI_PASS_FILE"], "rb") as fh:
        secret = fh.read().strip()
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(argv[0], argv)  # noqa: S606 - fixed argv from run.sh, exec in the pty child
    buf = b""
    while True:
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        lines = buf.split(b"\n")
        buf = lines.pop()
        for line in lines:
            if secret and secret in line:
                line = line.replace(secret, b"[REDACTED]")
            sys.stdout.buffer.write(line + b"\n")
        if PROMPT.search(buf):
            sys.stdout.buffer.write(buf.replace(secret, b"[REDACTED]") + b" [fed]\n")
            buf = b""
            os.write(fd, secret + b"\n")
        sys.stdout.flush()
    if buf:
        sys.stdout.buffer.write(buf.replace(secret, b"[REDACTED]"))
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
