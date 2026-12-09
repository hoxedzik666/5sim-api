"""v2test management-plane client (stdlib only), run on the host by infra/test/run.sh.

Connects to the published mgmt-gateway address (default 127.0.0.1:443) with an explicit SNI and
Host, optionally presenting a client certificate (mTLS, contract section 7). Never used in production.

    mgmt_client.py tls --sni NAME [--host NAME] [--cert PEM --key PEM] [--path /x] [-H 'N: v']...
        -> one JSON line: {"handshake": "ok"|"failed", "error": ..., "status": int|null,
                           "location": ..., "head": first 300 chars of the body,
                           "referrer_policy": ...}
    mgmt_client.py panel-publish --state FILE --email E --password-file F --cert PEM --key PEM
        -> signs in to waf.internal (enrolling TOTP on first use; the seed is kept in FILE, a 0600
           scratch file outside the repository), then presses "Publish" on /config, sending a fresh
           TOTP as step-up when the page asks for it. Prints JSON {"login": .., "publish": ..}.

TLS verification uses the throwaway server CA (--ca, default $V2TEST_DIR/tls/server-ca.crt) and the
SNI name. Nothing secret (password, TOTP seed, cookies) is printed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import html
import http.client
import json
import os
import re
import socket
import ssl
import struct
import sys
import time
import urllib.parse

ADDR = os.environ.get("V2TEST_MGMT_ADDR", "127.0.0.1")
PORT = int(os.environ.get("V2TEST_MGMT_PORT", "443"))


def _ctx(ca: str, cert: str | None, key: str | None) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca)
    if cert:
        ctx.load_cert_chain(cert, key)
    return ctx


class SNIConnection(http.client.HTTPSConnection):
    """HTTPS to ADDR:PORT, but SNI and certificate name check against `sni`."""

    def __init__(self, sni: str, ctx: ssl.SSLContext) -> None:
        super().__init__(ADDR, PORT, context=ctx, timeout=15)
        self._sni = sni
        self._sslctx = ctx

    def connect(self) -> None:  # noqa: D401
        sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock = self._sslctx.wrap_socket(sock, server_hostname=self._sni)


def _request(conn: http.client.HTTPSConnection, method: str, path: str, host: str,
             headers: dict[str, str] | None = None, body: bytes | None = None) -> http.client.HTTPResponse:
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    conn.putheader("Host", host)
    for k, v in (headers or {}).items():
        conn.putheader(k, v)
    if body is not None:
        conn.putheader("Content-Length", str(len(body)))
    conn.endheaders(body)
    return conn.getresponse()


def cmd_tls(a: argparse.Namespace) -> int:
    out: dict[str, object] = {"handshake": None, "error": None, "status": None, "location": None, "head": ""}
    headers = {}
    for h in a.H or []:
        k, _, v = h.partition(":")
        headers[k.strip()] = v.strip()
    try:
        conn = SNIConnection(a.sni, _ctx(a.ca, a.cert, a.key))
        conn.connect()
        out["handshake"] = "ok"
    except (ssl.SSLError, OSError) as exc:
        out.update(handshake="failed", error=f"{type(exc).__name__}: {exc}"[:200])
        print(json.dumps(out))
        return 0
    try:
        resp = _request(conn, "GET", a.path, a.host or a.sni, headers)
        data = resp.read()
        out.update(status=resp.status, location=resp.getheader("Location"), head=data[:300].decode("utf-8", "replace"),
                   referrer_policy=resp.getheader("Referrer-Policy"))
    except (http.client.HTTPException, ssl.SSLError, OSError) as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    print(json.dumps(out))
    return 0


# ── panel session ────────────────────────────────────────────────────────────────────────────────
def totp(secret_b32: str, step: int) -> str:
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


class Panel:
    def __init__(self, sni: str, ctx: ssl.SSLContext) -> None:
        self.sni, self.ctx, self.cookies = sni, ctx, {}
        self.origin = f"https://{sni}"

    def req(self, method: str, path: str, form: dict[str, str] | None = None) -> tuple[int, str | None, str]:
        conn = SNIConnection(self.sni, self.ctx)
        headers = {"Accept": "text/html"}
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form).encode()
            headers.update({"Content-Type": "application/x-www-form-urlencoded", "Origin": self.origin,
                            "Referer": self.origin + path})
        resp = _request(conn, method, path, self.sni, headers, body)
        for raw in resp.headers.get_all("Set-Cookie") or []:
            name, _, rest = raw.partition("=")
            value = rest.split(";", 1)[0]
            if value == "" or "Max-Age=0" in raw or "expires=Thu, 01 Jan 1970" in raw:
                self.cookies.pop(name.strip(), None)
            else:
                self.cookies[name.strip()] = value
        data = resp.read().decode("utf-8", "replace")
        conn.close()
        return resp.status, resp.getheader("Location"), data

    @staticmethod
    def csrf(page: str) -> str:
        m = re.search(r'name="csrf_token" value="([^"]+)"', page)
        if not m:
            raise RuntimeError("no csrf token on the page")
        return html.unescape(m.group(1))


def _fresh_step(state: dict) -> int:
    """A TOTP step strictly newer than every step used before (codes are accepted once)."""
    last = int(state.get("last_step", 0))
    while True:
        step = int(time.time()) // 30
        if step > last:
            state["last_step"] = step
            return step
        time.sleep(1)


def cmd_panel_publish(a: argparse.Namespace) -> int:
    state = {}
    if os.path.exists(a.state):
        with open(a.state, encoding="utf-8") as fh:
            state = json.load(fh)
    with open(a.password_file, encoding="utf-8") as fh:
        password = fh.read().strip()
    p = Panel("waf.internal", _ctx(a.ca, a.cert, a.key))
    result: dict[str, object] = {}

    st, loc, page = p.req("GET", "/login")
    st, loc, page = p.req("POST", "/login", {"csrf_token": p.csrf(page), "email": a.email, "password": password})
    if st != 302 or not (loc or "").endswith("/login/totp"):
        result["login"] = f"password step failed: HTTP {st}"
        print(json.dumps(result))
        return 1
    st, loc, page = p.req("GET", "/login/totp")
    m = re.search(r'class="manual-key">([A-Z2-7 ]+)<', page)
    if m:  # first sign-in: enrol the authenticator
        state["secret"] = m.group(1).replace(" ", "")
        result["enrolled"] = True
    if "secret" not in state:
        result["login"] = "no TOTP seed (enrolled earlier without this state file)"
        print(json.dumps(result))
        return 1
    code = totp(state["secret"], _fresh_step(state))
    st, loc, page = p.req("POST", "/login/totp", {"csrf_token": p.csrf(page), "code": code})
    fd = os.open(a.state, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    if st != 302:
        result["login"] = f"totp step failed: HTTP {st}"
        print(json.dumps(result))
        return 1
    result["login"] = "ok"

    st, loc, page = p.req("GET", "/config")
    result["config_page"] = st
    form = {"csrf_token": p.csrf(page)}
    if 'name="stepup_code"' in page:
        form["stepup_code"] = totp(state["secret"], _fresh_step(state))
        result["stepup"] = True
        with open(a.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
    st, loc, page = p.req("POST", "/config/publish", form)
    flash = re.findall(r'class="flash[^"]*"[^>]*>([^<]{0,160})<', page)
    if st == 302 and loc:
        st2, _, page2 = p.req("GET", urllib.parse.urlsplit(loc).path or "/config")
        flash = re.findall(r'class="flash[^"]*"[^>]*>([^<]{0,160})<', page2)
    result["publish"] = {"status": st, "location": loc, "flash": [html.unescape(f).strip() for f in flash]}
    print(json.dumps(result))
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="mgmt_client.py")
    default_ca = os.path.join(os.environ.get("V2TEST_DIR", "."), "tls", "server-ca.crt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tls")
    t.add_argument("--sni", required=True)
    t.add_argument("--host")
    t.add_argument("--cert")
    t.add_argument("--key")
    t.add_argument("--path", default="/")
    t.add_argument("--ca", default=default_ca)
    t.add_argument("-H", action="append")
    p = sub.add_parser("panel-publish")
    p.add_argument("--state", required=True)
    p.add_argument("--email", required=True)
    p.add_argument("--password-file", required=True)
    p.add_argument("--cert", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--ca", default=default_ca)
    a = ap.parse_args(argv)
    return cmd_tls(a) if a.cmd == "tls" else cmd_panel_publish(a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
