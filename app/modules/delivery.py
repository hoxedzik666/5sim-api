"""Delivery Hub panel (ADR-009): products, product actions, stock and delivery links.

Stock payloads never appear in lists, API responses, exports or audit details; an admin can reveal
one item at a time (`stock.reveal`, audited). A link URL is shown right after the link is created and
can be re-displayed later by an admin without rotating the token (`links.reveal`, also audited).
"""
from __future__ import annotations

import contextlib
import json
from typing import Any

from flask import Response, current_app, flash, jsonify, redirect, render_template, request, url_for

from app.common import audit
from app.common.auth import can, require
from app.common.crud import Column, CrudSpec, Filter, FormField, ensure_exists, iso, money, register
from app.common.errors import ApiError, not_found
from app.common.i18n import t
from app.common.validation import F, validate
from app.extensions import db
from app.models import DeliveryLink, Integration, Job, Product, ProductAction, StockItem
from app.modules import api, options, ui
from app.services import delivery, file_delivery, tg_sessions
from app.services import tg_login_state as tg_state

PAGE_SIZE = 50


# ── Products ─────────────────────────────────────────────────────────────────
def product_json(p: Product) -> dict:
    return {"id": p.id, "name": p.name, "kind": p.kind, "bundle_mode": p.bundle_mode, "buyer_title": p.buyer_title,
            "buyer_instructions": p.buyer_instructions, "default_ttl_h": p.default_ttl_h,
            "default_max_views": p.default_max_views, "is_active": p.is_active,
            "price_usd": money(p.price_usd), "shop_visible": p.shop_visible, "offer_url": p.offer_url,
            "shop_description": p.shop_description,
            "stock": delivery.stock_counts(p.id) if p.kind in ("secret_bundle", "file") else None,
            "created_at": iso(p.created_at), "updated_at": iso(p.updated_at)}


def _product_save(obj: Product, data: dict, is_new: bool) -> None:
    if not is_new and "kind" in data and data["kind"] != obj.kind:
        raise ApiError("validation_error", "Validation failed", 422, fields={"kind": "immutable"})
    if data.get("offer_url") and not data["offer_url"].startswith("https://"):
        # The shop links buyers to this address: plain http would let anyone on the path swap the offer.
        raise ApiError("validation_error", "Validation failed", 422, fields={"offer_url": "https_required"})


#: Deleting a product that still has links or stock destroys stock secrets and buyer links:
#: admin only (the narrowest existing admin-level permission), on top of `products.write`.
PRODUCT_FORCE_DELETE_PERM = "settings.manage"


def _delete_confirmation() -> str:
    """The `confirm` field of the delete request (form field, JSON body or query string)."""
    value = None
    if request.is_json:
        body = request.get_json(silent=True)
        value = body.get("confirm") if isinstance(body, dict) else None
    else:
        value = request.form.get("confirm")
    if value is None:
        value = request.args.get("confirm")
    return str(value or "").strip()


def _product_delete(obj: Product) -> None:
    """Delete path of both /products/<id>/delete and DELETE /api/v1/products/<id>.

    No links and no stock: a plain delete (`products.write`). Otherwise the user also needs
    PRODUCT_FORCE_DELETE_PERM and must type the product name into `confirm`. A claimed link (a
    buyer still receiving the item) always blocks the delete.
    """
    impact = delivery.product_delete_impact(obj)
    if impact["orders"]:
        raise ApiError("product_has_orders", "A product with orders cannot be deleted", 409)
    if impact["claimed_links"]:
        raise ApiError("product_handoff_in_progress", "A buyer is still receiving an item of this product", 409)
    if impact["links"] or impact["stock"]:
        if not can(PRODUCT_FORCE_DELETE_PERM):
            raise ApiError("delete_requires_admin", "Only an admin can delete a product with links or stock", 403)
        if _delete_confirmation() != obj.name:
            raise ApiError("delete_confirmation_required", "Type the product name to confirm", 409,
                           fields={"confirm": "mismatch"})
    delivery.delete_product(obj)


def _product_detail(p: Product) -> dict:
    impact = delivery.product_delete_impact(p)
    return {
        "delete_impact": {**impact, "requires_confirm": bool(impact["links"] or impact["stock"]),
                          "can_force": can(PRODUCT_FORCE_DELETE_PERM)},
        "stock": delivery.stock_counts(p.id),
        "actions": db.session.scalars(db.select(ProductAction).where(ProductAction.product_id == p.id)
                                      .order_by(ProductAction.position, ProductAction.id)).all(),
        "links": db.session.scalars(db.select(DeliveryLink).where(DeliveryLink.product_id == p.id)
                                    .order_by(DeliveryLink.id.desc()).limit(10)).all(),
    }


products_spec = CrudSpec(
    name="products", model=Product, write_perm="products.write",
    schema={
        "name": F("str", required=True, max_len=120),
        "kind": F("str", required=True, choices=options.PRODUCT_KINDS),
        "price_usd": F("decimal", min_value=0, max_value=1000000),
        "bundle_mode": F("str", choices=options.BUNDLE_MODES, default="pool"),
        "buyer_title": F("str", max_len=200, default=""),
        "buyer_instructions": F("text", max_len=8000, default=""),
        "default_ttl_h": F("int", min_value=1, max_value=24 * 90, default=72),
        "default_max_views": F("int", min_value=1, max_value=100, default=3),
        "is_active": F("bool", default=True),
        "shop_visible": F("bool", default=False),
        "offer_url": F("url", max_len=500, default=""),
        "shop_description": F("text", max_len=2000, default=""),
    },
    form=[FormField("name"), FormField("kind", "select", options.enum(options.PRODUCT_KINDS, "productkind"), help=True,
                                       translate_options=True),
          FormField("price_usd", "number", help=True),
          FormField("bundle_mode", "select", options.enum(options.BUNDLE_MODES, "bundlemode"), help=True,
                    translate_options=True),
          FormField("buyer_title", help=True), FormField("buyer_instructions", "textarea", help=True),
          FormField("default_ttl_h", "number", help=True), FormField("default_max_views", "number", help=True),
          FormField("is_active", "checkbox"), FormField("shop_visible", "checkbox", help=True),
          FormField("offer_url", help=True), FormField("shop_description", "textarea", help=True)],
    columns=[Column("name", "link"), Column("kind", "enum:productkind"), Column("price_usd", "price"),
             Column("bundle_mode", "enum:bundlemode"), Column("is_active", "bool"), Column("updated_at", "datetime")],
    filters=[Filter("kind", options.enum(options.PRODUCT_KINDS, "productkind"), True)],
    apply_filters=lambda q, a: q.where(Product.kind == a["kind"]) if a.get("kind") else q,
    order_by=Product.name, serialize=product_json, before_save=_product_save, delete_fn=_product_delete,
    detail_template="delivery/product_detail.html", detail_context=_product_detail,
)
register(ui, api, products_spec)


# ── Product actions ──────────────────────────────────────────────────────────
def action_json(a: ProductAction) -> dict:
    return {"id": a.id, "product_id": a.product_id, "kind": a.kind, "integration_id": a.integration_id,
            "config": a.config or {}, "position": a.position, "enabled": a.enabled, "show_result": a.show_result,
            "created_at": iso(a.created_at)}


def _action_save(obj: ProductAction, data: dict, is_new: bool) -> None:
    ensure_exists(Product, data.get("product_id"), "product_id")
    kind = data.get("kind", obj.kind)
    integration = db.session.get(Integration, data.get("integration_id", obj.integration_id))
    errors: dict[str, str] = {}
    if integration is None:
        errors["integration_id"] = "not_found"
    elif kind == "webhook" and integration.provider != "generic_rest":
        errors["integration_id"] = "webhook_integration_required"
    elif kind == "telegram_message" and integration.provider != "telegram_bot":
        errors["integration_id"] = "bot_required"
    config = dict(obj.config or {}) if not is_new else {}
    for key in ("path", "chat_id", "text"):
        if key in data:
            config[key] = data.pop(key) or ""
    if kind == "webhook":
        config = {"path": config.get("path", "")}
        if config["path"] and not config["path"].startswith("/"):
            errors["path"] = "invalid_path"
    else:
        config = {"chat_id": config.get("chat_id", ""), "text": config.get("text", "")}
        if not config["chat_id"]:
            errors["chat_id"] = "required"
        if not config["text"]:
            errors["text"] = "required"
    if errors:
        raise ApiError("validation_error", "Validation failed", 422, fields=errors)
    data["config"] = config


actions_spec = CrudSpec(
    name="actions", model=ProductAction, write_perm="products.write",
    schema={
        "product_id": F("id", required=True),
        "kind": F("str", required=True, choices=options.ACTION_KINDS),
        "integration_id": F("id", required=True),
        "path": F("str", max_len=300, default=""),
        "chat_id": F("str", max_len=64, default=""),
        "text": F("text", max_len=4000, default=""),
        "position": F("int", min_value=0, max_value=1000, default=0),
        "enabled": F("bool", default=True),
        "show_result": F("bool", default=False),
    },
    form=[FormField("product_id", "select", options.products()),
          FormField("kind", "select", options.enum(options.ACTION_KINDS, "actionkind"), help=True, translate_options=True),
          FormField("integration_id", "select", options.integrations(), help=True),
          FormField("path", help=True), FormField("chat_id", help=True), FormField("text", "textarea", help=True),
          FormField("position", "number"), FormField("enabled", "checkbox"), FormField("show_result", "checkbox", help=True)],
    columns=[Column("kind", "link", getter=lambda a: t(f"actionkind.{a.kind}")), Column("product", "ref"), Column("integration", "ref"),
             Column("enabled", "bool"), Column("show_result", "bool")],
    filters=[Filter("product_id", options.products())],
    apply_filters=lambda q, a: q.where(ProductAction.product_id == int(a["product_id"]))
    if str(a.get("product_id", "")).isdigit() else q,
    order_by=(ProductAction.product_id, ProductAction.position), serialize=action_json, before_save=_action_save,
    sets_created_by=False,
)
register(ui, api, actions_spec)


# ── Stock ────────────────────────────────────────────────────────────────────
def stock_json(s: StockItem) -> dict:
    """Metadata only: the payload is never serialised."""
    return {"id": s.id, "product_id": s.product_id, "label": s.label, "status": s.status, "meta": s.meta or {},
            "reserved_link_id": s.reserved_link_id, "delivered_at": iso(s.delivered_at),
            "purged": s.status == "delivered" and not s.payload_enc, "created_at": iso(s.created_at)}


def stock_detail_json(s: StockItem) -> dict:
    """One item for the warehouse detail view.

    Metadata only: no session string, no 2FA password, no PGP material and never more than the
    last 4 digits of a phone number.
    """
    return {**stock_json(s),
            "phone_masked": delivery.masked_phone(s),
            "source": str((s.meta or {}).get("source") or ""),
            "secret_present": bool(s.payload_enc),
            "session_file": delivery.session_backup_name(s),
            "has_session_file": bool(delivery.session_backup_name(s)),
            "available_for_link": s.status == "available" and bool(s.payload_enc),
            "history": [{"id": e.id, "created_at": iso(e.created_at), "actor": e.actor_label,
                         "action": e.action, "details": e.details or {}}
                        for e in delivery.stock_history(s.id)]}


def _stock_status(args: dict[str, str]) -> str:
    """The requested status filter: one of STOCK_STATUSES, or "all" (also the default)."""
    value = args.get("status", "") or "all"
    return value if value in options.STOCK_STATUSES else "all"


def _stock_query(args: dict[str, str]):
    q = db.select(StockItem).order_by(StockItem.id.desc())
    if args.get("product_id", "").isdigit():
        q = q.where(StockItem.product_id == int(args["product_id"]))
    status = _stock_status(args)
    if status != "all":
        q = q.where(StockItem.status == status)
    return q


def _page(query) -> tuple[list[Any], int, int]:
    page = max(int(request.args.get("page", "1")) if request.args.get("page", "1").isdigit() else 1, 1)
    total = int(db.session.scalar(db.select(db.func.count()).select_from(query.order_by(None).subquery())) or 0)
    items = list(db.session.scalars(query.limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)))
    return items, total, page


def _bundle_product(product_id: Any) -> Product:
    product = db.session.get(Product, product_id) if str(product_id or "").isdigit() else None
    if product is None or product.kind != "secret_bundle":
        raise ApiError("validation_error", "Validation failed", 422, fields={"product_id": "bundle_product_required"})
    return product


def _stock_product(product_id: Any) -> Product:
    product = db.session.get(Product, product_id) if str(product_id or "").isdigit() else None
    if product is None or product.kind not in ("secret_bundle", "file"):
        raise ApiError("validation_error", "Validation failed", 422, fields={"product_id": "stock_product_required"})
    return product


def _stock_or_404(item_id: int) -> StockItem:
    item = db.session.get(StockItem, item_id)
    if item is None:
        raise not_found("stock_item")
    return item


@ui.route("/stock/")
@require("view")
def stock_list():
    args = {k: v for k, v in request.args.items() if v}
    items, total, page = _page(_stock_query(args))
    product_id = int(args["product_id"]) if args.get("product_id", "").isdigit() else None
    return render_template("delivery/stock_list.html", items=items, total=total, page=page, page_size=PAGE_SIZE,
                           args=args, products=options.stock_products(),
                           status=_stock_status(args), statuses=("all", *options.STOCK_STATUSES),
                           counts=delivery.stock_status_counts(product_id))


@ui.route("/stock/new", methods=["GET", "POST"])
@require("stock.write")
def stock_new():
    values: dict[str, Any] = {"product_id": request.args.get("product_id", "")}
    errors: dict[str, str] = {}
    if request.method == "POST":
        # Set the cap before request.form or request.files triggers multipart parsing.
        request.max_content_length = file_delivery.MAX_FILE_BYTES + 128 * 1024
        values = {k: request.form.get(k, "") for k in ("product_id", "label", "files_url")}
        try:
            product = _stock_product(values["product_id"])
            if product.kind == "file":
                upload = request.files.get("file")
                raw = upload.read(file_delivery.MAX_FILE_BYTES + 1) if upload is not None else b""
                item = delivery.add_file_stock(product, values["label"],
                                               file_delivery.stock_payload(raw, upload.filename if upload else ""))
            else:
                upload = request.files.get("file")
                if upload is not None and upload.filename:
                    raise ApiError("validation_error", "Validation failed", 422,
                                   fields={"file": "file_product_required"})
                key = request.form.get("key_asc", "")
                key_upload = request.files.get("key_file")
                if key_upload is not None and key_upload.filename:
                    key = key_upload.read(delivery.MAX_KEY_BYTES + 1).decode("utf-8", "replace")
                item = delivery.add_stock(product, values["label"],
                                          delivery.bundle_payload(key, request.form.get("password", ""), values["files_url"]))
            db.session.commit()
            flash("flash.created", "success")
            return redirect(url_for("ui.stock_detail", item_id=item.id))
        except ApiError as exc:
            if exc.status != 422:
                raise
            db.session.rollback()
            errors = exc.fields or {"_form": exc.code}
    products = options.stock_products()
    product_kinds = dict(db.session.execute(
        db.select(Product.id, Product.kind).where(Product.id.in_([product_id for product_id, _ in products]))
    ).all()) if products else {}
    return render_template("delivery/stock_form.html", values=values, errors=errors, products=products,
                           product_kinds=product_kinds,
                           file_product_ids="|".join(str(product_id) for product_id, _ in products
                                                     if product_kinds.get(product_id) == "file"),
                           bundle_product_ids="|".join(str(product_id) for product_id, _ in products
                                                       if product_kinds.get(product_id) == "secret_bundle")), (422 if errors else 200)


@ui.route("/stock/import", methods=["POST"])
@require("stock.write")
def stock_import():
    product = _bundle_product(request.form.get("product_id"))
    upload = request.files.get("file")
    raw = upload.read(5 * 1024 * 1024 + 1) if upload is not None else b""
    if not raw or len(raw) > 5 * 1024 * 1024:
        raise ApiError("validation_error", "Validation failed", 422, fields={"file": "required" if not raw else "too_large"})
    try:
        rows = json.loads(raw)
    except ValueError:
        raise ApiError("validation_error", "Validation failed", 422, fields={"file": "invalid_json"}) from None
    count = delivery.import_bundles(product, rows)
    audit.record("stock.imported", "product", product.id, {"count": count})
    db.session.commit()
    flash("flash.stock_imported", "success")
    return redirect(url_for("ui.stock_list", product_id=product.id))


def _stock_detail_page(item: StockItem, revealed: dict[str, str] | None = None):
    link = db.session.get(DeliveryLink, item.reserved_link_id) if item.reserved_link_id else None
    return render_template("delivery/stock_detail.html", item=item, link=link, revealed=revealed,
                           info=stock_detail_json(item), history=delivery.stock_history(item.id))


@ui.route("/stock/<int:item_id>")
@require("view")
def stock_detail(item_id: int):
    return _stock_detail_page(_stock_or_404(item_id))


@ui.route("/stock/<int:item_id>/reveal", methods=["POST"])
@require("stock.reveal")
def stock_reveal(item_id: int):
    item = _stock_or_404(item_id)
    return _stock_detail_page(item, delivery.reveal_stock(item))


@ui.route("/stock/<int:item_id>/status", methods=["POST"])
@require("stock.write")
def stock_status(item_id: int):
    delivery.set_stock_status(_stock_or_404(item_id), request.form.get("status", ""))
    db.session.commit()
    flash("flash.saved", "success")
    return redirect(url_for("ui.stock_detail", item_id=item_id))


@ui.route("/stock/<int:item_id>/session-backup", methods=["POST"])
@require("stock.write")
def stock_session_backup(item_id: int):
    """Write the encrypted backup session file for an existing Telegram item (explicit action)."""
    try:
        name = delivery.write_item_session_backup(_stock_or_404(item_id))
    except ApiError as exc:
        if exc.status != 409:
            raise
        db.session.rollback()
        flash(f"flash.{exc.code}", "error")
        return redirect(url_for("ui.stock_detail", item_id=item_id))
    if name:
        flash("flash.session_backup_written", "success")
    else:
        flash("flash.session_backup_failed", "error")
    return redirect(url_for("ui.stock_detail", item_id=item_id))


@api.route("/stock/<int:item_id>/session-backup", methods=["POST"])
@require("stock.write")
def stock_session_backup_api(item_id: int):
    item = _stock_or_404(item_id)
    name = delivery.write_item_session_backup(item)
    if not name:
        raise ApiError("backup_failed", "The backup file could not be written (check SESSIONS_DIR)", 503)
    return jsonify(stock_json(item))


@api.route("/stock")
@require("view")
def stock_list_api():
    items, total, page = _page(_stock_query({k: v for k, v in request.args.items() if v}))
    return jsonify({"items": [stock_json(i) for i in items], "total": total, "page": page, "page_size": PAGE_SIZE})


@api.route("/stock", methods=["POST"])
@require("stock.write")
def stock_create_api():
    if request.mimetype == "multipart/form-data":
        request.max_content_length = file_delivery.MAX_FILE_BYTES + 128 * 1024
        product = _stock_product(request.form.get("product_id"))
        if product.kind != "file":
            raise ApiError("validation_error", "Validation failed", 422, fields={"file": "file_product_required"})
        upload = request.files.get("file")
        raw = upload.read(file_delivery.MAX_FILE_BYTES + 1) if upload is not None else b""
        item = delivery.add_file_stock(product, request.form.get("label", ""),
                                       file_delivery.stock_payload(raw, upload.filename if upload else ""))
        db.session.commit()
        return jsonify(stock_json(item)), 201
    body = request.get_json(silent=True) or {}
    product = _bundle_product(body.get("product_id"))
    item = delivery.add_stock(product, str(body.get("label", "")),
                              delivery.bundle_payload(str(body.get("key_asc", "")), str(body.get("password", "")),
                                                      str(body.get("files_url", ""))))
    db.session.commit()
    return jsonify(stock_json(item)), 201


@api.route("/stock/<int:item_id>")
@require("view")
def stock_get_api(item_id: int):
    return jsonify(stock_detail_json(_stock_or_404(item_id)))


@api.route("/stock/<int:item_id>/status", methods=["POST"])
@require("stock.write")
def stock_status_api(item_id: int):
    item = _stock_or_404(item_id)
    delivery.set_stock_status(item, str((request.get_json(silent=True) or {}).get("status", "")))
    db.session.commit()
    return jsonify(stock_json(item))


# ── Links ────────────────────────────────────────────────────────────────────
LINK_SCHEMA = {
    "product_id": F("id", required=True),
    "ttl_h": F("int", min_value=1, max_value=24 * 90),
    "max_views": F("int", min_value=1, max_value=100),
    "note": F("str", max_len=300, default=""),
    "recipient_public_key": F("text", max_len=file_delivery.MAX_RECIPIENT_KEY_BYTES, default=""),
}


def link_json(link: DeliveryLink) -> dict:
    """Never includes the token or delivered content.

    `token_recoverable` only says whether the audited reveal endpoint can still show the URL.
    """
    return {"id": link.id, "product_id": link.product_id, "stock_item_id": link.stock_item_id, "note": link.note,
            "status": link.status, "token_recoverable": bool(link.token_enc),
            "expires_at": iso(link.expires_at), "max_views": link.max_views,
            "views": link.views, "claimed_at": iso(link.claimed_at), "delivered_at": iso(link.delivered_at),
            "actions": delivery.action_progress(link), "created_at": iso(link.created_at)}


def _links_query(args: dict[str, str]):
    q = db.select(DeliveryLink).order_by(DeliveryLink.id.desc())
    if args.get("product_id", "").isdigit():
        q = q.where(DeliveryLink.product_id == int(args["product_id"]))
    if args.get("status") in options.LINK_STATUSES:
        q = q.where(DeliveryLink.status == args["status"])
    if args.get("q"):
        q = q.where(DeliveryLink.note.ilike(f"%{args['q'][:80]}%"))
    return q


def _new_link(payload: dict) -> tuple[DeliveryLink, str]:
    data = validate(payload, LINK_SCHEMA)
    product = db.session.get(Product, data["product_id"])
    if product is None:
        raise ApiError("validation_error", "Validation failed", 422, fields={"product_id": "not_found"})
    return delivery.create_link(product, ttl_h=data.get("ttl_h"), max_views=data.get("max_views"),
                                note=data.get("note", ""),
                                recipient_public_key=data.get("recipient_public_key", ""))


def _link_or_404(link_id: int) -> DeliveryLink:
    link = db.session.get(DeliveryLink, link_id)
    if link is None:
        raise not_found("delivery_link")
    return link


@ui.route("/links/")
@require("view")
def links_list():
    args = {k: v for k, v in request.args.items() if v}
    items, total, page = _page(_links_query(args))
    return render_template("delivery/links_list.html", items=items, total=total, page=page, page_size=PAGE_SIZE,
                           args=args, products=options.products()())


@ui.route("/links/new", methods=["GET", "POST"])
@require("links.write")
def links_new():
    values: dict[str, Any] = {"product_id": request.args.get("product_id", "")}
    errors: dict[str, str] = {}
    if request.method == "POST":
        values = {k: request.form.get(k, "") for k in LINK_SCHEMA}
        try:
            link, token = _new_link({k: v for k, v in values.items() if v != ""})
            # The raw token is only in this response; an admin can re-display the URL later
            # from the link page (`links.reveal`, audited).
            resp = Response(render_template("delivery/link_created.html", link=link, url=delivery.public_url(token)))
            return resp
        except ApiError as exc:
            if exc.status not in (409, 422):
                raise
            db.session.rollback()
            errors = exc.fields or {"_form": exc.code}
    products = options.products()()
    product_kinds = dict(db.session.execute(
        db.select(Product.id, Product.kind).where(Product.id.in_([product_id for product_id, _ in products]))
    ).all()) if products else {}
    return render_template("delivery/link_form.html", values=values, errors=errors, products=products,
                           file_product_ids="|".join(str(product_id) for product_id, _ in products
                                                     if product_kinds.get(product_id) == "file")), (422 if errors else 200)


def _link_detail_page(link: DeliveryLink, revealed_url: str | None = None):
    jobs = db.session.scalars(db.select(Job).where(Job.idempotency_key.like(f"delivery:{link.id}:action:%"))
                              .order_by(Job.id)).all()
    return render_template("delivery/link_detail.html", link=link, jobs=jobs,
                           progress=delivery.action_progress(link), revealed_url=revealed_url)


@ui.route("/links/<int:link_id>")
@require("view")
def link_detail(link_id: int):
    return _link_detail_page(_link_or_404(link_id))


@ui.route("/links/<int:link_id>/reveal", methods=["POST"])
@require("links.reveal")
def link_reveal(link_id: int):
    """Show the buyer URL of an existing link again (audited). The token is not rotated."""
    link = _link_or_404(link_id)
    return _link_detail_page(link, delivery.reveal_link_token(link))


@ui.route("/links/<int:link_id>/revoke", methods=["POST"])
@require("links.write")
def link_revoke(link_id: int):
    delivery.revoke(_link_or_404(link_id))
    flash("flash.link_revoked", "success")
    return redirect(url_for("ui.link_detail", link_id=link_id))


@ui.route("/links/<int:link_id>/extend", methods=["POST"])
@require("links.write")
def link_extend(link_id: int):
    hours = validate({"hours": request.form.get("hours", "")}, {"hours": F("int", required=True, min_value=1,
                                                                            max_value=24 * 90)})["hours"]
    delivery.extend(_link_or_404(link_id), hours)
    flash("flash.saved", "success")
    return redirect(url_for("ui.link_detail", link_id=link_id))


@api.route("/links")
@require("view")
def links_list_api():
    items, total, page = _page(_links_query({k: v for k, v in request.args.items() if v}))
    return jsonify({"items": [link_json(i) for i in items], "total": total, "page": page, "page_size": PAGE_SIZE})


@api.route("/links", methods=["POST"])
@require("links.write")
def links_create_api():
    link, token = _new_link(request.get_json(silent=True) or {})
    return jsonify({**link_json(link), "url": delivery.public_url(token)}), 201


@api.route("/links/<int:link_id>")
@require("view")
def link_get_api(link_id: int):
    return jsonify(link_json(_link_or_404(link_id)))


@api.route("/links/<int:link_id>/reveal", methods=["POST"])
@require("links.reveal")
def link_reveal_api(link_id: int):
    link = _link_or_404(link_id)
    url = delivery.reveal_link_token(link)
    response = jsonify({**link_json(link), "url": url})
    response.headers["Cache-Control"] = "no-store"
    return response


@api.route("/links/<int:link_id>/revoke", methods=["POST"])
@require("links.write")
def link_revoke_api(link_id: int):
    link = _link_or_404(link_id)
    delivery.revoke(link)
    return jsonify(link_json(link))


@api.route("/links/<int:link_id>/extend", methods=["POST"])
@require("links.write")
def link_extend_api(link_id: int):
    data = validate(request.get_json(silent=True) or {}, {"hours": F("int", required=True, min_value=1, max_value=24 * 90)})
    link = _link_or_404(link_id)
    delivery.extend(link, data["hours"])
    return jsonify(link_json(link))


# ── Telegram account stock (ADR-011) ─────────────────────────────────────────

def _tg_products():
    return options.products(kind="telegram_account")()


def _current_user_id() -> int | None:
    with contextlib.suppress(Exception):
        from flask_login import current_user
        return current_user.id if current_user.is_authenticated else None
    return None


@ui.route("/telegram/")
@require("stock.write")
def telegram_hub():
    return render_template("delivery/telegram_hub.html", products=_tg_products())


@ui.route("/telegram/generator", methods=["GET", "POST"])
@require("stock.write")
def telegram_generator():
    # Owner defaults from Settings (fivesim.default_country / fivesim.default_operator).
    defaults = {"country": str(delivery.setting("fivesim.default_country", "") or ""),
                "operator": str(delivery.setting("fivesim.default_operator", "any") or "any")}
    values: dict[str, Any] = {k: v for k, v in defaults.items() if v}
    errors: dict[str, str] = {}
    if request.method == "POST":
        values = {k: request.form.get(k, "") for k in ("product_id", "country", "operator")}
        try:
            product_id = int(values["product_id"]) if str(values.get("product_id", "")).isdigit() else None
            if product_id is None:
                raise ApiError("validation_error", "Validation failed", 422, fields={"product_id": "required"})
            from app.services.fivesim import FiveSimClient, resolve_api_key
            client = FiveSimClient(resolve_api_key())
            order = client.buy_number(values["country"], values["operator"])
            phone = order.get("phone", "")
            order_id = order.get("id")
            from app.jobs import core as jobs_core
            created_by = None
            with contextlib.suppress(Exception):
                from flask_login import current_user
                created_by = current_user.id if current_user.is_authenticated else None
            jobs_core.enqueue("tg_generator", {
                "product_id": product_id,
                "phone": phone,
                "order_id": order_id,
                "country": values["country"],
                "operator": values["operator"],
                "created_by": created_by,
            })
            flash("flash.created", "success")
            return redirect(url_for("ui.jobs_list"))
        except ApiError as exc:
            if exc.status != 422:
                raise
            db.session.rollback()
            errors = exc.fields or {"_form": exc.code}
        except Exception as exc:
            errors = {"_form": str(exc)[:200]}
    return render_template("delivery/telegram_generator.html", values=values, errors=errors, defaults=defaults,
                           products=_tg_products()), (422 if errors else 200)


@ui.route("/telegram/login", methods=["GET", "POST"])
@require("stock.write")
def telegram_login():
    values: dict[str, Any] = {}
    errors: dict[str, str] = {}
    if request.method == "POST":
        values = {k: request.form.get(k, "") for k in ("product_id", "phone")}
        try:
            product_id = int(values["product_id"]) if str(values.get("product_id", "")).isdigit() else None
            if product_id is None:
                raise ApiError("validation_error", "Validation failed", 422, fields={"product_id": "required"})
            phone = values["phone"].strip()
            if not phone:
                raise ApiError("validation_error", "Validation failed", 422, fields={"phone": "required"})
            from app.jobs import core as jobs_core
            # The job requests the code itself: Telegram binds a code to the session that asked
            # for it, so the whole login must happen on one client inside the job.
            job, _ = jobs_core.enqueue("tg_manual_login", {
                "product_id": product_id,
                "phone": phone,
                "created_by": _current_user_id(),
            })
            return redirect(url_for("ui.telegram_login_progress", job_id=job.id))
        except ApiError as exc:
            if exc.status != 422:
                raise
            db.session.rollback()
            errors = exc.fields or {"_form": exc.code}
        except Exception as exc:
            errors = {"_form": str(exc)[:200]}
    return render_template("delivery/telegram_login.html", values=values, errors=errors,
                           products=_tg_products()), (422 if errors else 200)


@ui.route("/telegram/import", methods=["GET", "POST"])
@require("stock.write")
def telegram_import():
    values: dict[str, Any] = {}
    errors: dict[str, str] = {}
    if request.method == "POST":
        values = {k: request.form.get(k, "")
                  for k in ("product_id", "phone", "session_string", "session_path", "password_2fa", "label")}
        try:
            product_id = int(values["product_id"]) if str(values.get("product_id", "")).isdigit() else None
            if product_id is None:
                raise ApiError("validation_error", "Validation failed", 422, fields={"product_id": "required"})
            phone = values["phone"].strip()
            session_string = values["session_string"].strip()
            session_path = values["session_path"].strip()
            if not session_string and not session_path:
                raise ApiError("validation_error", "Validation failed", 422,
                               fields={"session_string": "required_or_path"})
            if session_path:
                # Validated here so the operator sees the error on the form, and again in the job.
                try:
                    data = tg_sessions.read_session_file(
                        tg_sessions.resolve(session_path, current_app.config))
                except ApiError as exc:
                    raise ApiError("validation_error", "Validation failed", 422,
                                   fields={"session_path": exc.code}) from exc
                phone = phone or data["phone"]
            if not phone:
                raise ApiError("validation_error", "Validation failed", 422, fields={"phone": "required"})
            from app.extensions import get_redis
            from app.jobs import core as jobs_core

            # The session string and the 2FA password stay out of jobs.params (rendered on the
            # job page to anyone with `view`); they go through Redis, read once by the job.
            job, created = jobs_core.create_job("tg_import_session", {
                "product_id": product_id,
                "phone": phone,
                "session_path": session_path,
                "has_secrets": bool(session_string or values["password_2fa"]),
                "label": values["label"] or f"import-{phone[-4:]}",
                "created_by": _current_user_id(),
            })
            db.session.commit()
            if created:
                tg_sessions.stash_import(get_redis(), job.id, {
                    "session_string": session_string,
                    "password_2fa": values["password_2fa"],
                })
                jobs_core.push(job)
            flash("flash.created", "success")
            return redirect(url_for("ui.jobs_list"))
        except ApiError as exc:
            if exc.status != 422:
                raise
            db.session.rollback()
            errors = exc.fields or {"_form": exc.code}
        except Exception as exc:
            errors = {"_form": str(exc)[:200]}
    return render_template("delivery/telegram_import.html", values=values, errors=errors,
                           products=_tg_products()), (422 if errors else 200)


def _login_job(job_id: int) -> tuple[Job, dict | None]:
    """The tg_manual_login job and its Redis progress document (404 for any other job)."""
    job = db.session.get(Job, job_id)
    if job is None or job.type != "tg_manual_login":
        raise not_found("job")
    doc = None
    with contextlib.suppress(Exception):   # Redis down: the page still renders from the job row
        from app.extensions import get_redis
        doc = tg_state.read(get_redis(), job_id)
    return job, doc


def login_state_json(job: Job, doc: dict | None) -> dict:
    """Progress as the panel sees it. Carries no phone number, code, password or session string."""
    stage = str((doc or {}).get("stage") or "queued")
    if job.status == "succeeded":
        stage = "done"
    elif job.status in ("failed", "cancelled"):
        stage = "failed"
    elif job.status == "running" and stage == "queued":
        stage = "sending_code"
    error = (doc or {}).get("error")
    if stage == "failed" and not error:
        error = "login_failed"
    log = [{"ts": str(e.get("ts", "")), "level": str(e.get("level", "info")), "msg": str(e.get("msg", ""))}
           for e in ((doc or {}).get("log") or []) if isinstance(e, dict)]
    return {
        "job_id": job.id,
        "status": job.status,
        "stage": stage,
        "delivery": (doc or {}).get("delivery"),
        "attempts": int((doc or {}).get("attempts") or 0),
        "max_attempts": tg_state.MAX_CODE_ATTEMPTS,
        "error": error,
        "phone_tail": str((doc or {}).get("phone_tail") or ""),
        "awaiting": tg_state.STAGE_INPUT.get(stage),
        "finished": stage in tg_state.FINAL_STAGES,
        "log": log,
    }


@ui.route("/telegram/login/<int:job_id>")
@require("stock.write")
def telegram_login_progress(job_id: int):
    """Live progress of one manual login: current stage, log and the prompt for the next answer."""
    job, doc = _login_job(job_id)
    return render_template("delivery/telegram_login_progress.html", job=job,
                           state=login_state_json(job, doc), stages=tg_state.STAGES,
                           events=tg_state.EVENT_CODES)


@api.route("/telegram/login/<int:job_id>")
@require("stock.write")
def telegram_login_state_api(job_id: int):
    job, doc = _login_job(job_id)
    response = jsonify(login_state_json(job, doc))
    response.headers["Cache-Control"] = "no-store"
    return response


@api.route("/telegram/sessions")
@require("stock.write")
def telegram_sessions_api():
    """List importable session files in SESSIONS_DIR. Filenames only — never server paths."""
    response = jsonify({"items": tg_sessions.list_files(current_app.config)})
    response.headers["Cache-Control"] = "no-store"
    return response


@api.route("/jobs/<int:job_id>/input", methods=["POST"])
@require("stock.write")
def job_input_api(job_id: int):
    """Hand one operator answer (login code / 2FA password) to a waiting tg_manual_login job.

    The value goes straight to Redis for the job to read once: never to the database, the audit
    log, the job result or the application log.
    """
    from app.extensions import get_redis

    job, doc = _login_job(job_id)
    if job.status != "running":
        raise ApiError("not_waiting", "The job is not running", 409)
    expected = tg_state.awaiting(doc)
    if not expected:
        raise ApiError("not_waiting", "The job is not waiting for input", 409)

    body = request.get_json(silent=True) or {}
    # The job page's fallback form posts {"input": ...} without a type: answer what is expected.
    kind = str(body.get("type") or expected)
    raw = body.get("value")
    value = str(raw if raw is not None else body.get("input", "")).strip()
    if kind not in tg_state.INPUT_KINDS:
        raise ApiError("validation_error", "Validation failed", 422, fields={"type": "unsupported"})
    if kind != expected:
        raise ApiError("not_waiting", "The job is waiting for another value", 409)
    if not value:
        raise ApiError("validation_error", "Validation failed", 422, fields={"value": "required"})
    if len(value) > tg_state.VALUE_MAX:
        raise ApiError("validation_error", "Validation failed", 422, fields={"value": "too_long"})

    tg_state.put_input(get_redis(), job_id, kind, value)
    return jsonify({"ok": True, "stage": str((doc or {}).get("stage") or "")})


def delivery_overview() -> dict:
    """Context for the overview page: stock per product, recent links, deliveries and failed actions."""
    products = db.session.scalars(db.select(Product).where(Product.is_active.is_(True)).order_by(Product.name)).all()
    return {
        "products": [{"product": p, "stock": delivery.stock_counts(p.id) if p.kind in ("secret_bundle", "file") else None}
                     for p in products],
        "recent_links": db.session.scalars(db.select(DeliveryLink).order_by(DeliveryLink.id.desc()).limit(8)).all(),
        "failed_actions": db.session.scalars(db.select(Job).where(Job.type == "delivery.action", Job.status == "failed")
                                             .order_by(Job.id.desc()).limit(8)).all(),
        "can_create_link": can("links.write"),
    }
