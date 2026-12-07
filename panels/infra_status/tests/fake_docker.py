"""A small in-process fake of the Docker Engine API (only what infra-status uses).

Runs a ThreadingHTTPServer on 127.0.0.1 with an ephemeral port. The inspect payloads deliberately
contain secrets (Env, Cmd, Mounts, health-check output, extra labels, IP/MAC addresses) so tests can
assert that none of them ever leaves infra-status.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

PROJECT = "platform"

# Values that must never appear in any infra-status response or log line.
SECRET_MARKERS = (
    "SUPERSECRET-ENV",
    "SECRET-CMD-ARG",
    "/srv/secret-mount",
    "SECRET-HEALTH-LOG",
    "TOPSECRET-LABEL",
    "SECRET-ENTRYPOINT",
    "172.30.0.5",
    "02:42:ac:1e:00:05",
    "SECRET-NET-OPTION",
)


def _cid(n: int) -> str:
    return f"{n:02x}" * 32


IDS = {
    "waf-gateway": _cid(1),
    "web": _cid(2),
    "worker-1": _cid(3),
    "worker-2": _cid(4),
    "db": _cid(5),
    "scheduler": _cid(6),
    "foreign-shop": _cid(7),
}
NET_IDS = {"edge": _cid(0x21), "data": _cid(0x22), "foreign": _cid(0x23)}


def _labels(service: str, project: str = PROJECT, plane: str | None = None, app: str | None = None) -> dict[str, str]:
    labels = {
        "com.docker.compose.project": project,
        "com.docker.compose.service": service,
        "com.docker.compose.config-hash": "abc123",
        "com.example.secret": "TOPSECRET-LABEL",
    }
    if plane:
        labels["platform.plane"] = plane
    if app:
        labels["platform.app"] = app
    return labels


def _inspect(state: str, *, health: str | None, started: str, restarts: int) -> dict[str, Any]:
    st: dict[str, Any] = {
        "Status": state,
        "Running": state == "running",
        "Pid": 4242,
        "StartedAt": started,
        "Error": "",
    }
    if health:
        st["Health"] = {
            "Status": health,
            "FailingStreak": 0,
            "Log": [{"ExitCode": 0, "Output": "ok SECRET-HEALTH-LOG"}],
        }
    return {
        "Id": "",
        "RestartCount": restarts,
        "State": st,
        "Path": "/entrypoint SECRET-ENTRYPOINT",
        "Args": ["--token", "SECRET-CMD-ARG"],
        "Config": {
            "Env": ["DB_PASSWORD=SUPERSECRET-ENV-1", "API_TOKEN=SUPERSECRET-ENV-2"],
            "Cmd": ["serve", "--key=SECRET-CMD-ARG"],
            "Labels": {"com.example.secret": "TOPSECRET-LABEL"},
        },
        "HostConfig": {"Binds": ["/srv/secret-mount:/data:ro"], "Privileged": False},
        "Mounts": [{"Source": "/srv/secret-mount", "Destination": "/data"}],
        "NetworkSettings": {"Networks": {"platform_edge": {"IPAddress": "172.30.0.5", "MacAddress": "02:42:ac:1e:00:05"}}},
    }


def _stats_v2() -> dict[str, Any]:
    return {
        "read": "2026-12-07T10:00:01Z",
        "cpu_stats": {"cpu_usage": {"total_usage": 400}, "system_cpu_usage": 2000, "online_cpus": 2},
        "precpu_stats": {"cpu_usage": {"total_usage": 200}, "system_cpu_usage": 1000},
        "memory_stats": {"usage": 100 * 2**20, "limit": 512 * 2**20, "stats": {"inactive_file": 20 * 2**20}},
        "pids_stats": {"current": 5, "limit": 64},
    }


def _stats_v1() -> dict[str, Any]:
    return {
        "cpu_stats": {"cpu_usage": {"total_usage": 300, "percpu_usage": [1, 2, 3, 4]}, "system_cpu_usage": 4000},
        "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 2000},
        "memory_stats": {"usage": 50 * 2**20, "limit": 2**63, "stats": {"total_inactive_file": 10 * 2**20, "cache": 1}},
        "pids_stats": {"current": 3},
    }


def default_state() -> dict[str, Any]:
    def container(
        key: str,
        service: str,
        state: str,
        *,
        project: str = PROJECT,
        plane: str | None = None,
        app: str | None = None,
        health: str | None = None,
        started: str = "2026-12-07T09:00:00.123456789Z",
        restarts: int = 0,
        image: str = "img:1",
        stats: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = IDS[key]
        inspect = _inspect(state, health=health, started=started, restarts=restarts)
        inspect["Id"] = cid
        return {
            "summary": {
                "Id": cid,
                "Names": [f"/{project}-{key}"],
                "Image": image,
                "Command": "serve --key=SECRET-CMD-ARG",
                "State": state,
                "Status": "Up 1 hour",
                "Labels": _labels(service, project, plane, app),
                "Mounts": [{"Source": "/srv/secret-mount"}],
                "NetworkSettings": {"Networks": {"x": {"IPAddress": "172.30.0.5"}}},
            },
            "inspect": inspect,
            "stats": stats if stats is not None else _stats_v2(),
        }

    containers = {
        IDS["waf-gateway"]: container(
            "waf-gateway", "waf-gateway", "running", plane="edge", app="hub", health="healthy", restarts=2,
            image="waf-gateway:2026.12",
        ),
        IDS["web"]: container("web", "web", "running", plane="app", app="hub", stats=_stats_v1()),
        IDS["worker-1"]: container("worker-1", "worker", "running", plane="app", app="hub"),
        IDS["worker-2"]: container("worker-2", "worker", "running", plane="app", app="hub"),
        IDS["db"]: container("db", "db", "running", plane="data", app="hub", health="healthy"),
        IDS["scheduler"]: container(
            "scheduler", "scheduler", "exited", plane="app", app="hub", started="0001-01-01T00:00:00Z"
        ),
        IDS["foreign-shop"]: container("foreign-shop", "shop", "running", project="other"),
    }

    def network(key: str, name: str, internal: bool, subnets: list[str], members: list[str], project: str = PROJECT) -> dict[str, Any]:
        nid = NET_IDS[key]
        labels = {"com.docker.compose.project": project, "com.docker.compose.network": key}
        attached = {
            cid: {"Name": f"c{i}", "IPv4Address": "172.30.0.5/24", "MacAddress": "02:42:ac:1e:00:05"}
            for i, cid in enumerate(members)
        }
        return {
            "summary": {"Id": nid, "Name": name, "Internal": internal, "Labels": labels},
            "inspect": {
                "Id": nid,
                "Name": name,
                "Internal": internal,
                "Labels": labels,
                "IPAM": {"Config": [{"Subnet": s} for s in subnets]},
                "Containers": attached,
                "Options": {"secret": "SECRET-NET-OPTION"},
            },
        }

    networks = {
        NET_IDS["edge"]: network("edge", "platform_edge", False, ["172.30.0.0/24"], [IDS["waf-gateway"], IDS["foreign-shop"]]),
        NET_IDS["data"]: network(
            "data", "platform_data-hub", True, ["fd00:30::/64", "172.30.11.0/24"],
            [IDS["web"], IDS["worker-1"], IDS["worker-2"], IDS["db"]],
        ),
        NET_IDS["foreign"]: network("foreign", "other_default", False, ["10.0.0.0/24"], [IDS["foreign-shop"]], project="other"),
    }
    return {"containers": containers, "networks": networks}


def _matches(labels: dict[str, str], wanted: list[str]) -> bool:
    for item in wanted:
        key, sep, value = item.partition("=")
        if sep:
            if labels.get(key) != value:
                return False
        elif key not in labels:
            return False
    return True


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        return  # clients hanging up mid-response (timeout tests) are expected


class FakeDocker:
    def __init__(self) -> None:
        self.state = default_state()
        self.requests: list[tuple[str, str]] = []
        self.restarted: list[str] = []
        # path prefix -> "500" | "redirect" | "oversize" | "garbage" | "slow" | "drip" | "list_not_array"
        self.faults: dict[str, str] = {}
        self.ignore_filters = False
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, status: int, body: Any = None, raw: bytes | None = None, headers: dict[str, str] | None = None) -> None:
                data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if data:
                    self.wfile.write(data)

            def _fault(self, path: str) -> bool:
                for prefix, kind in fake.faults.items():
                    if not path.startswith(prefix):
                        continue
                    if kind == "500":
                        self._send(500, {"message": "boom SUPERSECRET-ENV-err"})
                    elif kind == "redirect":
                        self._send(302, None, headers={"Location": "http://127.0.0.1:9/evil"})
                    elif kind == "oversize":
                        self._send(200, raw=b"[" + b'"x",' * (2 * 1024 * 1024) + b'"x"]')
                    elif kind == "garbage":
                        self._send(200, raw=b"<html>not json</html>")
                    elif kind == "list_not_array":
                        self._send(200, {"oops": True})
                    elif kind == "slow":
                        time.sleep(1.5)
                        self._send(200, [])
                    elif kind == "drip":
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        try:
                            for _ in range(40):
                                self.wfile.write(b" ")
                                self.wfile.flush()
                                time.sleep(0.1)
                        except OSError:
                            pass
                        self.close_connection = True
                    return True
                return False

            def _route(self, method: str) -> None:
                parts = urlsplit(self.path)
                path = parts.path
                query = parse_qs(parts.query)
                with fake._lock:
                    fake.requests.append((method, self.path))
                if self._fault(path):
                    return
                labels: list[str] = []
                if "filters" in query and not fake.ignore_filters:
                    labels = json.loads(query["filters"][0]).get("label", [])
                segs = [s for s in path.split("/") if s]
                if method == "GET" and segs == ["containers", "json"]:
                    out = [
                        copy.deepcopy(c["summary"])
                        for c in fake.state["containers"].values()
                        if _matches(c["summary"]["Labels"], labels)
                    ]
                    self._send(200, out)
                elif method == "GET" and len(segs) == 3 and segs[0] == "containers" and segs[2] == "json":
                    c = fake.state["containers"].get(segs[1])
                    self._send(200, copy.deepcopy(c["inspect"])) if c else self._send(404, {"message": "no such container"})
                elif method == "GET" and len(segs) == 3 and segs[0] == "containers" and segs[2] == "stats":
                    c = fake.state["containers"].get(segs[1])
                    self._send(200, copy.deepcopy(c["stats"])) if c else self._send(404, {"message": "no such container"})
                elif method == "POST" and len(segs) == 3 and segs[0] == "containers" and segs[2] == "restart":
                    if segs[1] in fake.state["containers"]:
                        with fake._lock:
                            fake.restarted.append(segs[1])
                        self._send(204)
                    else:
                        self._send(404, {"message": "no such container"})
                elif method == "GET" and segs == ["networks"]:
                    out = [
                        copy.deepcopy(n["summary"])
                        for n in fake.state["networks"].values()
                        if _matches(n["summary"]["Labels"], labels)
                    ]
                    self._send(200, out)
                elif method == "GET" and len(segs) == 2 and segs[0] == "networks":
                    n = fake.state["networks"].get(segs[1])
                    self._send(200, copy.deepcopy(n["inspect"])) if n else self._send(404, {"message": "no such network"})
                else:
                    self._send(404, {"message": "page not found"})

            def do_GET(self) -> None:
                self._route("GET")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                self._route("POST")

        self.server = _QuietServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    def start(self) -> FakeDocker:
        self._thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


if __name__ == "__main__":  # manual smoke runs: python -m panels.infra_status.tests.fake_docker
    import sys

    fake = FakeDocker()
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    if port:
        fake.server.server_close()
        fake.server = _QuietServer(("127.0.0.1", port), fake.server.RequestHandlerClass)
        fake._thread = threading.Thread(target=fake.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        fake.url = f"http://127.0.0.1:{port}"
    fake.start()
    print(f"fake docker on {fake.url}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        fake.stop()
