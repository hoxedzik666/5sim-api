"""One spec per entity → HTML pages (list/new/detail/edit/delete) and /api/v1 JSON routes."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from sqlalchemy.exc import IntegrityError

from app.common import audit
from app.common.auth import can, require
from app.common.errors import ApiError, not_found
from app.common.validation import F, validate
from app.extensions import db

PAGE_SIZE = 50


@dataclass
class FormField:
    name: str
    widget: str = "text"  # text, textarea, select, number, checkbox, url, tags, datetime, password
    options: Callable[[], list[tuple[Any, str]]] | None = None
    help: bool = False
    translate_options: bool = False


@dataclass
class Column:
    attr: str
    kind: str = "text"  # text, status, tags, datetime, bool, link, money, price, ref
    getter: Callable[[Any], Any] | None = None


@dataclass
class Filter:
    param: str
    options: Callable[[], list[tuple[Any, str]]] | None = None
    translate_options: bool = False


@dataclass
class CrudSpec:
    name: str
    model: Any
    schema: dict[str, F]
    form: list[FormField]
    columns: list[Column]
    serialize: Callable[[Any], dict[str, Any]]
    write_perm: str
    read_perm: str = "view"
    filters: list[Filter] = field(default_factory=list)
    apply_filters: Callable[[Any, dict[str, str]], Any] | None = None
    order_by: Any = None
    before_save: Callable[[Any, dict[str, Any], bool], None] | None = None
    after_save: Callable[[Any, dict[str, Any], bool], None] | None = None
    before_delete: Callable[[Any], None] | None = None
    # Replaces the default delete (hook + audit `<type>.deleted` + db delete). It must record its
    # own audit event and leave the commit to the engine.
    delete_fn: Callable[[Any], None] | None = None
    detail_template: str | None = None
    detail_context: Callable[[Any], dict[str, Any]] | None = None
    sets_created_by: bool = True
    allow_delete: bool = True

    @property
    def audit_type(self) -> str:
        return self.name.rstrip("s")


# ── services ─────────────────────────────────────────────────────────────────
def get_or_404(spec: CrudSpec, obj_id: int):
    obj = db.session.get(spec.model, obj_id)
    if obj is None:
        raise not_found(spec.audit_type)
    return obj


def list_query(spec: CrudSpec, args: dict[str, str]):
    query = db.select(spec.model)
    if spec.apply_filters:
        query = spec.apply_filters(query, args)
    if spec.order_by is not None:
        query = query.order_by(*spec.order_by) if isinstance(spec.order_by, (list, tuple)) else query.order_by(spec.order_by)
    return query


def paginate(query, page: int, size: int = PAGE_SIZE):
    total = db.session.scalar(db.select(db.func.count()).select_from(query.order_by(None).subquery()))
    items = list(db.session.scalars(query.limit(size).offset((page - 1) * size)))
    return items, int(total or 0)


def _apply(spec: CrudSpec, obj: Any, data: dict[str, Any], is_new: bool,
           before: dict[str, Any] | None = None) -> None:
    from flask_login import current_user

    if spec.before_save:
        spec.before_save(obj, data, is_new)
    if before is not None:  # snapshot after the hooks, so derived keys they add are compared too
        before.update({k: getattr(obj, k, None) for k in data if not k.startswith("_") and hasattr(obj, k)})
    for key, value in data.items():
        if key.startswith("_"):
            continue
        if hasattr(obj, key):
            setattr(obj, key, value)
    if is_new and spec.sets_created_by and hasattr(obj, "created_by") and current_user.is_authenticated:
        obj.created_by = current_user.id


def _integrity_error(exc: IntegrityError) -> ApiError:
    """Map a database constraint error to an API error: a NOT NULL violation is a validation error on
    that field (422); anything else (unique, foreign key) is a conflict (409)."""
    orig = getattr(exc, "orig", None)
    if getattr(orig, "pgcode", None) == "23502":
        column = getattr(getattr(orig, "diag", None), "column_name", None) or "form"
        return ApiError("validation_error", "Validation failed", 422, fields={column: "required"})
    return ApiError("conflict", "Conflicts with an existing record", 409)


def _commit_or_conflict() -> None:
    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise _integrity_error(exc) from None


def _flush_or_conflict() -> None:
    try:
        db.session.flush()
    except IntegrityError as exc:
        db.session.rollback()
        raise _integrity_error(exc) from None


def create(spec: CrudSpec, payload: dict[str, Any], *, commit: bool = True):
    """Validate and insert. With commit=False the caller owns the transaction (used by config import)."""
    data = validate(payload, spec.schema)
    obj = spec.model()
    _apply(spec, obj, data, True)
    db.session.add(obj)
    _flush_or_conflict()
    if spec.after_save:
        spec.after_save(obj, data, True)
    audit.record(f"{spec.audit_type}.created", spec.audit_type, obj.id, {"fields": sorted(k for k in data if not k.startswith("_"))})
    if commit:
        _commit_or_conflict()
    return obj


def update(spec: CrudSpec, obj: Any, payload: dict[str, Any], partial: bool = False):
    data = validate(payload, spec.schema, partial=partial)
    before: dict[str, Any] = {}
    _apply(spec, obj, data, False, before)
    if spec.after_save:
        spec.after_save(obj, data, False)
    changed = audit.changed_fields(before, {k: getattr(obj, k, None) for k in before})
    if getattr(obj, "_pending_secret", None):
        changed = sorted({*changed, "secret"})
    audit.record(f"{spec.audit_type}.updated", spec.audit_type, obj.id, {"fields": changed})
    _commit_or_conflict()
    return obj


def delete(spec: CrudSpec, obj: Any) -> None:
    if spec.delete_fn:
        spec.delete_fn(obj)
        _commit_or_conflict()
        return
    if spec.before_delete:
        spec.before_delete(obj)
    audit.record(f"{spec.audit_type}.deleted", spec.audit_type, obj.id, {"name": getattr(obj, "name", getattr(obj, "title", ""))})
    db.session.delete(obj)
    _commit_or_conflict()


def ensure_exists(model: Any, obj_id: int | None, field_name: str) -> None:
    if obj_id is not None and db.session.get(model, obj_id) is None:
        raise ApiError("validation_error", "Validation failed", 422, fields={field_name: "not_found"})


# ── routes ───────────────────────────────────────────────────────────────────
def _page_number() -> int:
    try:
        return max(1, int(request.args.get("page", "1")))
    except ValueError:
        return 1


def _form_payload(spec: CrudSpec) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    for f in spec.form:
        if f.widget == "checkbox":
            payload[f.name] = f.name in request.form
        elif f.name in request.form:
            payload[f.name] = request.form.get(f.name, "")
    return payload


def register(page_bp: Blueprint, api_bp: Blueprint, spec: CrudSpec) -> None:
    n = spec.name

    @require(spec.read_perm)
    def list_page():
        args = {k: v for k, v in request.args.items() if v}
        items, total = paginate(list_query(spec, args), _page_number())
        return render_template("crud/list.html", spec=spec, items=items, total=total,
                               page=_page_number(), page_size=PAGE_SIZE, args=args)

    @require(spec.write_perm)
    def new_page():
        values: dict[str, Any] = {k: request.args.get(k) for k in spec.schema if request.args.get(k)}
        errors: dict[str, str] = {}
        if request.method == "POST":
            values = _form_payload(spec)
            try:
                obj = create(spec, values)
                flash("flash.created", "success")
                return redirect(url_for(f"{page_bp.name}.{n}_detail", obj_id=obj.id))
            except ApiError as exc:
                if exc.status not in (409, 422):
                    raise
                errors = exc.fields or {"_form": exc.code}
        return render_template("crud/form.html", spec=spec, obj=None, values=values, errors=errors), (422 if errors else 200)

    @require(spec.read_perm)
    def detail_page(obj_id: int):
        obj = get_or_404(spec, obj_id)
        ctx = spec.detail_context(obj) if spec.detail_context else {}
        return render_template(spec.detail_template or "crud/detail.html", spec=spec, obj=obj, **ctx)

    @require(spec.write_perm)
    def edit_page(obj_id: int):
        obj = get_or_404(spec, obj_id)
        values = {k: getattr(obj, k, None) for k in spec.schema}
        errors: dict[str, str] = {}
        if request.method == "POST":
            values = _form_payload(spec)
            try:
                update(spec, obj, values)
                flash("flash.saved", "success")
                return redirect(url_for(f"{page_bp.name}.{n}_detail", obj_id=obj.id))
            except ApiError as exc:
                if exc.status not in (409, 422):
                    raise
                db.session.rollback()
                errors = exc.fields or {"_form": exc.code}
        return render_template("crud/form.html", spec=spec, obj=obj, values=values, errors=errors), (422 if errors else 200)

    @require(spec.write_perm)
    def delete_page(obj_id: int):
        if not spec.allow_delete:
            raise ApiError("not_allowed", "Delete is not allowed", 405)
        obj = get_or_404(spec, obj_id)
        try:
            delete(spec, obj)
        except ApiError as exc:
            # A refused delete (in use, needs confirmation, not allowed for this role) goes back
            # to the record with a message instead of a bare error page.
            if exc.status not in (403, 409):
                raise
            db.session.rollback()
            flash(f"flash.{exc.code}", "error")
            return redirect(url_for(f"{page_bp.name}.{n}_detail", obj_id=obj_id))
        flash("flash.deleted", "success")
        return redirect(url_for(f"{page_bp.name}.{n}_list"))

    page_bp.add_url_rule(f"/{n}/", f"{n}_list", list_page)
    page_bp.add_url_rule(f"/{n}/new", f"{n}_new", new_page, methods=["GET", "POST"])
    page_bp.add_url_rule(f"/{n}/<int:obj_id>", f"{n}_detail", detail_page)
    page_bp.add_url_rule(f"/{n}/<int:obj_id>/edit", f"{n}_edit", edit_page, methods=["GET", "POST"])
    page_bp.add_url_rule(f"/{n}/<int:obj_id>/delete", f"{n}_delete", delete_page, methods=["POST"])

    @require(spec.read_perm)
    def api_list():
        args = {k: v for k, v in request.args.items() if v}
        try:
            limit = min(200, max(1, int(request.args.get("limit", PAGE_SIZE))))
            offset = max(0, int(request.args.get("offset", 0)))
        except ValueError:
            raise ApiError("validation_error", "limit/offset must be integers", 422) from None
        query = list_query(spec, args)
        total = db.session.scalar(db.select(db.func.count()).select_from(query.order_by(None).subquery()))
        items = db.session.scalars(query.limit(limit).offset(offset))
        return jsonify({"items": [spec.serialize(o) for o in items], "total": int(total or 0),
                        "limit": limit, "offset": offset})

    @require(spec.write_perm)
    def api_create():
        obj = create(spec, request.get_json(silent=True) or {})
        return jsonify(spec.serialize(obj)), 201

    @require(spec.read_perm)
    def api_get(obj_id: int):
        return jsonify(spec.serialize(get_or_404(spec, obj_id)))

    @require(spec.write_perm)
    def api_update(obj_id: int):
        obj = update(spec, get_or_404(spec, obj_id), request.get_json(silent=True) or {}, partial=True)
        return jsonify(spec.serialize(obj))

    @require(spec.write_perm)
    def api_delete(obj_id: int):
        if not spec.allow_delete:
            raise ApiError("not_allowed", "Delete is not allowed", 405)
        delete(spec, get_or_404(spec, obj_id))
        return "", 204

    api_bp.add_url_rule(f"/{n}", f"{n}_api_list", api_list)
    api_bp.add_url_rule(f"/{n}", f"{n}_api_create", api_create, methods=["POST"])
    api_bp.add_url_rule(f"/{n}/<int:obj_id>", f"{n}_api_get", api_get)
    api_bp.add_url_rule(f"/{n}/<int:obj_id>", f"{n}_api_update", api_update, methods=["PATCH"])
    api_bp.add_url_rule(f"/{n}/<int:obj_id>", f"{n}_api_delete", api_delete, methods=["DELETE"])


def iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def money(value) -> str | None:
    return str(value) if value is not None else None


__all__ = ["Column", "CrudSpec", "Filter", "FormField", "can", "create", "delete", "ensure_exists",
           "get_or_404", "iso", "list_query", "money", "paginate", "register", "update"]
