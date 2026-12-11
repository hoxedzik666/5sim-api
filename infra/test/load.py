"""Bounded HTTP/1.1 load client for the v2test stack (stdlib only, TEST ONLY - infra/test/README.md).

Runs in a throwaway container that shares the network namespace of v2test's test-client (source
address 172.30.0.10, the only peer whose CF-Connecting-IP the gateway trusts), so the client address
can be varied per request like Cloudflare would, without the test-client's 0.25 CPU limit:

    docker run --rm --pull never --name v2test-load --network container:v2test-test-client-1 \
        --read-only --cap-drop ALL --security-opt no-new-privileges:true --user 65534:65534 \
        --cpus 1.5 --memory 256m --pids-limit 64 --tmpfs /tmp:size=16m \
        -v "$PWD/infra/test/load.py:/load.py:ro" python:3.13-slim-bookworm \
        python /load.py --path /healthz --requests 2000 --concurrency 16 --ips 198.18.1.0/24 --procs 2

Options: --ips CIDR (round-robin client addresses) | --ip ADDR (one client), --rate R (paced start rate,
req/s; 0 = closed loop), --host (default shop.example.com), --target (default 172.30.0.20:8080),
--procs (client processes), --expect 200,429 (statuses not counted as errors), --label.
Output: one JSON line - counts per status, 429 source (gateway = nginx limit_req/limit_conn text body,
app = hub HTML page), latency percentiles in ms, req/s, transport errors, time/index of the first 429,
client CPU seconds (if it nears --cpus the client, not the stack, is the bottleneck).

Hard caps: 5000 requests, concurrency 50, private target addresses only. Prints no response bodies.
"""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import multiprocessing as mp
import resource
import secrets
import time

MAX_REQ, MAX_CONC = 5000, 50


def pct(xs, p):
    if not xs:
        return None
    k = (len(xs) - 1) * p / 100.0
    f = int(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


async def read_response(r):
    line = await r.readline()
    if not line:
        raise ConnectionError("closed")
    status = int(line.split()[1])
    clen, chunked, close = None, False, False
    while True:
        h = await r.readline()
        if h in (b"\r\n", b"\n", b""):
            break
        name, _, val = h.decode("latin-1").partition(":")
        n, v = name.strip().lower(), val.strip().lower()
        if n == "content-length":
            clen = int(v)
        elif n == "transfer-encoding" and "chunked" in v:
            chunked = True
        elif n == "connection" and v == "close":
            close = True
    body = b""
    if chunked:
        parts = []
        while True:
            size = int((await r.readline()).split(b";")[0], 16)
            if size == 0:
                await r.readline()
                break
            parts.append(await r.readexactly(size))
            await r.readexactly(2)
        body = b"".join(parts)
    elif clen is not None:
        body = await r.readexactly(clen)
    else:
        body = await r.read()
        close = True
    return status, body, close


def source_429(body: bytes) -> str:
    return "gateway" if body.startswith(b"Too Many Requests") else "app" if b"<" in body[:200] else "other"


async def worker(cfg, slots, res, t0):
    host, port = cfg["target"].rsplit(":", 1)
    conn = None
    while True:
        try:
            i = next(slots)
        except StopIteration:
            break
        if cfg["rate"]:
            due = t0 + i / cfg["rate"]
            d = due - time.perf_counter()
            if d > 0:
                await asyncio.sleep(d)
        ip = cfg["ips"][i % len(cfg["ips"])]
        req = (f"GET {cfg['path']} HTTP/1.1\r\nHost: {cfg['host']}\r\nUser-Agent: v2test-load/1\r\n"
               f"Accept: */*\r\nCF-Connecting-IP: {ip}\r\nCF-Ray: {secrets.token_hex(8)}-FRA\r\n"
               f"CF-IPCountry: DE\r\n\r\n").encode()
        start = time.perf_counter()
        try:
            if conn is None:
                conn = await asyncio.wait_for(asyncio.open_connection(host, int(port)), 5)
            conn[1].write(req)
            await conn[1].drain()
            status, body, close = await asyncio.wait_for(read_response(conn[0]), cfg["timeout"])
            el = (time.perf_counter() - start) * 1000
            res["lat"].append(el)
            res["status"][str(status)] = res["status"].get(str(status), 0) + 1
            if status == 429:
                s = source_429(body)
                res["src429"][s] = res["src429"].get(s, 0) + 1
                if res["first429"] is None:
                    res["first429"] = round(start - t0, 3)
                    res["first429_index"] = i
            if close:
                conn[1].close()
                conn = None
                res["reconnects"] += 1
        except Exception as e:  # noqa: BLE001 - counted, not raised
            res["errors"][type(e).__name__] = res["errors"].get(type(e).__name__, 0) + 1
            if conn:
                conn[1].close()
            conn = None
    if conn:
        conn[1].close()


def run_proc(cfg, idx, nreq, conc, q):
    async def main():
        res = {"lat": [], "status": {}, "src429": {}, "errors": {}, "first429": None, "first429_index": None,
               "reconnects": 0}
        # interleave request indices across processes so pacing/ips stay global
        slots = iter(range(idx, cfg["requests"], cfg["procs"]))
        t0 = cfg["t0"]
        d = t0 - time.perf_counter()
        if d > 0:
            await asyncio.sleep(d)   # common start for every process
        await asyncio.gather(*(worker(cfg, slots, res, t0) for _ in range(conc)))
        res["t_end"] = time.perf_counter()
        return res
    q.put(asyncio.run(main()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", default="172.30.0.20:8080")
    ap.add_argument("--host", default="shop.example.com")
    ap.add_argument("--path", required=True)
    ap.add_argument("--requests", type=int, required=True)
    ap.add_argument("--concurrency", type=int, required=True)
    ap.add_argument("--ips", default="198.18.0.0/24", help="client addresses (CIDR), round-robin")
    ap.add_argument("--ip", help="single client address")
    ap.add_argument("--rate", type=float, default=0, help="paced start rate (req/s), 0 = closed loop")
    ap.add_argument("--procs", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=35)
    ap.add_argument("--label", default="")
    ap.add_argument("--expect", default="200", help="comma-separated expected statuses")
    a = ap.parse_args()
    if not (1 <= a.requests <= MAX_REQ and 1 <= a.concurrency <= MAX_CONC):
        raise SystemExit(f"caps: requests<= {MAX_REQ}, concurrency <= {MAX_CONC}")
    if not ipaddress.ip_address(a.target.rsplit(":", 1)[0]).is_private:
        raise SystemExit("target must be a private address (local test stack only)")
    ips = [a.ip] if a.ip else [str(h) for h in ipaddress.ip_network(a.ips).hosts()]
    procs = max(1, min(a.procs, a.concurrency))
    cfg = {"target": a.target, "host": a.host, "path": a.path, "requests": a.requests, "rate": a.rate,
           "ips": ips, "timeout": a.timeout, "procs": procs}
    cfg["t0"] = time.perf_counter() + 0.5
    q = mp.get_context("fork").Queue()
    ps = []
    for i in range(procs):
        conc = a.concurrency // procs + (1 if i < a.concurrency % procs else 0)
        p = mp.get_context("fork").Process(target=run_proc, args=(cfg, i, a.requests, conc, q))
        p.start()
        ps.append(p)
    parts = [q.get() for _ in ps]
    for p in ps:
        p.join()
    lat = sorted(x for r in parts for x in r["lat"])
    status, src, errs = {}, {}, {}
    for r in parts:
        for d, o in ((r["status"], status), (r["src429"], src), (r["errors"], errs)):
            for k, v in d.items():
                o[k] = o.get(k, 0) + v
    wall = max(r["t_end"] for r in parts) - cfg["t0"]
    f429 = [r["first429"] for r in parts if r["first429"] is not None]
    f429i = [r["first429_index"] for r in parts if r["first429_index"] is not None]
    done = len(lat)
    nerr = sum(errs.values())
    expect = set(a.expect.split(","))
    unexpected = sum(v for k, v in status.items() if k not in expect)
    out = {"label": a.label, "path": a.path, "requests": a.requests, "concurrency": a.concurrency,
           "procs": procs, "rate": a.rate, "client_ips": len(ips), "completed": done, "wall_s": round(wall, 3),
           "rps": round(done / wall, 1) if wall > 0 else None,
           "p50": round(pct(lat, 50), 2) if lat else None, "p90": round(pct(lat, 90), 2) if lat else None,
           "p95": round(pct(lat, 95), 2) if lat else None, "p99": round(pct(lat, 99), 2) if lat else None,
           "max": round(lat[-1], 2) if lat else None, "status": status, "src429": src, "errors": errs,
           "expect": a.expect, "error_rate": round((nerr + unexpected) / a.requests, 4),
           "first429_s": min(f429) if f429 else None, "first429_index": min(f429i) if f429i else None,
           "reconnects": sum(r["reconnects"] for r in parts),
           "client_cpu_s": round(sum(getattr(resource.getrusage(w), f)
                                     for w in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)
                                     for f in ("ru_utime", "ru_stime")), 2)}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
