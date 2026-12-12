"""Site builder (ADR-019 §3): block validation, pages, drafts, publishing, theme and shop rendering."""
from __future__ import annotations

import json

import pytest
from flask import template_rendered
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import AppSetting, AuditEvent, SitePage
from app.services import site
from tests.test_delivery import make_product
from tests.test_shop import shop, shop_app, update_product  # noqa: F401  (fixtures)


# ── helpers ─────────────────────────────────────────────────────────────────
def errors_of(blocks) -> dict[str, str]:
    with pytest.raises(site.BlockValidationError) as info:
        site.validate_blocks(blocks)
    return info.value.fields


def make_page(app, slug="about", title="About", *, blocks=None, published=False, is_home=False,
              show_in_nav=False, nav_order=0, **extra) -> int:
    with app.test_request_context():
        clean = site.validate_blocks(blocks if blocks is not None else [{"type": "text", "data": {"body": "Hello"}}])
        page = SitePage(slug=slug, title=title, kind="custom", is_home=is_home, show_in_nav=show_in_nav,
                        nav_order=nav_order, draft_blocks=clean, **extra)
        db.session.add(page)
        db.session.flush()
        if published:
            site.publish(page, None)
        db.session.commit()
        return page.id


def page_row(app, page_id: int) -> SitePage:
    with app.app_context():
        page = db.session.get(SitePage, page_id)
        db.session.expunge(page)
        return page


def actions(app) -> list[str]:
    with app.app_context():
        return list(db.session.scalars(db.select(AuditEvent.action).order_by(AuditEvent.id)))


@pytest.fixture
def contexts(app):
    seen: list[tuple[str, dict]] = []

    def record(sender, template, context, **extra):
        seen.append((template.name, context))

    template_rendered.connect(record, app)
    yield seen
    template_rendered.disconnect(record, app)


# ── Block validation (allow-list) ───────────────────────────────────────────
def test_valid_blocks_are_normalised_with_generated_ids():
    out = site.validate_blocks([
        {"type": "hero", "data": {"heading": "  Hi  ", "cta_label": "Shop", "cta_href": "/shop"}},
        {"type": "products", "data": {"limit": "6", "show_prices": "0"}},
        {"type": "text", "data": {"body": "a\r\nb\r\n\r\nc"}},
        {"type": "divider"},
    ])
    assert [b["type"] for b in out] == ["hero", "products", "text", "divider"]
    assert all(site.BLOCK_ID_RE.match(b["id"]) for b in out) and len({b["id"] for b in out}) == 4
    assert out[0]["data"]["heading"] == "Hi" and out[0]["data"]["align"] == "center"
    assert out[0]["data"]["subheading"] == "" and out[0]["data"]["secondary_href"] == ""
    assert out[1]["data"] == {"heading": "", "limit": 6, "show_prices": False}
    assert out[2]["data"]["body"] == "a\nb\n\nc"
    assert out[3]["data"] == {}
    again = site.validate_blocks(out)  # stable: ids are kept
    assert [b["id"] for b in again] == [b["id"] for b in out]


def test_unknown_types_fields_and_shapes_are_refused():
    assert errors_of([{"type": "html", "data": {"html": "<b>x</b>"}}]) == {"0.type": "error.site_unknown_type"}
    assert errors_of([{"type": "text", "data": {"body": "x", "style": "color:red"}}]) == \
        {"0.style": "error.site_unknown_field"}
    assert errors_of([{"type": "text", "data": {}, "css": "x"}]) == {"0.css": "error.site_unknown_field"}
    assert errors_of(["text"]) == {"0": "error.site_block_invalid"}
    assert errors_of([{"type": "text", "data": ["x"]}]) == {"0.data": "error.site_block_invalid"}
    assert errors_of([{"type": "text", "data": {"body": 5}}]) == {"0.body": "error.site_not_text"}
    assert errors_of([{"type": "text", "data": {"body": "a\x00b"}}]) == {"0.body": "error.site_control_chars"}
    assert errors_of({"blocks": []}) == {"blocks": "error.site_blocks_not_list"}
    assert errors_of([{"type": "features", "data": {"items": [{"title": "x", "color": "red"}]}}]) == \
        {"0.items.0.color": "error.site_unknown_field"}


@pytest.mark.parametrize("href", ["https://example.com/a?b=1", "/shop", "/p/about#faq", "/"])
def test_safe_links_pass(href):
    assert site.validate_blocks([{"type": "cta", "data": {"button_label": "Go", "button_href": href}}])


@pytest.mark.parametrize("href", ["javascript:alert(1)", "//evil.example/x", "http://example.com", "/\\evil.example",
                                  "https://user:pw@example.com/", "data:text/html,x", "/a b", "shop",
                                  "https://", "/" + "a" * 300, "JAVASCRIPT:alert(1)", "https://exa mple.com"])
def test_unsafe_links_are_refused(href):
    fields = errors_of([{"type": "cta", "data": {"button_label": "Go", "button_href": href}}])
    assert fields["0.button_href"] in ("error.site_invalid_link", "error.too_long")


def test_icons_limits_items_and_link_pairs():
    assert errors_of([{"type": "features", "data": {"items": [{"icon": "bi bi-x", "title": "a"}]}}]) == \
        {"0.items.0.icon": "error.site_invalid_icon"}
    assert errors_of([{"type": "features", "data": {"items": []}}]) == {"0.items": "error.site_items_count"}
    too_many = [{"title": f"t{i}"} for i in range(13)]
    assert errors_of([{"type": "features", "data": {"items": too_many}}]) == {"0.items": "error.site_items_count"}
    # an all-empty row (the editor's spare row) is dropped, not counted
    ok = site.validate_blocks([{"type": "steps", "data": {"items": [{"title": "One"}, {"title": "", "body": ""}]}}])
    assert ok[0]["data"]["items"] == [{"title": "One", "body": ""}]
    assert errors_of([{"type": "products", "data": {"limit": 0}}]) == {"0.limit": "error.too_small"}
    assert errors_of([{"type": "products", "data": {"limit": 49}}]) == {"0.limit": "error.too_large"}
    assert errors_of([{"type": "products", "data": {"limit": True}}]) == {"0.limit": "error.invalid_number"}
    assert errors_of([{"type": "hero", "data": {"align": "left"}}]) == {"0.align": "error.invalid_choice"}
    assert errors_of([{"type": "hero", "data": {"heading": "x" * 121}}]) == {"0.heading": "error.too_long"}
    assert errors_of([{"type": "hero", "data": {"cta_label": "Buy"}}]) == {"0.cta_href": "error.required"}
    assert errors_of([{"type": "cta", "data": {"button_href": "/shop"}}]) == {"0.button_label": "error.required"}


def test_ids_are_checked_and_unique():
    assert errors_of([{"type": "divider", "id": "x-1"}]) == {"0.id": "error.site_invalid_block_id"}
    assert errors_of([{"type": "divider", "id": "b-0000000a"}, {"type": "divider", "id": "b-0000000a"}]) == \
        {"1.id": "error.site_duplicate_block_id"}


def test_page_size_limits():
    assert errors_of([{"type": "divider"}] * 41) == {"blocks": "error.site_too_many_blocks"}
    assert len(site.validate_blocks([{"type": "divider"}] * 40)) == 40
    big = [{"type": "text", "data": {"body": "x" * 5000}} for _ in range(14)]
    assert errors_of(big) == {"blocks": "error.site_blocks_too_large"}


def test_markup_is_kept_as_plain_text():
    out = site.validate_blocks([{"type": "text", "data": {"heading": "<script>alert(1)</script>"}}])
    assert out[0]["data"]["heading"] == "<script>alert(1)</script>"  # stored as text, escaped on render


def test_block_type_metadata_matches_the_schema(app, admin):
    body = admin.get("/api/v1/site/block-types").get_json()
    assert [t["type"] for t in body["types"]] == list(site.BLOCK_TYPES)
    features = next(t for t in body["types"] if t["type"] == "features")
    items = next(f for f in features["fields"] if f["name"] == "items")
    assert items["min_items"] == 1 and items["max_items"] == 12
    assert [f["name"] for f in items["fields"]] == ["icon", "title", "body"]
    assert body["limits"] == {"max_blocks": 40, "max_json_bytes": 65536, "max_link_len": 300}
    assert body["presets"] == ["obsidian", "light", "ocean", "forest", "sunset"]


def test_default_data_of_every_type_is_valid(app):
    with app.test_request_context():
        blocks = [{"type": name, "data": site.default_data(name)} for name in site.BLOCK_TYPES]
        assert len(site.validate_blocks(blocks)) == len(site.BLOCK_TYPES)


# ── Model ───────────────────────────────────────────────────────────────────
def test_at_most_one_home_page_in_the_database(app):
    make_page(app, "home", "Home", is_home=True)
    with app.app_context(), pytest.raises(IntegrityError):
        db.session.add(SitePage(slug="other", title="Other", is_home=True, draft_blocks=[]))
        db.session.commit()


# ── Pages (CRUD engine) ─────────────────────────────────────────────────────
def test_operator_creates_a_page_and_reserved_slugs_are_refused(app, operator, viewer):
    resp = operator.post("/site/pages/new", data={"title": "About us", "slug": "about", "kind": "custom",
                                                  "show_in_nav": "1", "nav_order": "5"})
    assert resp.status_code == 302, resp.get_data(as_text=True)[:500]
    with app.app_context():
        page = db.session.scalar(db.select(SitePage).where(SitePage.slug == "about"))
        assert page.show_in_nav and page.nav_order == 5 and page.draft_blocks == [] and page.created_by
    assert "site_page.created" in actions(app)
    for slug in ("shop", "contact", "api", "d", "admin"):
        bad = operator.post("/site/pages/new", data={"title": "X", "slug": slug})
        assert bad.status_code == 422, slug
    assert operator.post("/site/pages/new", data={"title": "X", "slug": "Bad Slug"}).status_code == 422
    assert operator.post("/site/pages/new", data={"title": "X", "slug": "about"}).status_code == 422  # duplicate
    assert viewer.get("/site/pages/").status_code == 403
    assert viewer.get("/api/v1/site/pages").status_code == 403
    assert operator.get("/site/pages/").status_code == 200


def test_a_new_home_page_replaces_the_previous_one(app, admin):
    old = make_page(app, "home", "Home", is_home=True)
    old_before = page_row(app, old)
    assert admin.post("/site/pages/new", data={"title": "New home", "slug": "start", "is_home": "1"}).status_code == 302
    old_after = page_row(app, old)
    assert old_after.is_home is False and old_after.updated_at > old_before.updated_at and old_after.updated_by is not None
    with app.app_context():
        assert db.session.scalar(db.select(SitePage.slug).where(SitePage.is_home.is_(True))) == "start"
        event = db.session.scalar(db.select(AuditEvent).where(AuditEvent.target_type == "site_page",
                                                              AuditEvent.target_id == str(old),
                                                              AuditEvent.action == "site_page.updated"))
        assert event is not None and event.details["fields"] == ["is_home"]


def test_operator_cannot_change_or_delete_a_published_page(app, operator, admin):
    pid = make_page(app, published=True)
    resp = operator.post(f"/site/pages/{pid}/edit", data={"title": "Hacked", "slug": "about", "kind": "custom"})
    assert resp.status_code == 422 and page_row(app, pid).title == "About"
    resp = operator.post(f"/site/pages/{pid}/delete")
    assert resp.status_code == 302 and page_row(app, pid) is not None
    draft = make_page(app, "draft", "Draft")
    assert operator.post(f"/site/pages/{draft}/delete").status_code == 302
    with app.app_context():
        assert db.session.get(SitePage, draft) is None
    assert admin.post(f"/site/pages/{pid}/edit", data={"title": "Renamed", "slug": "about",
                                                        "kind": "custom"}).status_code == 302
    assert page_row(app, pid).title == "Renamed"


def test_page_detail_and_list_render(app, admin, contexts):
    pid = make_page(app)
    assert admin.get("/site/pages/").status_code == 200
    resp = admin.get(f"/site/pages/{pid}")
    assert resp.status_code == 200 and "/p/about" in resp.get_data(as_text=True)
    name, ctx = contexts[-1]
    assert name == "site/page_detail.html" and ctx["page_data"]["slug"] == "about" and ctx["can_publish"] is True


# ── Blocks API ──────────────────────────────────────────────────────────────
def test_blocks_api_saves_validates_and_audits(app, operator):
    pid = make_page(app)
    page = operator.get(f"/api/v1/site/pages/{pid}").get_json()
    assert set(page) == {"id", "slug", "title", "kind", "is_home", "show_in_nav", "nav_order", "seo_title",
                         "seo_description", "url", "published", "published_at", "has_unpublished_changes",
                         "block_count", "created_at", "updated_at", "draft_blocks", "published_blocks"}
    listed = operator.get("/api/v1/site/pages").get_json()
    assert listed["total"] == 1 and "draft_blocks" not in listed["items"][0]

    resp = operator.put(f"/api/v1/site/pages/{pid}/blocks",
                        json={"blocks": [{"type": "hero", "data": {"heading": "Welcome"}}],
                              "updated_at": page["updated_at"]})
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["blocks"][0]["data"]["heading"] == "Welcome" and site.BLOCK_ID_RE.match(body["blocks"][0]["id"])
    assert body["updated_at"] != page["updated_at"]
    assert "site_page.blocks_saved" in actions(app)

    bad = operator.put(f"/api/v1/site/pages/{pid}/blocks", json={"blocks": [{"type": "iframe"}]})
    assert bad.status_code == 400 and bad.get_json() == {"error": "validation", "fields": {"0.type": "error.site_unknown_type"}}
    assert operator.put(f"/api/v1/site/pages/{pid}/blocks", json=[]).status_code == 400

    stale = operator.put(f"/api/v1/site/pages/{pid}/blocks",
                         json={"blocks": [], "updated_at": page["updated_at"]})  # the version before the save
    assert stale.status_code == 409 and stale.get_json()["error"]["code"] == "site_stale_page"
    assert page_row(app, pid).draft_blocks[0]["data"]["heading"] == "Welcome"


def test_blocks_api_needs_login_csrf_and_permission(app, viewer):
    pid = make_page(app)
    anonymous = app.test_client()
    assert anonymous.put(f"/api/v1/site/pages/{pid}/blocks", json={"blocks": []}).status_code in (400, 401)
    no_csrf = viewer.client.put(f"/api/v1/site/pages/{pid}/blocks", json={"blocks": []})
    assert no_csrf.status_code == 400 and no_csrf.get_json()["error"]["code"] == "csrf_failed"
    assert viewer.put(f"/api/v1/site/pages/{pid}/blocks", json={"blocks": []}).status_code == 403


def test_publish_is_admin_only_copies_the_draft_and_is_audited(app, admin, operator):
    pid = make_page(app)
    assert operator.post(f"/api/v1/site/pages/{pid}/publish").status_code == 403
    assert operator.post(f"/site/pages/{pid}/publish").status_code == 403
    resp = admin.post(f"/api/v1/site/pages/{pid}/publish", json={})
    assert resp.status_code == 200 and resp.get_json()["published"] is True
    row = page_row(app, pid)
    assert row.published_blocks == row.draft_blocks and row.published_at is not None
    stale = admin.post(f"/api/v1/site/pages/{pid}/publish", json={"updated_at": "2020-01-01T00:00:00+00:00"})
    assert stale.status_code == 409
    assert admin.post(f"/api/v1/site/pages/{pid}/unpublish").status_code == 200
    assert page_row(app, pid).published_blocks is None
    assert admin.post(f"/api/v1/site/pages/{pid}/unpublish").status_code == 409
    empty = make_page(app, "empty", "Empty", blocks=[])
    assert admin.post(f"/api/v1/site/pages/{empty}/publish").get_json()["error"]["code"] == "site_nothing_to_publish"
    assert {"site_page.published", "site_page.unpublished"} <= set(actions(app))


def test_publish_form_with_a_stale_version_does_not_publish(app, admin):
    pid = make_page(app)
    resp = admin.post(f"/site/pages/{pid}/publish", data={"updated_at": "2020-01-01T00:00:00+00:00"})
    assert resp.status_code == 302 and page_row(app, pid).published_at is None
    version = page_row(app, pid).updated_at.isoformat()
    assert admin.post(f"/site/pages/{pid}/publish", data={"updated_at": version}).status_code == 302
    assert page_row(app, pid).published_at is not None


# ── No-JS builder ───────────────────────────────────────────────────────────
def test_builder_page_context(app, operator, contexts):
    pid = make_page(app)
    resp = operator.get(f"/site/pages/{pid}/builder")
    assert resp.status_code == 200
    name, ctx = next((n, c) for n, c in contexts if n == "site/builder.html")
    assert {"page", "blocks", "block_types", "site_theme", "presets"} <= set(ctx)
    assert ctx["site_theme"] == "obsidian" and ctx["blocks"][0]["type"] == "text" and ctx["can_publish"] is False


def test_builder_fallback_actions(app, operator):
    pid = make_page(app)

    def post(**data):
        data.setdefault("updated_at", page_row(app, pid).updated_at.isoformat())
        return operator.post(f"/site/pages/{pid}/builder", data=data)

    assert post(action="add", type="faq").status_code == 302
    blocks = page_row(app, pid).draft_blocks
    assert [b["type"] for b in blocks] == ["text", "faq"] and len(blocks[1]["data"]["items"]) == 1
    faq_id, text_id = blocks[1]["id"], blocks[0]["id"]

    resp = post(action="update", block_id=faq_id, **{"data-heading": "Questions", "data-items-0-q": "Why?",
                                                       "data-items-0-a": "Because.", "data-items-1-q": "",
                                                       "data-items-1-a": ""})
    assert resp.status_code == 302
    faq = page_row(app, pid).draft_blocks[1]
    assert faq["data"] == {"heading": "Questions", "items": [{"q": "Why?", "a": "Because."}]}

    assert post(action="move_up", block_id=faq_id).status_code == 302
    assert [b["id"] for b in page_row(app, pid).draft_blocks] == [faq_id, text_id]
    assert post(action="move_down", block_id=faq_id).status_code == 302
    assert [b["id"] for b in page_row(app, pid).draft_blocks] == [text_id, faq_id]

    bad = post(action="update", block_id=text_id, **{"data-heading": "x" * 200, "data-body": "ok"})
    assert bad.status_code == 422 and "x" * 200 in bad.get_data(as_text=True)  # the attempt is shown again
    assert page_row(app, pid).draft_blocks[0]["data"]["heading"] == ""

    stale = post(action="delete", block_id=text_id, updated_at="2020-01-01T00:00:00+00:00")
    assert stale.status_code == 302 and len(page_row(app, pid).draft_blocks) == 2
    assert post(action="delete", block_id=text_id).status_code == 302
    assert [b["id"] for b in page_row(app, pid).draft_blocks] == [faq_id]
    assert post(action="add", type="script").status_code == 422
    assert post(action="explode").status_code == 400


def test_preview_renders_the_draft_inside_the_panel(app, operator):
    pid = make_page(app, blocks=[{"type": "hero", "data": {"heading": "Draft heading <b>x</b>"}}])
    resp = operator.get(f"/site/pages/{pid}/preview")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200 and "Draft heading &lt;b&gt;x&lt;/b&gt;" in html
    assert resp.headers["X-Frame-Options"] == "DENY" and resp.headers["Cache-Control"] == "no-store"
    assert 'content="noindex, nofollow"' in html


# ── Theme ───────────────────────────────────────────────────────────────────
def test_theme_is_saved_by_admin_only(app, admin, operator):
    assert operator.get("/site/theme").status_code == 200
    assert operator.post("/site/theme", data={"site.theme": "ocean"}).status_code == 403
    resp = admin.post("/site/theme", data={"site.theme": "ocean", "site.brand_name": "Night Market",
                                           "site.footer_text": "Since 2026"})
    assert resp.status_code == 302
    with app.app_context():
        assert db.session.get(AppSetting, "site.theme").value == "ocean"
        assert db.session.get(AppSetting, "site.brand_name").value == "Night Market"
    assert admin.post("/site/theme", data={"site.theme": "neon"}).status_code == 422
    assert "settings.updated" in actions(app)


# ── Starter templates ───────────────────────────────────────────────────────
def test_starter_templates_create_drafts_only_on_an_empty_site(app):
    with app.test_request_context():
        pages = site.apply_starter("landing", None)
        db.session.commit()
        home, about = pages
        assert home.is_home and home.published_at is None and about.slug == "about" and about.show_in_nav
        assert [b["type"] for b in home.draft_blocks] == ["hero", "features", "products", "steps", "faq", "cta"]
        assert [b["type"] for b in about.draft_blocks] == ["text", "contact"]
        with pytest.raises(site.SiteError, match="site_pages_exist"):
            site.apply_starter("minimal", None)
        with pytest.raises(site.SiteError, match="site_unknown_template"):
            site.apply_starter("fancy", None)
    for name in ("shop_only", "minimal"):
        with app.test_request_context():
            assert all(site.validate_blocks(p["blocks"]) for p in site.starter_pages(name))


# ── Shop rendering (HUB_ROLE=shop) ──────────────────────────────────────────
def test_root_falls_back_to_the_catalogue_until_a_home_page_is_published(app, shop):  # noqa: F811
    resp = shop.get("/")
    assert resp.status_code == 200 and resp.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert resp.headers["Cache-Control"] == "no-cache"
    make_page(app, "home", "Home", is_home=True, blocks=[{"type": "hero", "data": {"heading": "Unpublished"}}])
    assert "Unpublished" not in shop.get("/").get_data(as_text=True)


def test_published_home_page_is_indexable_and_escaped(app, shop):  # noqa: F811
    product = make_product(app, kind="action_only", name="Listed product")
    update_product(app, product, shop_visible=True)
    make_page(app, "home", "Home", is_home=True, published=True, seo_title="Night Market",
              seo_description="Digital goods", blocks=[
                  {"type": "hero", "data": {"heading": "<script>alert(1)</script>", "cta_label": "Buy",
                                            "cta_href": "https://example.com/offer"}},
                  {"type": "products", "data": {"heading": "Our goods", "limit": 3}},
                  {"type": "faq", "data": {"items": [{"q": "Q1", "a": "First.\n\nSecond."}]}}])
    resp = shop.get("/")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "X-Robots-Tag" not in resp.headers and resp.headers["Cache-Control"] == "public, max-age=60"
    assert "Cookie" in resp.headers["Vary"]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html and "<script>alert(1)" not in html
    assert "<title>Night Market" in html and '<meta name="description" content="Digital goods">' in html
    assert '<meta name="robots" content="index, follow">' in html
    assert 'href="https://example.com/offer" rel="noopener noreferrer nofollow"' in html
    assert "Listed product" in html and "<p class=\"preserve-lines\">Second.</p>" in html
    assert "site-theme-obsidian" in html


def test_shop_catalogue_pages_and_navigation(app, shop):  # noqa: F811
    make_page(app, "home", "Home", is_home=True, published=True)
    make_page(app, "about", "About", published=True, show_in_nav=True, nav_order=2)
    make_page(app, "faq", "FAQ page", published=True, show_in_nav=True, nav_order=1)
    make_page(app, "hidden", "Draft only", show_in_nav=True)

    catalogue = shop.get("/shop")
    assert catalogue.status_code == 200 and "X-Robots-Tag" not in catalogue.headers
    html = catalogue.get_data(as_text=True)
    assert html.index('href="/p/faq"') < html.index('href="/p/about"') and "Draft only" not in html

    about = shop.get("/p/about")
    assert about.status_code == 200 and 'aria-current="page"' in about.get_data(as_text=True)
    assert shop.get("/p/hidden").status_code == 404
    assert shop.get("/p/missing").status_code == 404
    assert shop.get("/p/Bad_Slug").status_code == 404
    home = shop.get("/p/home")
    assert home.status_code == 302 and home.headers["Location"].endswith("/")

    contact = shop.get("/contact")
    assert contact.headers["X-Robots-Tag"] == "noindex, nofollow" and contact.headers["Cache-Control"] == "no-cache"
    missing = shop.get("/p/missing")
    assert missing.headers["X-Robots-Tag"] == "noindex, nofollow"
    buyer = shop.get("/d/" + "x" * 30)
    assert buyer.headers["Cache-Control"] == "no-store" and buyer.headers["X-Robots-Tag"] == "noindex, nofollow"


def test_unpublished_changes_stay_invisible_until_republished(app, shop, admin):  # noqa: F811
    pid = make_page(app, published=True, blocks=[{"type": "text", "data": {"body": "Version one"}}])
    resp = admin.put(f"/api/v1/site/pages/{pid}/blocks", json={"blocks": [{"type": "text", "data": {"body": "Version two"}}]})
    assert resp.status_code == 200
    assert "Version one" in shop.get("/p/about").get_data(as_text=True)
    assert admin.post(f"/api/v1/site/pages/{pid}/publish").status_code == 200
    assert "Version two" in shop.get("/p/about").get_data(as_text=True)


def test_contact_block_and_theme_on_the_shop(app, shop):  # noqa: F811
    with app.app_context():
        db.session.merge(AppSetting(key="shop.contact_links", value="Telegram | @shop_support\nBad | javascript:x"))
        db.session.merge(AppSetting(key="site.theme", value="forest"))
        db.session.merge(AppSetting(key="site.footer_text", value="Footer <i>text</i>"))
        db.session.commit()
    make_page(app, published=True, blocks=[{"type": "contact", "data": {"heading": "Write to us"}}])
    html = shop.get("/p/about").get_data(as_text=True)
    assert 'href="https://t.me/shop_support"' in html and 'href="javascript' not in html
    assert "site-theme-forest" in html and "Footer &lt;i&gt;text&lt;/i&gt;" in html


@pytest.mark.parametrize("path", ["/site/pages/", "/site/pages/1/builder", "/site/pages/1/preview", "/site/theme",
                                  "/onboarding/", "/onboarding/shop", "/api/v1/site/pages",
                                  "/api/v1/site/block-types", "/api/v1/onboarding"])
def test_shop_process_has_no_site_builder_or_onboarding(shop, path):  # noqa: F811
    assert shop.get(path).status_code == 404


def test_shop_process_refuses_builder_writes(shop):  # noqa: F811
    assert shop.post("/site/pages/1/publish").status_code in (404, 405)
    assert shop.put("/api/v1/site/pages/1/blocks", data=json.dumps({"blocks": []}),
                    content_type="application/json").status_code in (404, 405)


def test_render_drops_an_unsafe_link_stored_outside_the_app(app, shop):  # noqa: F811
    pid = make_page(app, published=True, blocks=[{"type": "cta", "data": {"button_label": "Go", "button_href": "/shop"}}])
    with app.app_context():
        page = db.session.get(SitePage, pid)
        page.published_blocks = [{**page.published_blocks[0], "data": {"button_label": "Go",
                                                                        "button_href": "javascript:alert(1)"}}]
        db.session.commit()
    html = shop.get("/p/about").get_data(as_text=True)
    assert "javascript:" not in html and "Go</a>" not in html
