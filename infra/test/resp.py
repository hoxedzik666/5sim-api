"""v2test only: write Redis RESP commands to stdout for `redis-cli --pipe` (or plain redis-cli stdin).

Each argument group is one command, groups separated by `--`. An argument `@file:PATH` is replaced
by the content of PATH (CR/LF stripped), so passwords and envelopes never appear in argv or a
process list:

    python3 resp.py AUTH publisher @file:$S/secrets/waf_redis_publisher_password -- \
        SET waf:config:current @file:/tmp/env.json | docker exec -i <waf-redis> redis-cli --pipe
"""

from __future__ import annotations

import sys


def _arg(a: str) -> bytes:
    if a.startswith("@file:"):
        with open(a[6:], "rb") as fh:
            return fh.read().rstrip(b"\r\n")
    return a.encode()


def main(argv: list[str]) -> int:
    cmds: list[list[bytes]] = [[]]
    for a in argv:
        if a == "--":
            cmds.append([])
        else:
            cmds[-1].append(_arg(a))
    out = sys.stdout.buffer
    for cmd in cmds:
        if not cmd:
            continue
        out.write(b"*%d\r\n" % len(cmd))
        for part in cmd:
            out.write(b"$%d\r\n%s\r\n" % (len(part), part))
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
