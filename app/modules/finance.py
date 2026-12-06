import csv
import io
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from flask import Response, jsonify, render_template, request

from app.common.auth import require
from app.common.crud import Column, CrudSpec, Filter, FormField, ensure_exists, iso, money, register
from app.common.errors import ApiError
from app.common.exports import csv_safe
from app.common.validation import F
from app.extensions import db
from app.jobs.handlers import budget_spend
from app.models import Budget, Integration, Project, UsageRecord
from app.modules import api, options, ui


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


MAX_COST = Decimal(10) ** 8
MAX_UNIT_COST = Decimal("999999.999999")  # NUMERIC(12,6)


def _usage_save(obj: UsageRecord, data: dict, is_new: bool) -> None:
    ensure_exists(Project, data.get("project_id"), "project_id")
    ensure_exists(Integration, data.get("integration_id"), "integration_id")
    quantity = data.get("quantity", obj.quantity)
    unit = data.get("unit_cost", obj.unit_cost)
    quantity = Decimal(1) if quantity is None else Decimal(quantity)  # 0 is a valid quantity
    unit = Decimal(0) if unit is None else Decimal(unit)
    cost = (quantity * unit).quantize(Decimal("0.000001"))
    if cost >= MAX_COST:  # the cost column is NUMERIC(14,6)
        raise ApiError("validation_error", "Validation failed", 422, fields={"quantity": "too_large"})
    data["cost"] = cost
    if is_new:
        data["source"] = "manual"


def usage_json(u: UsageRecord) -> dict:
    return {"id": u.id, "integration_id": u.integration_id, "project_id": u.project_id, "metric": u.metric,
            "quantity": money(u.quantity), "unit_cost": money(u.unit_cost), "cost": money(u.cost),
            "currency": u.currency, "source": u.source, "note": u.note, "occurred_at": iso(u.occurred_at)}


def usage_filters(query, args):
    if args.get("project_id", "").isdigit():
        query = query.where(UsageRecord.project_id == int(args["project_id"]))
    if args.get("integration_id", "").isdigit():
        query = query.where(UsageRecord.integration_id == int(args["integration_id"]))
    if args.get("metric"):
        query = query.where(UsageRecord.metric == args["metric"][:60])
    start, end = _parse_date(args.get("from")), _parse_date(args.get("to"))
    if start:
        query = query.where(UsageRecord.occurred_at >= start)
    if end:
        query = query.where(UsageRecord.occurred_at < end + timedelta(days=1))
    return query


usage_spec = CrudSpec(
    name="usage", model=UsageRecord, write_perm="usage.write",
    schema={
        "metric": F("str", required=True, max_len=60),
        "quantity": F("decimal", min_value=0, max_value=10**9, default=Decimal(1)),
        "unit_cost": F("decimal", min_value=0, max_value=MAX_UNIT_COST, default=Decimal(0)),
        "currency": F("currency", default="USD"),
        "project_id": F("id"),
        "integration_id": F("id"),
        "occurred_at": F("datetime"),
        "note": F("str", max_len=300, default=""),
    },
    form=[FormField("metric", help=True), FormField("quantity", "number"), FormField("unit_cost", "number"),
          FormField("currency"), FormField("project_id", "select", options.projects),
          FormField("integration_id", "select", options.integrations()), FormField("occurred_at", "datetime"),
          FormField("note")],
    columns=[Column("occurred_at", "datetime"), Column("metric", "link"), Column("project", "ref"),
             Column("integration", "ref"), Column("quantity"), Column("cost", "money"), Column("source")],
    filters=[Filter("project_id", options.projects), Filter("integration_id", options.integrations()),
             Filter("metric"), Filter("from"), Filter("to")],
    apply_filters=usage_filters, order_by=UsageRecord.occurred_at.desc(), serialize=usage_json,
    before_save=_usage_save,
)
register(ui, api, usage_spec)


def _budget_save(obj: Budget, data: dict, is_new: bool) -> None:
    scope = data.get("scope", obj.scope)
    scope_id = data.get("scope_id", obj.scope_id)
    if scope == "global":
        data["scope_id"] = None
    elif scope_id is None:
        raise ApiError("validation_error", "Validation failed", 422, fields={"scope_id": "required"})
    else:
        ensure_exists(Project if scope == "project" else Integration, scope_id, "scope_id")


def budget_json(b: Budget) -> dict:
    spend = budget_spend(b)
    return {"id": b.id, "name": b.name, "scope": b.scope, "scope_id": b.scope_id,
            "limit_amount": money(b.limit_amount), "currency": b.currency,
            "alert_threshold_pct": b.alert_threshold_pct, "current_spend": money(spend),
            "used_pct": int(spend * 100 / b.limit_amount) if b.limit_amount else None}


budgets_spec = CrudSpec(
    name="budgets", model=Budget, write_perm="budgets.write",
    schema={
        "name": F("str", required=True, max_len=120),
        "scope": F("str", required=True, choices=options.BUDGET_SCOPES),
        "scope_id": F("id"),
        "limit_amount": F("decimal", required=True, min_value=0.01, max_value=10**9),
        "currency": F("currency", default="USD"),
        "alert_threshold_pct": F("int", min_value=1, max_value=100, default=80),
    },
    form=[FormField("name"), FormField("scope", "select", options.enum(options.BUDGET_SCOPES, "scope"), translate_options=True),
          FormField("scope_id", "number", help=True), FormField("limit_amount", "number"),
          FormField("currency"), FormField("alert_threshold_pct", "number")],
    columns=[Column("name", "link"), Column("scope", "enum:scope"), Column("limit_amount", "money"),
             Column("spend", "budget")],
    order_by=Budget.name, serialize=budget_json, before_save=_budget_save, sets_created_by=False,
    detail_template="finance/budget_detail.html",
    detail_context=lambda b: {"spend": budget_spend(b)},
)
register(ui, api, budgets_spec)


def _export_rows(args):
    query = usage_filters(db.select(UsageRecord), args).order_by(UsageRecord.occurred_at).limit(50000)
    return [usage_json(u) for u in db.session.scalars(query)]


@ui.route("/usage/export")
@require("view")
def usage_export():
    args = {k: v for k, v in request.args.items() if v}
    rows = _export_rows(args)
    if args.get("format") == "json":
        return Response(json.dumps(rows, indent=1), mimetype="application/json",
                        headers={"Content-Disposition": "attachment; filename=usage.json"})
    buf = io.StringIO()
    fields = ["id", "occurred_at", "metric", "quantity", "unit_cost", "cost", "currency", "project_id",
              "integration_id", "source", "note"]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: csv_safe(v) for k, v in row.items()})
    return Response(buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=usage.csv"})


def usage_summary(args: dict) -> dict:
    base = usage_filters(db.select(UsageRecord), args).subquery()
    by_project = db.session.execute(
        db.select(Project.name, base.c.currency, db.func.sum(base.c.cost))
        .select_from(base).outerjoin(Project, Project.id == base.c.project_id)
        .group_by(Project.name, base.c.currency).order_by(db.func.sum(base.c.cost).desc())
    ).all()
    by_integration = db.session.execute(
        db.select(Integration.name, base.c.currency, db.func.sum(base.c.cost), db.func.sum(base.c.quantity))
        .select_from(base).outerjoin(Integration, Integration.id == base.c.integration_id)
        .group_by(Integration.name, base.c.currency).order_by(db.func.sum(base.c.cost).desc())
    ).all()
    return {"by_project": [{"project": r[0], "currency": r[1], "cost": money(r[2])} for r in by_project],
            "by_integration": [{"integration": r[0], "currency": r[1], "cost": money(r[2]), "quantity": money(r[3])}
                               for r in by_integration]}


@ui.route("/costs/")
@require("view")
def costs():
    args = {k: v for k, v in request.args.items() if v}
    if "from" not in args:
        args["from"] = datetime.now(timezone.utc).replace(day=1).date().isoformat()
    budgets = db.session.scalars(db.select(Budget).order_by(Budget.name)).all()
    return render_template("finance/costs.html", summary=usage_summary(args), args=args,
                           budgets=[(b, budget_spend(b)) for b in budgets],
                           projects=options.projects(), integrations=options.integrations()())


@api.route("/usage/summary")
@require("view")
def usage_summary_api():
    return jsonify(usage_summary({k: v for k, v in request.args.items() if v}))
