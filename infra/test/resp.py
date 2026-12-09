"""v2test only: write Redis commands in redis-cli's inline syntax (each argument double-quoted and
escaped) to stdout, one command per line, for `redis-cli --no-auth-warning` reading stdin.

(`redis-cli --pipe` is not used: it appends an ECHO that the restricted ACL users may not run, so it
never sees its end marker.)

Argument groups are separated by `--`. An argument `@file:PATH` is replaced by the content of PATH
(CR/LF stripped), so passwords and envelopes never appear in argv or a process list:

    python3 resp.py AUTH publisher @file:$S/secrets/waf_redis_publisher_password -- \
        SET waf:config:current @file:/tmp/env.json | docker exec -i <waf-redis> redis-cli --no-auth-warning
"""

from __future__ import annotations

import sys


def _arg(a: str) -> str:
    if a.startswith("@file:"):
        with open(a[6:], encoding="utf-8") as fh:
            return fh.read().rstrip("\r\n")
    return a


def _quote(v: str) -> str:
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r") + '"'


def main(argv: list[str]) -> int:
    cmds: list[list[str]] = [[]]
    for a in argv:
        if a == "--":
            cmds.append([])
        else:
            cmds[-1].append(_arg(a))
    for cmd in cmds:
        if cmd:
            sys.stdout.write(" ".join(_quote(c) for c in cmd) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
