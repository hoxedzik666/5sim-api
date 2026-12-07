"""WAF panel pages: Overview, Events, Suspicious IPs, Payload cache, Deception (INFRA_V2 7.1).

Config-editing pages (Apps, Rules, Anti-DDoS, Config/publish) are in `views_config.py` on the same
blueprint. Every attacker-controlled value is rendered as escaped text through the `inert` filter.
"""

from __future__ import annotations

import base64
import ipaddress
from datetime import datetime, timedelta, timezone
from typing import Any

import sqlalchemy as sa
from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user

from panels.common import audit, csvsafe, runtime
from panels.common.auth import consume_stepup, require
from panels.common.extensions import db
from panels.waf_panel import chart, configdoc, iputil
from panels.waf_panel.deception import PROFILES
from panels.waf_panel.drafts import DraftError, current_doc, last_snapshot, pending_request, propose, published_version
from panels.waf_panel.models import ConfigVersion, Event, IpReputation, Payload

bp = Blueprint("waf", __name__)
EVENTS_PAGE = 100
CSV_MAX_ROWS = 10000
IP_CLEAR_KEEP_S = 7 * 86400
IP_CLEAR_MAX = 200
ACTIONS = ("allow", "log", "deceive", "challenge", "block")
STATES = ("clean", "watch", "suspicious", "confirmed")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def flash_draft_error(exc: DraftError) -> None:
    flash(exc.key, "danger")
    for detail in exc.details:
        flash(detail, "detail")


def _redis() -> Any:
    ext = current_app.extensions
    if "waf_redis" not in ext:
        from panels.common.redisconn import make_redis

        ext["waf_redis"] = make_redis(runtime.config())
    return ext["waf_redis"]


def sink_status() -> dict[str, Any] | None:
    """Stream length and consumer-group lag (panel Redis user: +xinfo +xlen only)."""
    client = _redis()
    if client is None:
        return None
    try:
        length = int(client.xlen("waf:events"))
        lag = None
        for group in client.xinfo_groups("waf:events"):
            name = group.get("name") or group.get(b"name")
            if name in ("sink", b"sink"):
                lag = group.get("lag", group.get(b"lag"))
        return {"length": length, "lag": lag}
    except Exception:  # noqa: BLE001 - status only; Redis down must not break the page
        return {"length": None, "lag": None, "error": True}


# ── Overview ─────────────────────────────────────────────────────────────────────────────────────
@bp.route("/")
@require("viewer")
def overview() -> Any:
    now = utcnow()
    day_ago = now - timedelta(hours=24)
    ev = Event.__table__
    kpi = db.session.execute(
        sa.select(
            sa.func.count(),
            sa.func.count().filter(ev.c.action == "deceive"),
            sa.func.count().filter(ev.c.would == "deceive"),
            sa.func.count().filter(ev.c.action.in_(("block", "challenge"))),
        ).where(ev.c.ts >= day_ago)
    ).one()
    ir = IpReputation.__table__
    ips = db.session.execute(
        sa.select(sa.func.count().filter(ir.c.state.in_(("suspicious", "confirmed"))),
                  sa.func.count().filter(ir.c.state == "confirmed")).where(ir.c.last_seen >= day_ago)
    ).one()

    start = (now - timedelta(hours=11)).replace(minute=0, second=0, microsecond=0)
    hour = sa.func.date_trunc("hour", ev.c.ts).label("h")
    counts: dict[tuple[datetime, str], int] = {}
    for h, action, n in db.session.execute(
        sa.select(hour, ev.c.action, sa.func.count()).where(ev.c.ts >= start).group_by(hour, ev.c.action)
    ):
        counts[(h.astimezone(timezone.utc), action)] = n
    rows = []
    for i in range(12):
        h = start + timedelta(hours=i)
        rows.append({"label": h.strftime("%H"), "hour": h.strftime("%H:00"),
                     **{a: counts.get((h, a), 0) for a in ACTIONS}})
    plot = chart.build(rows)

    rule = sa.func.unnest(ev.c.rule_ids).label("rule")
    sub = sa.select(rule).where(ev.c.ts >= day_ago).subquery()
    top_rules = db.session.execute(
        sa.select(sub.c.rule, sa.func.count()).group_by(sub.c.rule).order_by(sa.func.count().desc()).limit(5)
    ).all()
    doc = current_doc()
    rule_meta = {r["id"]: r for r in (doc.get("rules") or {}).get("rules", [])}
    per_app = {
        app: (dec, would) for app, dec, would in db.session.execute(
            sa.select(ev.c.app, sa.func.count().filter(ev.c.action == "deceive"),
                      sa.func.count().filter(ev.c.would == "deceive")).where(ev.c.ts >= day_ago).group_by(ev.c.app)
        )
    }
    snap = last_snapshot()
    snap_version = db.session.get(ConfigVersion, snap.config_version_id) if snap else None
    top_ips = db.session.scalars(
        sa.select(IpReputation).where(ir.c.last_seen >= day_ago).order_by(ir.c.score.desc()).limit(5)
    ).all()
    return render_template(
        "waf/overview.html", kpi=kpi, ips=ips, plot=plot, top_rules=top_rules, rule_meta=rule_meta,
        apps=doc["apps"]["apps"], per_app=per_app, snap=snap, snap_version=snap_version,
        pending=pending_request(), sink=sink_status(), top_ips=top_ips,
    )


# ── Events ───────────────────────────────────────────────────────────────────────────────────────
def _parse_dt(value: str) -> datetime | None:
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _event_filters() -> tuple[list[Any], dict[str, str]]:
    args = {k: request.args.get(k, "").strip()[:64] for k in ("app", "ip", "rule", "action", "since", "until")}
    conds: list[Any] = []
    if args["app"]:
        conds.append(Event.app == args["app"])
    if args["ip"]:
        net = iputil.parse_network(args["ip"]) if "/" in args["ip"] else None
        ip = iputil.parse_ip(args["ip"]) if net is None else None
        if net is None and ip is None:
            flash("events.error.ip", "danger")
        else:
            target = str(net) if net is not None else str(ipaddress.ip_network(str(ip)))
            conds.append(Event.client_ip.op("<<=")(sa.cast(target, Event.client_ip.type)))
    if args["rule"]:
        conds.append(Event.rule_ids.contains([args["rule"].upper()]))
    if args["action"] in ACTIONS:
        conds.append(Event.action == args["action"])
    since, until = _parse_dt(args["since"]), _parse_dt(args["until"])
    if since:
        conds.append(Event.ts >= since)
    if until:
        conds.append(Event.ts < until)
    return conds, args


@bp.route("/events")
@require("viewer")
def events() -> Any:
    conds, args = _event_filters()
    q = sa.select(Event).where(*conds).order_by(Event.id.desc())
    before = request.args.get("before", type=int)
    if before:
        q = q.where(Event.id < before)
    rows = db.session.scalars(q.limit(EVENTS_PAGE)).all()
    next_before = rows[-1].id if len(rows) == EVENTS_PAGE else None
    return render_template("waf/events.html", rows=rows, args=args, actions=ACTIONS, next_before=next_before)


@bp.route("/events/<int:event_id>")
@require("viewer")
def event_detail(event_id: int) -> Any:
    row = db.session.get(Event, event_id)
    if row is None:
        abort(404)
    return render_template("waf/event_detail.html", e=row)


def client_network(value: Any) -> str:
    """Redacted client address for exports: the /24 (IPv4) or /48 (IPv6) network."""
    raw = str(value or "")
    ip = iputil.parse_ip(raw.split("/")[0])
    return str(iputil.truncate(ip)) if ip else ""


@bp.route("/events/export.csv")
@require("operator")
def events_export() -> Any:
    conds, args = _event_filters()
    rows = db.session.scalars(sa.select(Event).where(*conds).order_by(Event.id.desc()).limit(CSV_MAX_ROWS)).all()
    header = ["ts", "app", "host", "method", "path", "mode", "action", "would", "recommended", "score", "rules",
              "signals", "reputation", "country", "client_network"]
    body = csvsafe.render(header, (
        [e.ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), e.app or "", e.host, e.method, e.path, e.mode,
         e.action, e.would or "", e.recommended, f"{e.score:g}", " ".join(e.rule_ids), " ".join(e.signals),
         e.rep_state or "", e.country or "", client_network(e.client_ip)] for e in rows
    ))
    audit.record("events.exported", "events", None, {"filters": {k: v for k, v in args.items() if v}, "rows": len(rows)})
    db.session.commit()
    return Response(body, mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=waf-events.csv"})


# ── Suspicious IPs ───────────────────────────────────────────────────────────────────────────────
def _cleared_map(doc: dict[str, Any]) -> dict[str, datetime]:
    out: dict[str, datetime] = {}
    for item in doc["settings"].get("ip_clear") or []:
        when = datetime.fromtimestamp(item["at"], tz=timezone.utc)
        if item["ip"] not in out or when > out[item["ip"]]:
            out[item["ip"]] = when
    return out


def exportable_rows(doc: dict[str, Any], rows: list[Any]) -> list[Any]:
    nets, cleared = configdoc.allow_networks(doc), _cleared_map(doc)
    return [r for r in rows if iputil.is_exportable(
        {"ip": str(r.ip), "state": r.state, "last_seen": r.last_seen}, nets, cleared)]


@bp.route("/ips")
@require("viewer")
def ips() -> Any:
    state = request.args.get("state", "")
    q = sa.select(IpReputation).order_by(IpReputation.score.desc(), IpReputation.last_seen.desc())
    if state in STATES:
        q = q.where(IpReputation.state == state)
    rows = db.session.scalars(q.limit(200)).all()
    doc = current_doc()
    exportable = {str(r.ip) for r in exportable_rows(doc, rows)}
    return render_template("waf/ips.html", rows=rows, state=state, states=STATES, exportable=exportable)


def _ip_from_form() -> str | None:
    ip = iputil.parse_ip(request.form.get("ip", "").strip())
    return str(ip) if ip else None


@bp.route("/ips/clear", methods=["POST"])
@require("operator")
def ip_clear() -> Any:
    ip = _ip_from_form()
    if ip is None:
        flash("ips.error.address", "danger")
        return redirect(url_for("waf.ips"))
    now = int(utcnow().timestamp())

    def mutate(doc: dict[str, Any]) -> None:
        keep = [c for c in doc["settings"].get("ip_clear") or [] if now - c["at"] < IP_CLEAR_KEEP_S and c["ip"] != ip]
        doc["settings"]["ip_clear"] = [*keep[-(IP_CLEAR_MAX - 1):], {"ip": ip, "at": now}]

    try:
        res = propose(mutate, "ips.cleared", comment=f"clear {ip}", publish=request.form.get("publish") == "1",
                      stepup_code=request.form.get("stepup_code"))
    except DraftError as exc:
        db.session.rollback()
        flash_draft_error(exc)
        return redirect(url_for("waf.ips"))
    db.session.commit()
    flash("flash.publish_requested" if res.publish_request else "flash.draft_saved", "success")
    return redirect(url_for("waf.ips"))


@bp.route("/ips/allowlist", methods=["POST"])
@require("owner")
def ip_allowlist() -> Any:
    ip = _ip_from_form()
    if ip is None:
        flash("ips.error.address", "danger")
        return redirect(url_for("waf.ips"))
    entry = str(ipaddress.ip_network(ip))

    def mutate(doc: dict[str, Any]) -> None:
        allow = list(doc["settings"].get("ip_allow") or [])
        if entry not in allow:
            allow.append(entry)
        doc["settings"]["ip_allow"] = allow

    try:
        res = propose(mutate, "ips.allowlisted", comment=f"allowlist {entry}", always_stepup=True,
                      publish=request.form.get("publish") == "1", stepup_code=request.form.get("stepup_code"))
    except DraftError as exc:
        db.session.rollback()
        flash_draft_error(exc)
        return redirect(url_for("waf.ips"))
    db.session.commit()
    flash("flash.publish_requested" if res.publish_request else "flash.draft_saved", "success")
    return redirect(url_for("waf.ips"))


@bp.route("/ips/export-cloudflare", methods=["POST"])
@require("owner")
def ip_export_cloudflare() -> Any:
    """D6: manual export of confirmed + exportable IPs as CSV (owner + step-up, audited)."""
    if not consume_stepup("ips.cloudflare_export", request.form.get("stepup_code")):
        db.session.rollback()
        flash("stepup.required", "danger")
        return redirect(url_for("waf.ips"))
    rows = db.session.scalars(
        sa.select(IpReputation).where(IpReputation.state == "confirmed").order_by(IpReputation.last_seen.desc())
    ).all()
    chosen = exportable_rows(current_doc(), list(rows))
    day = utcnow().strftime("%Y-%m-%d")
    body = csvsafe.render(None, ([str(r.ip), f"waf confirmed {day}"] for r in chosen))
    audit.record("ips.cloudflare_export", "ip_reputation", None, {"rows": len(chosen)})
    db.session.commit()
    return Response(body, mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=waf-cloudflare-{day}.csv"})


# ── Payload cache ────────────────────────────────────────────────────────────────────────────────
def payload_text(p: Any) -> str | None:
    if p.display:
        return p.display
    if p.excerpt_b64:
        try:
            return base64.b64decode(p.excerpt_b64).decode("utf-8", errors="backslashreplace")
        except ValueError:
            return None
    return None


@bp.route("/payloads")
@require("viewer")
def payloads() -> Any:
    if not current_user.has_role(runtime.config().payload_cache_role):
        abort(403)
    rows = db.session.scalars(sa.select(Payload).order_by(Payload.last_seen.desc()).limit(200)).all()
    return render_template("waf/payloads.html", rows=rows, text=payload_text)


# ── Deception ────────────────────────────────────────────────────────────────────────────────────
@bp.route("/deception")
@require("viewer")
def deception() -> Any:
    day_ago = utcnow() - timedelta(hours=24)
    ev = Event.__table__
    by_profile: dict[Any, int] = dict(db.session.execute(
        sa.select(ev.c.deception_profile, sa.func.count()).where(ev.c.ts >= day_ago, ev.c.action == "deceive")
        .group_by(ev.c.deception_profile)
    ).all())
    canary_hits = db.session.scalar(
        sa.select(sa.func.count()).where(ev.c.ts >= day_ago, ev.c.signals.contains(["canary"]))
    ) or 0
    doc = current_doc()
    return render_template("waf/deception.html", profiles=PROFILES, by_profile=by_profile, canary_hits=canary_hits,
                           apps=doc["apps"]["apps"], published=published_version())
