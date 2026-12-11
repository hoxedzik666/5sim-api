"""Mock app for the infra/deploy local test (project v2dep). Not used in production.

serve   : HTTP on $PORT with /healthz and /readyz (behaviour set by MODE baked into the image)
migrate : one-shot "migration" (exit 0, or 1 when MODE=badmigrate)
MODE: good | badhealth (/healthz 500) | badready (/readyz 503, /healthz 200) | badmigrate
"""

import http.server
import os
import sys

MODE = os.environ.get("MODE", "good")
with open("/srv/version") as _f:
    VERSION = _f.read().strip()


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server API
        code = 404
        if self.path == "/healthz":
            code = 500 if MODE == "badhealth" else 200
        elif self.path == "/readyz":
            code = 503 if MODE == "badready" else 200
        body = f"{VERSION} {code}\n".encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # keep the journal quiet
        pass


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "migrate":
        print(f"mock migrate {VERSION} mode={MODE}")
        sys.exit(1 if MODE == "badmigrate" else 0)
    http.server.ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "5000"))), Handler).serve_forever()  # noqa: S104
