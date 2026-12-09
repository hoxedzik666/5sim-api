"""Gunicorn settings shared by every panel web process (waf-panel, infra-admin, infra-status).

Contract (INFRA_V2_CONTRACTS section 1): listens on 8000 inside the container, runs as uid 10001
with a read-only root filesystem and /tmp on tmpfs. The access log never carries query strings
(`%(U)s` is the path only) or header values other than the gateway's request id.
"""

import os

bind = "0.0.0.0:8000"
workers = int(os.environ.get("GUNICORN_WORKERS", "2"))
threads = 1
worker_class = "sync"
timeout = 60  # >= 30: infra-status restart calls take up to ~15 s
graceful_timeout = 20
keepalive = 5
# Read-only root filesystem: worker heartbeat files go to the tmpfs.
worker_tmp_dir = "/tmp"  # noqa: S108 - tmpfs mount in the container, not a shared directory  # nosec B108

# Only the local host may set X-Forwarded-* for gunicorn itself; the app applies Werkzeug's ProxyFix
# with TRUSTED_PROXIES hops (panels.common.security), so the mgmt-gateway's headers are honoured
# exactly once and nothing else can spoof them.
forwarded_allow_ips = os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1")
proxy_allow_ips = "127.0.0.1"

# Request limits (the mgmt-gateway enforces its own; these keep a worker from parsing junk).
limit_request_line = 4094
limit_request_fields = 60
limit_request_field_size = 8190

accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOG_LEVEL", "info")
# Path without the query string, status, size, duration in microseconds and the gateway request id.
access_log_format = '%(h)s "%(m)s %(U)s" %(s)s %(B)s %(D)s rid=%({x-request-id}i)s'
proc_name = "platform-panel"
# gunicorn >= 26 opens a control socket under $HOME/.gunicorn by default; the root filesystem is
# read-only and nothing uses it, so it is disabled (the path is kept on the tmpfs in case a version
# ignores the switch).
control_socket_disable = True
control_socket = "/tmp/gunicorn.ctl"  # noqa: S108 - tmpfs  # nosec B108

preload_app = False
