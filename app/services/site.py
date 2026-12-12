"""Site builder (ADR-019 §3): block schema, validation, starter templates, publishing and render helpers.

A page is a list of typed blocks `{"type", "id", "data"}`. The schema below is an allow-list: an
unknown block type or field is an error, every text is plain text (templates escape it, nothing is
ever rendered with `|safe`), links are `https://…` or a site path, icons are Bootstrap Icons names.
The same metadata drives the panel's form generator (`block_types_meta`), so the editor and the
validator cannot drift apart.

Publishing copies the draft to `published_blocks` in one UPDATE (compare-and-set on `updated_at`
when the caller passes the version it edited); the shop process only ever renders published blocks.
"""
from __future__ import annotations

import json
import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from flask import Flask

from app.common import audit
from app.common.i18n import t
from app.extensions import db
from app.models import AppSetting, SitePage

# ── Limits and names ────────────────────────────────────────────────────────
MAX_BLOCKS = 40
MAX_JSON_BYTES = 64 * 1024
MAX_LINK_LEN = 300
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?$")
#: Paths the shop (or the panel) already owns, plus names kept free for later.
RESERVED_SLUGS = frozenset({"d", "static", "healthz", "readyz", "contact", "pgp.asc", "lang", "shop", "admin",
                            "api", "setup", "auth"})
PAGE_KINDS = ("landing", "shop", "custom")
THEME_PRESETS = ("obsidian", "light", "ocean", "forest", "sunset")
DEFAULT_THEME = "obsidian"
STARTER_TEMPLATES = ("landing", "shop_only", "minimal")
BLOCK_ID_RE = re.compile(r"^b-[0-9a-f]{8}$")
ICON_RE = re.compile(r"^[a-z0-9-]{1,40}$")
_PARAGRAPH_SPLIT = re.compile(r"\n[ \t]*\n")
_ALLOWED_CONTROLS = {"\n", "\t"}


class BlockValidationError(ValueError):
    """`fields` maps "<block index>.<field>" (items: "<i>.items.<j>.<field>", whole list: "blocks")
    to an i18n key."""

    def __init__(self, fields: dict[str, str]):
        super().__init__("validation")
        self.fields = fields


class SiteError(Exception):
    """A refused site operation: `code` is an i18n suffix (error.<code> / flash.<code>)."""

    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


# ── Block schema ────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class FieldSpec:
    name: str
    #: text (one line), textarea (multi-line), link, icon, choice, int, bool, items
    kind: str
    max_len: int = 0
    choices: tuple[str, ...] = ()
    min_value: int = 0
    max_value: int = 0
    default: Any = ""
    item_fields: tuple[FieldSpec, ...] = ()
    min_items: int = 0
    max_items: int = 0

    def meta(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "kind": self.kind, "label_key": f"site.field.{self.name}",
                               "default": self.default}
        if self.kind in ("text", "textarea"):
            out["max_len"] = self.max_len
        elif self.kind == "link":
            out["max_len"] = MAX_LINK_LEN
        elif self.kind == "icon":
            out["pattern"] = ICON_RE.pattern
        elif self.kind == "choice":
            out["choices"] = list(self.choices)
        elif self.kind == "int":
            out["min"], out["max"] = self.min_value, self.max_value
        elif self.kind == "items":
            out["min_items"], out["max_items"] = self.min_items, self.max_items
            out["fields"] = [f.meta() for f in self.item_fields]
        return out


def _text(name: str, max_len: int) -> FieldSpec:
    return FieldSpec(name, "text", max_len=max_len)


def _area(name: str, max_len: int) -> FieldSpec:
    return FieldSpec(name, "textarea", max_len=max_len)


def _link(name: str) -> FieldSpec:
    return FieldSpec(name, "link")


HEADING = _text("heading", 120)

BLOCK_TYPES: dict[str, tuple[FieldSpec, ...]] = {
    "hero": (HEADING, _area("subheading", 300), _text("cta_label", 40), _link("cta_href"),
             _text("secondary_label", 40), _link("secondary_href"),
             FieldSpec("align", "choice", choices=("start", "center"), default="center")),
    "text": (HEADING, _area("body", 5000)),
    "features": (HEADING, FieldSpec("items", "items", default=[], min_items=1, max_items=12, item_fields=(
        FieldSpec("icon", "icon"), _text("title", 80), _area("body", 400)))),
    "products": (HEADING, FieldSpec("limit", "int", min_value=1, max_value=48, default=12),
                 FieldSpec("show_prices", "bool", default=True)),
    "cta": (HEADING, _area("body", 400), _text("button_label", 40), _link("button_href")),
    "faq": (HEADING, FieldSpec("items", "items", default=[], min_items=1, max_items=30, item_fields=(
        _text("q", 200), _area("a", 2000)))),
    "steps": (HEADING, FieldSpec("items", "items", default=[], min_items=1, max_items=8, item_fields=(
        _text("title", 80), _area("body", 400)))),
    "contact": (HEADING, _area("body", 1000)),
    "divider": (),
}
#: Bootstrap Icons shown next to each block type in the editor.
BLOCK_ICONS = {"hero": "megaphone", "text": "text-paragraph", "features": "grid-3x2-gap", "products": "bag",
               "cta": "cursor", "faq": "question-circle", "steps": "list-ol", "contact": "envelope",
               "divider": "dash-lg"}
#: label field -> link field: one without the other is an error.
LINK_PAIRS: dict[str, tuple[tuple[str, str], ...]] = {
    "hero": (("cta_label", "cta_href"), ("secondary_label", "secondary_href")),
    "cta": (("button_label", "button_href"),),
}


def block_types_meta() -> list[dict[str, Any]]:
    """Schema metadata for the editor's form generator (`GET /api/v1/site/block-types`)."""
    return [{"type": name, "label_key": f"site.block.{name}", "icon": BLOCK_ICONS[name],
             "fields": [f.meta() for f in fields]} for name, fields in BLOCK_TYPES.items()]


def limits() -> dict[str, int]:
    return {"max_blocks": MAX_BLOCKS, "max_json_bytes": MAX_JSON_BYTES, "max_link_len": MAX_LINK_LEN}


def new_block_id(taken: set[str] | None = None) -> str:
    while True:
        candidate = f"b-{secrets.token_hex(4)}"
        if not taken or candidate not in taken:
            return candidate


# ── Validation ──────────────────────────────────────────────────────────────
def slug_problem(slug: str) -> str | None:
    """CRUD check for `site_pages.slug` (error.<code>)."""
    if not SLUG_RE.match(slug or ""):
        return "site_invalid_slug"
    if slug in RESERVED_SLUGS:
        return "site_reserved_slug"
    return None


def is_safe_link(value: str) -> bool:
    """`https://host/...` (no credentials) or a site path starting with one "/"."""
    if not value or len(value) > MAX_LINK_LEN or "\\" in value:
        return False
    if any(ch.isspace() or unicodedata.category(ch) == "Cc" for ch in value):
        return False
    if value.startswith("/"):
        return not value.startswith("//")
    if not value.startswith("https://"):
        return False
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    return parsed.scheme == "https" and bool(parsed.hostname) and not (parsed.username or parsed.password)


def is_external(value: str) -> bool:
    return str(value or "").startswith("https://")


def _clean_text(raw: Any, spec: FieldSpec) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError("error.site_not_text")
    value = raw.replace("\r\n", "\n").replace("\r", "\n")
    if spec.kind != "textarea":
        value = value.replace("\n", " ")
    if any(unicodedata.category(ch) == "Cc" and ch not in _ALLOWED_CONTROLS for ch in value):
        raise ValueError("error.site_control_chars")
    value = value.strip()
    if spec.max_len and len(value) > spec.max_len:
        raise ValueError("error.too_long")
    return value


def _clean_scalar(raw: Any, spec: FieldSpec) -> Any:
    if spec.kind in ("text", "textarea"):
        return _clean_text(raw, spec)
    if spec.kind == "link":
        value = _clean_text(raw, FieldSpec(spec.name, "text"))
        if value and not is_safe_link(value):
            raise ValueError("error.site_invalid_link")
        return value
    if spec.kind == "icon":
        value = _clean_text(raw, FieldSpec(spec.name, "text"))
        if value and not ICON_RE.match(value):
            raise ValueError("error.site_invalid_icon")
        return value
    if spec.kind == "choice":
        if raw is None or raw == "":
            return spec.default
        if not isinstance(raw, str) or raw not in spec.choices:
            raise ValueError("error.invalid_choice")
        return raw
    if spec.kind == "int":
        if raw is None or raw == "":
            return spec.default
        if isinstance(raw, bool):
            raise ValueError("error.invalid_number")
        number: int
        if isinstance(raw, int):
            number = raw
        elif isinstance(raw, str) and re.fullmatch(r"\s*-?\d{1,6}\s*", raw):
            number = int(raw)
        else:
            raise ValueError("error.invalid_number")
        if number < spec.min_value:
            raise ValueError("error.too_small")
        if number > spec.max_value:
            raise ValueError("error.too_large")
        return number
    if spec.kind == "bool":
        if raw is None:
            return spec.default
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str) and raw.strip().lower() in {"1", "true", "on", "yes", "0", "false", "off", "no", ""}:
            return raw.strip().lower() in {"1", "true", "on", "yes"}
        raise ValueError("error.site_not_bool")
    raise ValueError("error.site_unknown_field")  # pragma: no cover - schema bug


def _clean_fields(fields: tuple[FieldSpec, ...], data: dict[str, Any], prefix: str,
                  errors: dict[str, str]) -> dict[str, Any]:
    known = {f.name for f in fields}
    for key in data:
        if key not in known:
            errors[f"{prefix}.{key}"] = "error.site_unknown_field"
    out: dict[str, Any] = {}
    for spec in fields:
        raw = data.get(spec.name)
        if spec.kind == "items":
            out[spec.name] = _clean_items(spec, raw, f"{prefix}.{spec.name}", errors)
            continue
        try:
            out[spec.name] = _clean_scalar(raw, spec)
        except ValueError as exc:
            errors[f"{prefix}.{spec.name}"] = str(exc)
            out[spec.name] = spec.default
    return out


def _clean_items(spec: FieldSpec, raw: Any, prefix: str, errors: dict[str, str]) -> list[dict[str, Any]]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        errors[prefix] = "error.site_items_invalid"
        return []
    if len(raw) > spec.max_items + 5:  # empty rows are dropped below; anything far beyond is refused at once
        errors[prefix] = "error.site_items_count"
        return []
    items: list[dict[str, Any]] = []
    for j, item in enumerate(raw):
        if not isinstance(item, dict):
            errors[f"{prefix}.{j}"] = "error.site_items_invalid"
            continue
        cleaned = _clean_fields(spec.item_fields, item, f"{prefix}.{j}", errors)
        if any(v not in ("", None) for v in cleaned.values()):
            items.append(cleaned)  # an all-empty row (the editor's spare row) is dropped
    if not spec.min_items <= len(items) <= spec.max_items and prefix not in errors:
        errors[prefix] = "error.site_items_count"
    return items


def validate_blocks(raw: Any) -> list[dict[str, Any]]:
    """Normalise a page's block list or raise BlockValidationError.

    Every declared field is present in the result (defaults filled in), text is stripped and has
    "\\n" line ends, ids missing from the input are generated (`b-<8 hex>`).
    """
    if not isinstance(raw, list):
        raise BlockValidationError({"blocks": "error.site_blocks_not_list"})
    if len(raw) > MAX_BLOCKS:
        raise BlockValidationError({"blocks": "error.site_too_many_blocks"})
    errors: dict[str, str] = {}
    supplied: set[str] = {str(b["id"]) for b in raw if isinstance(b, dict) and isinstance(b.get("id"), str)}
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for i, block in enumerate(raw):
        prefix = str(i)
        if not isinstance(block, dict):
            errors[prefix] = "error.site_block_invalid"
            continue
        for key in block:
            if key not in ("type", "id", "data"):
                errors[f"{prefix}.{key}"] = "error.site_unknown_field"
        block_type = block.get("type")
        if not isinstance(block_type, str) or block_type not in BLOCK_TYPES:
            errors[f"{prefix}.type"] = "error.site_unknown_type"
            continue
        block_id = block.get("id")
        if block_id in (None, ""):
            block_id = new_block_id(supplied | seen)
        elif not isinstance(block_id, str) or not BLOCK_ID_RE.match(block_id):
            errors[f"{prefix}.id"] = "error.site_invalid_block_id"
            continue
        elif block_id in seen:
            errors[f"{prefix}.id"] = "error.site_duplicate_block_id"
            continue
        seen.add(block_id)
        data = block.get("data")
        if data is None:
            data = {}
        if not isinstance(data, dict):
            errors[f"{prefix}.data"] = "error.site_block_invalid"
            continue
        clean = _clean_fields(BLOCK_TYPES[block_type], data, prefix, errors)
        for label, href in LINK_PAIRS.get(block_type, ()):
            if clean.get(label) and not clean.get(href) and f"{prefix}.{href}" not in errors:
                errors[f"{prefix}.{href}"] = "error.required"
            elif clean.get(href) and not clean.get(label) and f"{prefix}.{label}" not in errors:
                errors[f"{prefix}.{label}"] = "error.required"
        out.append({"type": block_type, "id": block_id, "data": clean})
    if errors:
        raise BlockValidationError(errors)
    if len(json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode()) > MAX_JSON_BYTES:
        raise BlockValidationError({"blocks": "error.site_blocks_too_large"})
    return out


def default_data(block_type: str) -> dict[str, Any]:
    """Starting data of a block added in the editor (valid as it is: lists get one placeholder row)."""
    data: dict[str, Any] = {}
    for spec in BLOCK_TYPES[block_type]:
        if spec.kind == "items":
            item = {f.name: ("" if f.kind != "icon" else "check2-circle") for f in spec.item_fields}
            first = spec.item_fields[0].name if spec.item_fields[0].kind != "icon" else spec.item_fields[1].name
            item[first] = t("site.placeholder.item")
            data[spec.name] = [item]
        else:
            data[spec.name] = spec.default
    if "heading" in data and block_type != "divider":
        data["heading"] = t(f"site.block.{block_type}")
    return data


def form_block_data(block_type: str, form: Any) -> dict[str, Any]:
    """Data of one block from the no-JS editor form: `data-<field>`, list rows `data-<list>-<j>-<field>`."""
    data: dict[str, Any] = {}
    for spec in BLOCK_TYPES[block_type]:
        key = f"data-{spec.name}"
        if spec.kind == "items":
            rows: dict[int, dict[str, Any]] = {}
            pattern = re.compile(rf"^data-{re.escape(spec.name)}-(\d{{1,3}})-([a-z_]+)$")
            for name in form:
                match = pattern.match(name)
                if match:
                    rows.setdefault(int(match.group(1)), {})[match.group(2)] = form.get(name, "")
            data[spec.name] = [rows[j] for j in sorted(rows)]
        elif spec.kind == "bool":
            values = form.getlist(key) if hasattr(form, "getlist") else [form.get(key)]
            data[spec.name] = bool(values) and str(values[-1]).lower() in {"1", "true", "on", "yes"}
        elif key in form:
            data[spec.name] = form.get(key, "")
    return data


# ── Starter templates ───────────────────────────────────────────────────────
def _items(prefix: str, n: int, fields: tuple[str, ...], icons: tuple[str, ...] = ()) -> list[dict[str, str]]:
    rows = []
    for i in range(1, n + 1):
        row = {f: t(f"site.starter.{prefix}{i}.{f}") for f in fields}
        if icons:
            row = {"icon": icons[i - 1], **row}
        rows.append(row)
    return rows


def _hero(cta_href: str = "/shop", secondary: bool = True) -> dict[str, Any]:
    return {"type": "hero", "data": {
        "heading": t("site.starter.hero.heading"), "subheading": t("site.starter.hero.subheading"),
        "cta_label": t("site.starter.hero.cta_label"), "cta_href": cta_href,
        "secondary_label": t("site.starter.hero.secondary_label") if secondary else "",
        "secondary_href": "/contact" if secondary else "", "align": "center"}}


def _contact_block() -> dict[str, Any]:
    return {"type": "contact", "data": {"heading": t("site.starter.contact.heading"),
                                        "body": t("site.starter.contact.body")}}


def _about_page() -> dict[str, Any]:
    return {"slug": "about", "title": t("site.starter.about.title"), "kind": "custom", "is_home": False,
            "show_in_nav": True, "nav_order": 10, "seo_title": t("site.starter.about.title")[:70],
            "seo_description": t("site.starter.about.seo_description")[:160],
            "blocks": [{"type": "text", "data": {"heading": t("site.starter.about.heading"),
                                                 "body": t("site.starter.about.body")}},
                       _contact_block()]}


def starter_pages(name: str) -> list[dict[str, Any]]:
    """Pages (with blocks) of a starter template, in the current UI language."""
    home: dict[str, Any] = {"slug": "home", "title": t("site.starter.home.title"), "is_home": True,
                            "show_in_nav": False, "nav_order": 0, "seo_title": t("site.starter.home.title")[:70],
                            "seo_description": t("site.starter.home.seo_description")[:160]}
    if name == "landing":
        home.update(kind="landing", blocks=[
            _hero(),
            {"type": "features", "data": {"heading": t("site.starter.features.heading"),
                                          "items": _items("feature", 3, ("title", "body"),
                                                          ("lightning-charge", "shield-lock", "chat-dots"))}},
            {"type": "products", "data": {"heading": t("site.starter.products.heading"), "limit": 6,
                                          "show_prices": True}},
            {"type": "steps", "data": {"heading": t("site.starter.steps.heading"),
                                       "items": _items("step", 3, ("title", "body"))}},
            {"type": "faq", "data": {"heading": t("site.starter.faq.heading"), "items": _items("faq", 3, ("q", "a"))}},
            {"type": "cta", "data": {"heading": t("site.starter.cta.heading"), "body": t("site.starter.cta.body"),
                                     "button_label": t("site.starter.cta.button_label"), "button_href": "/shop"}},
        ])
        return [home, _about_page()]
    if name == "shop_only":
        home.update(kind="shop", blocks=[
            _hero(secondary=False),
            {"type": "products", "data": {"heading": t("site.starter.products.heading"), "limit": 48,
                                          "show_prices": True}},
            _contact_block(),
        ])
        return [home]
    if name == "minimal":
        home.update(kind="landing", blocks=[
            _hero(),
            {"type": "text", "data": {"heading": t("site.starter.about.heading"), "body": t("site.starter.about.body")}},
            _contact_block(),
        ])
        return [home]
    raise SiteError("site_unknown_template", 422)


def pages_exist() -> bool:
    return bool(db.session.scalar(db.select(db.func.count()).select_from(SitePage)))


def apply_starter(name: str, user_id: int | None) -> list[SitePage]:
    """Create the template's pages as drafts, only on an empty site. The caller commits."""
    if name not in STARTER_TEMPLATES:
        raise SiteError("site_unknown_template", 422)
    if pages_exist():
        raise SiteError("site_pages_exist")
    created = []
    for spec in starter_pages(name):
        blocks = validate_blocks(spec.pop("blocks"))
        page = SitePage(**spec, draft_blocks=blocks, created_by=user_id, updated_by=user_id)
        db.session.add(page)
        db.session.flush()
        audit.record("site_page.created", "site_page", page.id, {"template": name, "slug": page.slug})
        created.append(page)
    return created


# ── Drafts and publishing (compare-and-set) ─────────────────────────────────
def parse_version(value: Any) -> datetime | None:
    """The `updated_at` a client edited (ISO 8601) or None when it sent none; ValueError when malformed."""
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError("error.invalid_datetime")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("error.invalid_datetime") from None
    if moment.tzinfo is None:
        raise ValueError("error.invalid_datetime")
    return moment


def _cas_update(page: SitePage, expected: datetime | None, values: dict[str, Any], *extra_where: Any) -> bool:
    stmt = db.update(SitePage).where(SitePage.id == page.id, *extra_where)
    if expected is not None:
        stmt = stmt.where(SitePage.updated_at == expected)
    stmt = stmt.values(**values, updated_at=db.func.clock_timestamp()).returning(SitePage.id)
    row = db.session.execute(stmt, execution_options={"synchronize_session": False}).first()
    db.session.expire(page)
    return row is not None


def save_draft(page: SitePage, raw_blocks: Any, user_id: int | None, expected: datetime | None = None,
               action: str = "") -> list[dict[str, Any]]:
    """Validate and store the draft. Raises BlockValidationError, or SiteError("site_stale_page") when
    `expected` no longer matches. The caller commits."""
    blocks = validate_blocks(raw_blocks)
    if not _cas_update(page, expected, {"draft_blocks": blocks, "updated_by": user_id}):
        raise SiteError("site_stale_page")
    details: dict[str, Any] = {"blocks": len(blocks)}
    if action:
        details["action"] = action
    audit.record("site_page.blocks_saved", "site_page", page.id, details)
    return blocks


def publish(page: SitePage, user_id: int | None, expected: datetime | None = None) -> None:
    """Copy the draft to the published version in one statement. The caller commits."""
    page_id, blocks = page.id, len(page.draft_blocks or [])
    ok = _cas_update(page, expected, {"published_blocks": SitePage.draft_blocks,
                                      "published_at": db.func.clock_timestamp(), "updated_by": user_id},
                     db.func.jsonb_array_length(SitePage.draft_blocks) > 0)
    if not ok:
        raise SiteError("site_nothing_to_publish" if blocks == 0 else "site_stale_page")
    audit.record("site_page.published", "site_page", page_id, {"blocks": blocks})


def unpublish(page: SitePage, user_id: int | None, expected: datetime | None = None) -> None:
    page_id, was_published = page.id, page.published_at is not None
    ok = _cas_update(page, expected, {"published_blocks": None, "published_at": None, "updated_by": user_id},
                     SitePage.published_at.is_not(None))
    if not ok:
        raise SiteError("site_stale_page" if was_published else "site_not_published")
    audit.record("site_page.unpublished", "site_page", page_id, {})


def clear_other_homes(page: SitePage, user_id: int | None) -> None:
    """Clear the former home page with a timestamp, actor and audit event in the same transaction."""
    stmt = db.update(SitePage).where(SitePage.is_home.is_(True))
    if page.id is not None:
        stmt = stmt.where(SitePage.id != page.id)
    rows = db.session.execute(
        stmt.values(is_home=False, updated_at=db.func.clock_timestamp(), updated_by=user_id)
        .returning(SitePage.id),
        execution_options={"synchronize_session": False},
    ).scalars()
    for page_id in rows:
        audit.record("site_page.updated", "site_page", page_id,
                     {"fields": ["is_home"], "reason": "home_page_replaced"})


# ── Public side (shop process and panel preview) ────────────────────────────
def public_path(page: SitePage) -> str:
    return "/" if page.is_home else f"/p/{page.slug}"


def _published():
    return db.select(SitePage).where(SitePage.published_at.is_not(None), SitePage.published_blocks.is_not(None))


def published_home() -> SitePage | None:
    return db.session.scalar(_published().where(SitePage.is_home.is_(True)))


def published_page(slug: str) -> SitePage | None:
    if not SLUG_RE.match(slug or ""):
        return None
    return db.session.scalar(_published().where(SitePage.slug == slug))


def nav_links() -> list[dict[str, str]]:
    """Published pages marked "show in navigation", by nav_order (the shop adds Catalogue and Contact)."""
    pages = db.session.scalars(_published().where(SitePage.show_in_nav.is_(True))
                               .order_by(SitePage.nav_order, SitePage.id).limit(12)).all()
    return [{"label": p.title, "url": public_path(p), "slug": p.slug} for p in pages]


def public_settings() -> dict[str, str]:
    """Theme preset and brand texts (Site → Theme), one query; an unknown stored theme falls back."""
    keys = ("site.theme", "site.brand_name", "site.footer_text")
    stored = {row.key: row.value for row in db.session.scalars(db.select(AppSetting).where(AppSetting.key.in_(keys)))}
    theme = stored.get("site.theme")
    return {"theme": theme if theme in THEME_PRESETS else DEFAULT_THEME,
            "brand_name": str(stored.get("site.brand_name") or ""),
            "footer_text": str(stored.get("site.footer_text") or "")}


def prepare_blocks(blocks: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Blocks ready for the templates: products get live catalogue rows, contact gets the shop's links.

    Reads the catalogue and the shop texts at most once, whatever the number of blocks.
    """
    from app.services import shop

    blocks = list(blocks or [])
    catalogue: list[dict[str, Any]] | None = None
    contact: dict[str, Any] | None = None
    out = []
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") not in BLOCK_TYPES:
            continue  # stored before a schema change: skipped rather than breaking the page
        view = {"type": block["type"], "id": block.get("id", ""), "data": dict(block.get("data") or {})}
        for spec in BLOCK_TYPES[view["type"]]:  # defence in depth: a row edited outside the app
            if spec.kind == "link" and not is_safe_link(str(view["data"].get(spec.name) or "")):
                view["data"][spec.name] = ""
        if view["type"] == "products":
            if catalogue is None:
                catalogue = shop.catalog()
            try:
                limit = max(1, min(48, int(view["data"].get("limit") or 12)))
            except (TypeError, ValueError):
                limit = 12
            view["items"] = catalogue[:limit]
        elif view["type"] == "contact":
            if contact is None:
                texts = shop.settings()
                has_pgp = False
                if texts["shop.pgp_public_key"]:
                    try:
                        shop.pgp_public_key_info(texts["shop.pgp_public_key"])
                        has_pgp = True
                    except ValueError:
                        has_pgp = False
                contact = {"links": shop.contact_links(texts["shop.contact_links"]), "has_pgp": has_pgp}
            view.update(contact)
        out.append(view)
    return out


def paragraphs(text: Any) -> list[str]:
    """Plain text split on blank lines; each part is rendered escaped inside its own <p>."""
    return [part.strip() for part in _PARAGRAPH_SPLIT.split(str(text or "")) if part.strip()]


def register_jinja(app: Flask) -> None:
    app.jinja_env.filters["site_paragraphs"] = paragraphs
    app.jinja_env.tests["site_external"] = is_external


__all__ = ["BLOCK_TYPES", "BlockValidationError", "PAGE_KINDS", "RESERVED_SLUGS", "STARTER_TEMPLATES", "SiteError",
           "THEME_PRESETS", "apply_starter", "block_types_meta", "default_data", "form_block_data",
           "prepare_blocks", "publish", "save_draft", "starter_pages", "unpublish", "validate_blocks"]
