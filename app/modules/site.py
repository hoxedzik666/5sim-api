"""Site builder panel (ADR-019 §3.3): pages, block editor, preview, publishing, theme; JSON API.

Panel process only (HUB_ROLE=panel): the shop process never registers these routes, so /site/* answers
404 there. `site.manage` (operator, admin) edits pages and drafts; `site.publish` (admin) changes what
the public sees: publish/unpublish, the theme, and the public fields of a page that is already live.
"""
from __future__ import annotations

from typing import Any, cast

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user

from app.common.auth import can, require
from app.common.crud import Column, CrudSpec, FormField, iso, register
from app.common.errors import ApiError, not_found
from app.common.validation import F
from app.extensions import db
from app.models import SitePage
from app.modules import api, ui
from app.services import shop as shop_service
from app.services import site

#: Fields of a page that the public sees as soon as it is published.
PUBLIC_FIELDS = ("slug", "title", "kind", "is_home", "show_in_nav", "nav_order", "seo_title", "seo_description")
BUILDER_ACTIONS = ("add", "update", "move_up", "move_down", "delete")


# ── Serialisation (allow-list) ──────────────────────────────────────────────
def page_json(p: SitePage, *, blocks: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": p.id, "slug": p.slug, "title": p.title, "kind": p.kind, "is_home": p.is_home,
        "show_in_nav": p.show_in_nav, "nav_order": p.nav_order, "seo_title": p.seo_title,
        "seo_description": p.seo_description, "url": site.public_path(p), "published": p.is_published,
        "published_at": iso(p.published_at), "has_unpublished_changes": (p.draft_blocks or []) != (p.published_blocks or []),
        "block_count": len(p.draft_blocks or []), "created_at": iso(p.created_at), "updated_at": iso(p.updated_at),
    }
    if blocks:
        out["draft_blocks"] = p.draft_blocks or []
        out["published_blocks"] = p.published_blocks
    return out


# ── CRUD resource: /site/pages/ ─────────────────────────────────────────────
class _SitePagesSpec(CrudSpec):
    @property
    def audit_type(self) -> str:  # site_page.created / updated / deleted (contract §3.3)
        return "site_page"


class _Prefixed:
    """Registers the CRUD engine's `/site_pages/...` rules as `/site/pages/...` on the real blueprint.

    The crud templates build URLs as `ui.<spec.name>_<view>`, so the pages must live on `ui`; only
    the path changes. Every other argument is passed through untouched.
    """

    def __init__(self, target: Blueprint, old: str, new: str):
        self._target, self._old, self._new = target, old, new
        self.name = target.name

    def add_url_rule(self, rule: str, endpoint: str | None = None, view_func: Any = None, **options: Any) -> None:
        self._target.add_url_rule(rule.replace(self._old, self._new, 1), endpoint, view_func, **options)


def _slug_check(value: str) -> str | None:
    return site.slug_problem(value)


def _page_save(obj: SitePage, data: dict[str, Any], is_new: bool) -> None:
    if not is_new and obj.is_published and not can("site.publish"):
        changed = [k for k in PUBLIC_FIELDS if k in data and data[k] != getattr(obj, k)]
        if changed:  # a live page: what the public sees changes only through an admin
            raise ApiError("site_publish_required", "Changing a published page needs site.publish", 409)
    if data.get("is_home") and not obj.is_home:
        current = site.published_home()
        if current is not None and current.id != obj.id and not can("site.publish"):
            raise ApiError("site_publish_required", "Replacing the published home page needs site.publish", 409)
        site.clear_other_homes(obj, current_user.id if current_user.is_authenticated else None)
    if current_user.is_authenticated:
        obj.updated_by = current_user.id


def _page_delete(obj: SitePage) -> None:
    from app.common import audit

    if obj.is_published and not can("site.publish"):
        raise ApiError("site_publish_required", "Deleting a published page needs site.publish", 403)
    audit.record("site_page.deleted", "site_page", obj.id, {"slug": obj.slug, "was_published": obj.is_published})
    db.session.delete(obj)


pages_spec = _SitePagesSpec(
    name="site_pages", model=SitePage, write_perm="site.manage", read_perm="site.manage",
    schema={
        "slug": F("str", required=True, max_len=60, check=_slug_check),
        "title": F("str", required=True, max_len=120),
        "kind": F("str", choices=site.PAGE_KINDS, default="custom"),
        "is_home": F("bool", default=False),
        "show_in_nav": F("bool", default=False),
        "nav_order": F("int", min_value=0, max_value=1000, default=0),
        "seo_title": F("str", max_len=70, default=""),
        "seo_description": F("text", max_len=160, default=""),
    },
    form=[FormField("title"), FormField("slug", help=True),
          FormField("kind", "select", lambda: [(k, f"site.kind.{k}") for k in site.PAGE_KINDS], translate_options=True),
          FormField("is_home", "checkbox", help=True), FormField("show_in_nav", "checkbox"),
          FormField("nav_order", "number"), FormField("seo_title", help=True),
          FormField("seo_description", "textarea", help=True)],
    columns=[Column("title", "link"), Column("slug"), Column("is_home", "bool"),
             Column("published", "bool", getter=lambda p: p.is_published), Column("updated_at", "datetime")],
    order_by=(SitePage.nav_order, SitePage.id), serialize=page_json, before_save=_page_save,
    delete_fn=_page_delete, detail_template="site/page_detail.html",
    detail_context=lambda p: {"page_data": page_json(p), "can_publish": can("site.publish")},
)
# The engine's JSON routes are replaced by the allow-listed ones below (blocks only in the detail):
# they go to a blueprint that is never registered.
register(cast(Blueprint, _Prefixed(ui, "/site_pages", "/site/pages")),
         Blueprint("site_pages_unused_api", __name__), pages_spec)


def _page_or_404(page_id: int) -> SitePage:
    page = db.session.get(SitePage, page_id)
    if page is None:
        raise not_found("site_page")
    return page


# ── Builder (no-JS fallback included) ───────────────────────────────────────
def _builder_context(page: SitePage, errors: dict[str, str] | None = None,
                     blocks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"page": page, "blocks": blocks if blocks is not None else (page.draft_blocks or []),
            # `site_theme`, not `theme` (contract §3.3): `theme()` is the panel's colour-mode global used by
            # base.html, and a context variable of the same name would shadow it.
            "block_types": site.block_types_meta(), "site_theme": site.public_settings()["theme"],
            "presets": site.THEME_PRESETS, "errors": errors or {}, "page_data": page_json(page),
            "limits": site.limits(), "can_publish": can("site.publish")}


def _apply_action(blocks: list[dict[str, Any]], form: Any) -> tuple[list[dict[str, Any]], str]:
    """One no-JS editor action on a copy of the draft. Returns (blocks, block id to scroll to)."""
    action = form.get("action", "")
    block_id = form.get("block_id", "")
    blocks = [dict(b) for b in blocks]
    index = next((i for i, b in enumerate(blocks) if b.get("id") == block_id), None)
    if action == "add":
        block_type = form.get("type", "")
        if block_type not in site.BLOCK_TYPES:
            raise site.BlockValidationError({"type": "error.site_unknown_type"})
        new = {"type": block_type, "id": site.new_block_id({str(b.get("id")) for b in blocks}),
               "data": site.default_data(block_type)}
        blocks.insert(index + 1 if index is not None else len(blocks), new)
        return blocks, new["id"]
    if index is None:
        raise ApiError("not_found", "block not found", 404)
    if action == "update":
        blocks[index] = {"type": blocks[index]["type"], "id": block_id,
                         "data": site.form_block_data(blocks[index]["type"], form)}
    elif action == "move_up" and index > 0:
        blocks[index - 1], blocks[index] = blocks[index], blocks[index - 1]
    elif action == "move_down" and index < len(blocks) - 1:
        blocks[index + 1], blocks[index] = blocks[index], blocks[index + 1]
    elif action == "delete":
        blocks.pop(index)
        return blocks, ""
    return blocks, block_id


def _version_or_400(value: Any) -> Any:
    try:
        return site.parse_version(value)
    except ValueError as exc:
        raise ApiError("validation_error", "Validation failed", 400, fields={"updated_at": str(exc)}) from None


@ui.route("/site/pages/<int:page_id>/builder", methods=["GET", "POST"])
@require("site.manage")
def site_builder(page_id: int):
    page = _page_or_404(page_id)
    if request.method == "GET":
        return render_template("site/builder.html", **_builder_context(page))
    action = request.form.get("action", "")
    if action not in BUILDER_ACTIONS:
        raise ApiError("validation_error", "Unknown action", 400)
    expected = _version_or_400(request.form.get("updated_at"))
    attempted: list[dict[str, Any]] | None = None
    try:
        attempted, anchor = _apply_action(page.draft_blocks or [], request.form)
        site.save_draft(page, attempted, current_user.id, expected, action=action)
        db.session.commit()
    except site.BlockValidationError as exc:
        db.session.rollback()
        page = _page_or_404(page_id)
        return render_template("site/builder.html", **_builder_context(page, exc.fields, attempted)), 422
    except site.SiteError as exc:
        db.session.rollback()
        flash(f"flash.{exc.code}", "error")
        return redirect(url_for("ui.site_builder", page_id=page_id))
    flash("flash.site_blocks_saved", "success")
    return redirect(url_for("ui.site_builder", page_id=page_id) + (f"#{anchor}" if anchor else ""))


@ui.route("/site/pages/<int:page_id>/preview")
@require("site.manage")
def site_preview(page_id: int):
    """The shop template with the DRAFT blocks, inside the panel (opens in a new tab, never framed)."""
    page = _page_or_404(page_id)
    resp = render_template("shop/page.html", page=page, blocks=site.prepare_blocks(page.draft_blocks),
                           texts=shop_service.settings(), site=site.public_settings(), nav=site.nav_links(),
                           preview=True, indexable=False)
    return resp, 200, {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}


def _publish_action(page_id: int, publish: bool):
    page = _page_or_404(page_id)
    expected = _version_or_400(request.form.get("updated_at"))
    try:
        (site.publish if publish else site.unpublish)(page, current_user.id, expected)
        if publish:
            from app.modules.onboarding import complete_site_step_if_published

            complete_site_step_if_published()
        db.session.commit()
    except site.SiteError as exc:
        db.session.rollback()
        flash(f"flash.{exc.code}", "error")
        return redirect(url_for("ui.site_pages_detail", obj_id=page_id))
    flash("flash.site_published" if publish else "flash.site_unpublished", "success")
    return redirect(url_for("ui.site_pages_detail", obj_id=page_id))


@ui.route("/site/pages/<int:page_id>/publish", methods=["POST"])
@require("site.publish")
def site_publish(page_id: int):
    return _publish_action(page_id, True)


@ui.route("/site/pages/<int:page_id>/unpublish", methods=["POST"])
@require("site.publish")
def site_unpublish(page_id: int):
    return _publish_action(page_id, False)


# ── Theme and brand ─────────────────────────────────────────────────────────
THEME_KEYS = ("site.theme", "site.brand_name", "site.footer_text")


@ui.route("/site/theme", methods=["GET", "POST"])
@require("site.manage")
def site_theme():
    """Everyone with site.manage sees the settings; saving needs site.publish (it is live at once)."""
    from app.modules.admin import save_settings, settings_form_payload

    current = site.public_settings()
    values = {"site.theme": current["theme"], "site.brand_name": current["brand_name"],
              "site.footer_text": current["footer_text"]}
    errors: dict[str, str] = {}
    if request.method == "POST":
        if not can("site.publish"):
            raise ApiError("forbidden", "Missing permission", 403)
        form = {k: v for k, v in request.form.items() if k in THEME_KEYS}
        payload = settings_form_payload(_OnlyKeys(form))
        try:
            save_settings(payload)
            flash("flash.saved", "success")
            return redirect(url_for("ui.site_theme"))
        except ApiError as exc:
            db.session.rollback()
            errors = exc.fields
            values.update(form)
    return render_template("site/theme.html", values=values, errors=errors, presets=site.THEME_PRESETS,
                           can_save=can("site.publish")), (422 if errors else 200)


class _OnlyKeys:
    """`settings_form_payload` reads `form.getlist(key)`; this offers just the theme keys."""

    def __init__(self, data: dict[str, str]):
        self._data = data

    def getlist(self, key: str) -> list[str]:
        return [self._data[key]] if key in self._data else []


# ── JSON API (/api/v1/site/...) ─────────────────────────────────────────────
@api.route("/site/pages")
@require("site.manage")
def site_pages_api():
    pages = db.session.scalars(db.select(SitePage).order_by(SitePage.nav_order, SitePage.id)).all()
    return jsonify({"items": [page_json(p) for p in pages], "total": len(pages)})


@api.route("/site/pages/<int:page_id>")
@require("site.manage")
def site_page_api(page_id: int):
    return jsonify(page_json(_page_or_404(page_id), blocks=True))


@api.route("/site/pages/<int:page_id>/blocks", methods=["PUT"])
@require("site.manage")
def site_blocks_api(page_id: int):
    page = _page_or_404(page_id)
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or "blocks" not in body:
        return jsonify({"error": "validation", "fields": {"blocks": "error.site_blocks_not_list"}}), 400
    expected = _version_or_400(body.get("updated_at"))
    try:
        blocks = site.save_draft(page, body["blocks"], current_user.id, expected)
        db.session.commit()
    except site.BlockValidationError as exc:
        db.session.rollback()
        return jsonify({"error": "validation", "fields": exc.fields}), 400
    except site.SiteError as exc:
        db.session.rollback()
        raise ApiError(exc.code, "The page changed since it was loaded", exc.status) from None
    page = _page_or_404(page_id)
    return jsonify({"blocks": blocks, "updated_at": iso(page.updated_at)})


def _publish_api(page_id: int, publish: bool):
    page = _page_or_404(page_id)
    body = request.get_json(silent=True)
    expected = _version_or_400(body.get("updated_at") if isinstance(body, dict) else None)
    try:
        (site.publish if publish else site.unpublish)(page, current_user.id, expected)
        if publish:
            from app.modules.onboarding import complete_site_step_if_published

            complete_site_step_if_published()
        db.session.commit()
    except site.SiteError as exc:
        db.session.rollback()
        raise ApiError(exc.code, exc.code, exc.status) from None
    return jsonify(page_json(_page_or_404(page_id)))


@api.route("/site/pages/<int:page_id>/publish", methods=["POST"])
@require("site.publish")
def site_publish_api(page_id: int):
    return _publish_api(page_id, True)


@api.route("/site/pages/<int:page_id>/unpublish", methods=["POST"])
@require("site.publish")
def site_unpublish_api(page_id: int):
    return _publish_api(page_id, False)


@api.route("/site/block-types")
@require("site.manage")
def site_block_types_api():
    return jsonify({"types": site.block_types_meta(), "limits": site.limits(), "presets": list(site.THEME_PRESETS)})
