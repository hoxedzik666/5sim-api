"""``aie bench``: a small, bounded HTTP latency benchmark for the local stack only.

Refuses any target that is not loopback or a private (RFC 1918 / ULA) address, so it can never load
test a third-party system. Bounded: at most 5000 requests and 64 concurrent workers, no redirects.
Reports throughput and p50/p90/p99 latency; for serious load tests use wrk/k6 against a staging stack.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from ..common import AieError, emit
from .diagnostics import _NoRedirect

MAX_REQUESTS = 5000
MAX_CONCURRENCY = 64
CLOUD_METADATA_V6 = ipaddress.ip_network("fd00:ec2::/64")


def check_target(url: str) -> None:
    """Only IP literals (or localhost) in loopback/private ranges: a host name could be re-resolved to a
    public address between this check and the requests (DNS rebinding)."""
    parts = urllib.parse.urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise AieError("target must be an http(s) URL")
    if parts.hostname == "localhost":
        return
    try:
        ip = ipaddress.ip_address(parts.hostname)
    except ValueError as exc:
        raise AieError(f"{parts.hostname}: use an IP address (or localhost); host names are not benchmarked") from exc
    if not (ip.is_loopback or ip.is_private) or ip.is_link_local or ip.is_multicast or ip in CLOUD_METADATA_V6:
        raise AieError(f"{ip}: bench only targets loopback or private addresses")


def percentile(sorted_values: list[float], q: float) -> float:
    if not sorted_values:
        return 0.0
    k = min(len(sorted_values) - 1, max(0, round(q / 100 * (len(sorted_values) - 1))))
    return sorted_values[k]


def bench(url: str, requests: int, concurrency: int, timeout: float) -> dict:
    if not 1 <= requests <= MAX_REQUESTS:
        raise AieError(f"--requests must be 1..{MAX_REQUESTS}")
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        raise AieError(f"--concurrency must be 1..{MAX_CONCURRENCY}")
    if not 0 < timeout <= 60:
        raise AieError("--timeout must be in (0, 60]")
    check_target(url)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)  # never via a proxy

    def one(_: int) -> tuple[float, int | None]:
        t0 = time.perf_counter()
        try:
            with opener.open(url, timeout=timeout) as resp:  # noqa: S310 - target validated as local
                resp.read()
                code: int | None = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        except (urllib.error.URLError, OSError):
            code = None
        return time.perf_counter() - t0, code

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(one, range(requests)))
    elapsed = time.perf_counter() - started
    lat = sorted(r[0] for r in results)
    codes: dict[str, int] = {}
    for _, c in results:
        codes[str(c)] = codes.get(str(c), 0) + 1
    return {"url": url, "requests": requests, "concurrency": concurrency, "seconds": round(elapsed, 3),
            "rps": round(requests / elapsed, 1) if elapsed else 0.0,
            "p50_ms": round(percentile(lat, 50) * 1000, 2), "p90_ms": round(percentile(lat, 90) * 1000, 2),
            "p99_ms": round(percentile(lat, 99) * 1000, 2), "max_ms": round(lat[-1] * 1000, 2) if lat else 0.0,
            "status": codes, "errors": codes.get("None", 0)}


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("bench", help="bounded latency benchmark of a LOCAL endpoint (loopback/private only)")
    p.add_argument("url")
    p.add_argument("--requests", type=int, default=200)
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument("--timeout", type=float, default=5.0)
    p.add_argument("--format", choices=("text", "json"), default="text")
    p.set_defaults(func=cmd_bench)


def cmd_bench(a: argparse.Namespace) -> int:
    r = bench(a.url, a.requests, a.concurrency, a.timeout)
    if a.format == "json":
        emit(json.dumps(r, indent=2))
    else:
        emit(f"{r['url']}: {r['requests']} requests, concurrency {r['concurrency']}, {r['seconds']}s, {r['rps']} req/s")
        emit(f"  latency p50 {r['p50_ms']} ms, p90 {r['p90_ms']} ms, p99 {r['p99_ms']} ms, max {r['max_ms']} ms")
        emit(f"  status {r['status']}")
    return 1 if r["errors"] else 0
