"""v2test probe (stdlib only): HTTP requests and TCP reachability checks from inside a container.

Used by infra/test/run.sh, never in production. Runs in the test client (mounted read-only at
/v2test/probe.py) or is streamed into a Python container with `docker exec -i <c> python - ...`.

    probe.py http METHOD URL [-H 'Name: value']... [--body TEXT]
        -> one JSON line {"status": int|null, "error": str|null, "len": int, "location": str|null,
                          "server": str|null, "head": first 200 chars of the body}
    probe.py tcp HOST PORT [HOST PORT]...
        -> one line per target: "<host>:<port> open" | "<host>:<port> closed <reason>"
    probe.py infra-status [--no-token] METHOD PATH [JSON_BODY]
        -> {"status": int, "body": parsed JSON or text}; token from /run/secrets/infra_status_token
           (only inside infra-admin, which mounts that secret). The token is never printed.

Prints no header values except Location/Server and no secret.
"""

from __future__ import annotations

import http.client
import json
import socket
import sys
import urllib.parse


def _http(argv: list[str]) -> int:
    method, url = argv[0], argv[1]
    headers: dict[str, str] = {}
    body: bytes | None = None
    rest = argv[2:]
    i = 0
    while i < len(rest):
        if rest[i] == "-H":
            name, _, value = rest[i + 1].partition(":")
            headers[name.strip()] = value.strip()
            i += 2
        elif rest[i] == "--body":
            body = rest[i + 1].encode()
            i += 2
        else:
            raise SystemExit(f"unknown argument {rest[i]!r}")
    parts = urllib.parse.urlsplit(url)
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    out: dict[str, object] = {"status": None, "error": None, "len": 0, "location": None, "server": None, "head": ""}
    try:
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=10)
        # skip_host: the Host header comes from -H so the gateway sees exactly what we send.
        conn.putrequest(method, path, skip_host="Host" in headers, skip_accept_encoding=True)
        for name, value in headers.items():
            conn.putheader(name, value)
        if body is not None:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        data = resp.read()
        out.update(status=resp.status, len=len(data), location=resp.getheader("Location"),
                   server=resp.getheader("Server"), head=data[:200].decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001 - reported as data
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    print(json.dumps(out, ensure_ascii=True))
    return 0


def _tcp(argv: list[str]) -> int:
    pairs = list(zip(argv[0::2], argv[1::2], strict=False))
    for host, port in pairs:
        try:
            infos = socket.getaddrinfo(host, int(port), socket.AF_INET, socket.SOCK_STREAM)
        except socket.gaierror as exc:
            print(f"{host}:{port} closed dns:{exc.errno}")
            continue
        addr = infos[0][4]
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(2.5)
        try:
            s.connect(addr)
            print(f"{host}:{port} open")
        except OSError as exc:
            reason = "timeout" if isinstance(exc, (TimeoutError, socket.timeout)) else type(exc).__name__
            print(f"{host}:{port} closed {reason}")
        finally:
            s.close()
    return 0


def _infra_status(argv: list[str]) -> int:
    use_token = True
    if argv and argv[0] == "--no-token":
        use_token, argv = False, argv[1:]
    method, path = argv[0], argv[1]
    body = argv[2].encode() if len(argv) > 2 else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    if use_token:
        with open("/run/secrets/infra_status_token", encoding="utf-8") as fh:
            headers["Authorization"] = "Bearer " + fh.read().strip()
    conn = http.client.HTTPConnection("infra-status", 8000, timeout=40)
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    try:
        parsed: object = json.loads(raw)
    except ValueError:
        parsed = raw[:300].decode("utf-8", "replace")
    print(json.dumps({"status": resp.status, "body": parsed}, ensure_ascii=True))
    return 0


def main(argv: list[str]) -> int:
    if not argv:
        raise SystemExit(__doc__)
    cmd, rest = argv[0], argv[1:]
    if cmd == "http":
        return _http(rest)
    if cmd == "tcp":
        return _tcp(rest)
    if cmd == "infra-status":
        return _infra_status(rest)
    raise SystemExit(f"unknown command {cmd!r}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
