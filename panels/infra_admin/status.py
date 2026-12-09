"""Turn infra-status responses into page rows (pure, no I/O).

infra-status already filters Docker data to an allow-list; the panel validates the shapes again and
keeps only the fields it renders (defence in depth: a compromised or buggy sidecar cannot push extra
data into a page). Every string from here is rendered with `| inert` and autoescaping.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from panels.infra_admin.design import PLANES

STR_CAP = 256
MAX_ROWS = 500
BACKUP_MAX_AGE_S = 26 * 3600
RESTORE_TEST_MAX_AGE_S = 31 * 86400
# Off-site backups (D10, infra/backup): hourly snapshots, weekly check and restore-verify.
OFFSITE_MAX_AGE_S = int(2.5 * 3600)
OFFSITE_CHECK_MAX_AGE_S = 8 * 86400
CERT_WARN_S = 30 * 86400
HOST_FILE_STALE_S = 10 * 60  # written every minute by a systemd timer
PEER_REVIEW_S = 30 * 86400  # INFRA_V2 8: peers without a handshake for 30 days are reviewed
PEER_ACTIVE_S = 180  # WireGuard re-handshakes every 2 minutes while traffic flows
METER_WARN = 80
METER_CRIT = 95
EXPECTED_DATABASES = ("hub", "waf")
EXPECTED_CERTS = ("mgmt-server", "mgmt-client-ca", "mgmt-client-crl")
_STATES = frozenset({"created", "running", "paused", "restarting", "removing", "exited", "dead"})
_HEALTH = frozenset({"starting", "healthy", "unhealthy", "none"})
_FRACTION = re.compile(r"(\.\d{6})\d+")


# ── primitives ──────────────────────────────────────────────────────────────────────────────────
def _str(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return value[:STR_CAP]


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _rows(raw: Any) -> list[dict[str, Any]] | None:
    if not isinstance(raw, list):
        return None
    return [r for r in raw[:MAX_ROWS] if isinstance(r, dict)]


def now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


def parse_ts(value: str | None) -> datetime | None:
    """RFC 3339 from Docker (nanoseconds, `Z`) -> aware datetime."""
    if not value:
        return None
    text = _FRACTION.sub(r"\1", value.strip()).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def fmt_duration(seconds: float | None) -> str:
    """Compact, language-neutral: `45 s`, `12 min`, `5 h 3 min`, `3 d 4 h`."""
    if seconds is None:
        return "—"
    s = max(0, int(seconds))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60} min"
    return f"{s // 86400} d {s % 86400 // 3600} h"


def fmt_bytes(value: float | None) -> str:
    if value is None:
        return "—"
    n = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{int(n)} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TiB"  # pragma: no cover


def meter_step(pct: float | None) -> int:
    """Width class step for `.v-0` ... `.v-100` (CSP-clean meters: no inline style)."""
    if pct is None or pct <= 0:
        return 0
    return int(min(100, math.ceil(pct / 10.0) * 10))


def meter_level(pct: float | None) -> str:
    if pct is None:
        return "ok"
    if pct >= METER_CRIT:
        return "crit"
    if pct >= METER_WARN:
        return "warn"
    return "ok"


def image_tag(image: str | None) -> str:
    """`registry/name:tag@sha256:abc...` -> `tag`; digest only -> `sha256:abcdef123456`."""
    if not image:
        return "—"
    ref, _, digest = image.partition("@")
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        return last.rsplit(":", 1)[1]
    if digest:
        return digest[:19]
    return "latest" if not image.startswith("sha256:") else image[:19]


# ── services ────────────────────────────────────────────────────────────────────────────────────
@dataclass
class ServiceRow:
    service: str | None
    name: str | None
    plane: str | None
    app: str | None
    state: str | None
    health: str | None
    image: str | None
    restart_count: int | None
    started_at: str | None

    @property
    def tag(self) -> str:
        return image_tag(self.image)

    @property
    def dot(self) -> str:
        """`.health.is-*` class."""
        if self.state == "running":
            if self.health == "unhealthy":
                return "unhealthy"
            if self.health == "starting":
                return "starting"
            return "healthy"
        if self.state in ("restarting", "created"):
            return "starting"
        if self.state == "dead":
            return "unhealthy"
        return "stopped"

    def uptime(self, now: float) -> str:
        if self.state != "running":
            return "—"
        started = parse_ts(self.started_at)
        return fmt_duration(now - started.timestamp()) if started else "—"


def containers(raw: Any) -> list[ServiceRow] | None:
    rows = _rows(raw)
    if rows is None:
        return None
    out = []
    for r in rows:
        state, health = r.get("state"), r.get("health")
        out.append(ServiceRow(
            service=_str(r.get("service")), name=_str(r.get("name")), plane=_str(r.get("plane")),
            app=_str(r.get("app")), state=state if state in _STATES else None,
            health=health if health in _HEALTH else None, image=_str(r.get("image")),
            restart_count=_int(r.get("restart_count")), started_at=_str(r.get("started_at")),
        ))
    return out


def group_by_plane(rows: list[ServiceRow]) -> list[tuple[str, list[ServiceRow]]]:
    """[(plane key, rows)] in PLANES order; unknown or missing planes go to `other`."""
    groups: dict[str, list[ServiceRow]] = {}
    for row in rows:
        key = row.plane if row.plane in PLANES else "other"
        groups.setdefault(key, []).append(row)
    order = [*PLANES, "other"]
    return [(k, sorted(groups[k], key=lambda r: (r.app or "", r.service or "", r.name or ""))) for k in order if k in groups]


# ── resources ───────────────────────────────────────────────────────────────────────────────────
@dataclass
class Meter:
    value: float | None
    limit: float | None
    pct: float | None

    @property
    def step(self) -> int:
        return meter_step(self.pct)

    @property
    def level(self) -> str:
        return meter_level(self.pct)


def _meter(value: float | None, limit: float | None) -> Meter:
    pct = round(value / limit * 100.0, 1) if value is not None and limit else None
    return Meter(value, limit, pct)


@dataclass
class StatsRow:
    service: str | None
    cpu: Meter
    mem: Meter
    pids: Meter


def stats(raw: Any) -> list[StatsRow] | None:
    rows = _rows(raw)
    if rows is None:
        return None
    out = []
    for r in rows:
        cpu = _num(r.get("cpu_pct"))
        out.append(StatsRow(
            service=_str(r.get("service")),
            cpu=Meter(cpu, None, cpu),
            mem=_meter(_num(r.get("mem_bytes")), _num(r.get("mem_limit"))),
            pids=_meter(_num(r.get("pids")), _num(r.get("pids_limit"))),
        ))
    out.sort(key=lambda s: s.service or "")
    return out


# ── networks ────────────────────────────────────────────────────────────────────────────────────
def networks(raw: Any) -> list[dict[str, Any]] | None:
    rows = _rows(raw)
    if rows is None:
        return None
    out = []
    for r in rows:
        members = r.get("members")
        internal = r.get("internal")
        out.append({
            "name": _str(r.get("name")),
            "internal": internal if isinstance(internal, bool) else None,
            "subnet": _str(r.get("subnet")),
            "members": [m[:STR_CAP] for m in members[:MAX_ROWS] if isinstance(m, str)] if isinstance(members, list) else [],
        })
    return out


# ── host files (/v1/host) ───────────────────────────────────────────────────────────────────────
def host_section(raw: Any, kind: str) -> dict[str, Any] | None:
    """One of `wireguard`, `backups`, `certs`; None when infra-status reported no data (null)."""
    if not isinstance(raw, dict):
        return None
    section = raw.get(kind)
    return section if isinstance(section, dict) else None


def _age(epoch: int | None, now: float) -> float | None:
    return None if not epoch else max(0.0, now - epoch)


def stale(section: dict[str, Any] | None, now: float) -> bool:
    age = _age(_int((section or {}).get("generated_at")), now)
    return age is None or age > HOST_FILE_STALE_S


@dataclass
class PeerRow:
    name: str | None
    key_hint: str
    handshake_age: float | None  # None = never

    rx: int | None
    tx: int | None

    @property
    def level(self) -> str:
        if self.handshake_age is None or self.handshake_age > PEER_REVIEW_S:
            return "warning"
        return "success" if self.handshake_age <= PEER_ACTIVE_S else "neutral"


def wireguard(section: dict[str, Any] | None, now: float) -> list[PeerRow] | None:
    peers = _rows((section or {}).get("peers")) if section else None
    if peers is None:
        return None
    out = []
    for p in peers:
        key = _str(p.get("public_key")) or ""
        out.append(PeerRow(name=_str(p.get("name")), key_hint=(key[:8] + "…") if key else "—",
                           handshake_age=_age(_int(p.get("latest_handshake")), now),
                           rx=_int(p.get("rx")), tx=_int(p.get("tx"))))
    out.sort(key=lambda r: (r.name is None, r.name or "", r.key_hint))
    return out


@dataclass
class BackupRow:
    database: str
    file: str | None
    size: int | None
    age: float | None  # None = no backup found

    @property
    def too_old(self) -> bool:
        return self.age is None or self.age > BACKUP_MAX_AGE_S


def backups(section: dict[str, Any] | None, now: float) -> tuple[list[BackupRow], float | None, bool] | None:
    """(latest backup per database, restore-test age, restore test too old) or None (no data)."""
    entries = _rows((section or {}).get("backups")) if section else None
    if entries is None or section is None:
        return None
    latest: dict[str, dict[str, Any]] = {}
    for b in entries:
        db_name = _str(b.get("database"))
        mtime = _int(b.get("mtime"))
        if not db_name or mtime is None:
            continue
        if db_name not in latest or mtime > latest[db_name]["mtime"]:
            latest[db_name] = {"mtime": mtime, "file": _str(b.get("file")), "size": _int(b.get("size"))}
    names = list(EXPECTED_DATABASES) + sorted(set(latest) - set(EXPECTED_DATABASES))
    rows = []
    for name in names:
        hit = latest.get(name)
        rows.append(BackupRow(database=name, file=hit["file"] if hit else None, size=hit["size"] if hit else None,
                              age=_age(hit["mtime"], now) if hit else None))
    restore_age = _age(_int(section.get("last_restore_test")), now)
    return rows, restore_age, restore_age is None or restore_age > RESTORE_TEST_MAX_AGE_S


@dataclass
class OffsiteView:
    snapshot: str | None
    offsite_age: float | None  # None = no successful off-site snapshot recorded
    run_ok: bool | None
    run_error: str | None
    check_age: float | None
    restore_ok: bool | None
    restore_age: float | None
    restore_duration_s: float | None

    @property
    def offsite_level(self) -> str:
        if self.offsite_age is None:
            return "danger"
        return "warning" if self.offsite_age > OFFSITE_MAX_AGE_S else "success"

    @property
    def run_level(self) -> str:
        if self.run_ok is None:
            return "neutral"
        return "success" if self.run_ok else "danger"

    @property
    def check_level(self) -> str:
        return "warning" if self.check_age is None or self.check_age > OFFSITE_CHECK_MAX_AGE_S else "success"

    @property
    def restore_level(self) -> str:
        if self.restore_ok is False:
            return "danger"
        if self.restore_age is None or self.restore_age > OFFSITE_CHECK_MAX_AGE_S:
            return "warning"
        return "success"


def offsite(section: dict[str, Any] | None, now: float) -> OffsiteView | None:
    """Off-site (restic) state from backups.json `offsite`; None when the host reports none."""
    raw = (section or {}).get("offsite")
    if not isinstance(raw, dict):
        return None
    snap = _str(raw.get("last_offsite_snapshot"))
    run_ok = raw.get("last_run_ok")
    restore_ok = raw.get("last_restore_ok")
    return OffsiteView(
        snapshot=snap[:12] if snap else None,
        offsite_age=_age(_int(raw.get("last_offsite_ok")), now),
        run_ok=run_ok if isinstance(run_ok, bool) else None,
        run_error=(_str(raw.get("last_run_error")) or None) if run_ok is False else None,
        check_age=_age(_int(raw.get("last_check_ok")), now),
        restore_ok=restore_ok if isinstance(restore_ok, bool) else None,
        restore_age=_age(_int(raw.get("last_restore_test")), now),
        restore_duration_s=_num(raw.get("last_restore_duration_s")),
    )


@dataclass
class CertRow:
    name: str
    subject: str | None
    not_after: int | None
    left: float | None  # seconds until expiry (negative = expired); None = not reported

    @property
    def level(self) -> str:
        if self.left is None or self.left <= 0:
            return "danger"
        return "warning" if self.left < CERT_WARN_S else "success"

    @property
    def days_left(self) -> int | None:
        return None if self.left is None else math.floor(self.left / 86400)


def certs(section: dict[str, Any] | None, now: float) -> list[CertRow] | None:
    entries = _rows((section or {}).get("certs")) if section else None
    if entries is None:
        return None
    found: dict[str, CertRow] = {}
    for c in entries:
        name = _str(c.get("name"))
        if not name:
            continue
        not_after = _int(c.get("not_after"))
        found[name] = CertRow(name=name, subject=_str(c.get("subject")), not_after=not_after,
                              left=(not_after - now) if not_after else None)
    names = list(EXPECTED_CERTS) + sorted(set(found) - set(EXPECTED_CERTS))
    return [found.get(n) or CertRow(name=n, subject=None, not_after=None, left=None) for n in names]
