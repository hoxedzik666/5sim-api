"""Jobs in plain language (stage 5): list descriptions and filters, detail summary and error advice."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import event

from app.common.i18n import catalog
from app.extensions import db
from app.jobs import core
from app.models import Integration, Job
from app.services import job_summary
from tests.test_delivery import make_product


def add_job(app, type_: str, *, status: str = "succeeded", params: dict | None = None, result: dict | None = None,
            error: str = "") -> int:
    with app.app_context():
        job = Job(type=type_, status=status, params=params or {}, result=result or {}, error=error,
                  attempts=1, max_attempts=3, timeout_s=60, queued_at=core.now())
        if status in ("succeeded", "failed"):
            job.started_at = core.now() - timedelta(seconds=2)
            job.finished_at = core.now()
        db.session.add(job)
        db.session.commit()
        return job.id


# ── Registry completeness ───────────────────────────────────────────────────
def test_every_handler_has_a_group_a_description_and_labels_in_both_languages(app):
    for job_type in core.HANDLERS:
        if job_type.startswith("test."):
            continue
        assert any(job_type in types for types in job_summary.GROUPS.values()), job_type
        with app.app_context():
            described = job_summary.describe_many([Job(id=1, type=job_type, params={})])[1]
        assert described is not None, job_type
        for lang in ("en", "pl"):
            assert f"jobdesc.{described.key}" in catalog(lang), (lang, job_type)
    for lang in ("en", "pl"):
        keys = catalog(lang)
        for family in {job_summary.error_family(f) for f in job_summary.ERROR_FAMILIES} | {"generic"}:
            assert f"joberr.{family}" in keys, (lang, family)
        for group in job_summary.GROUPS:
            assert f"jobgroup.{group}" in keys


def test_error_family_matches_stored_errors():
    assert job_summary.error_family("PermanentJobError: missing_secret: add the token") == "missing_secret"
    assert job_summary.error_family("PermanentJobError: blocked_destination") == "blocked_destination"
    assert job_summary.error_family("queue_unavailable") == "queue_unavailable"
    assert job_summary.error_family("ReadTimeout: HTTPSConnectionPool(...)") == "timeout"
    assert job_summary.error_family("PermanentJobError: integration_not_found") == "integration_not_found"
    assert job_summary.error_family("ValueError: something new") is None
    assert job_summary.error_family("") is None and job_summary.error_family(None) is None


def test_phone_numbers_are_reduced_to_the_last_four_digits(app):
    with app.app_context():
        job = Job(id=7, type="tg_manual_login", params={"product_id": 999, "phone": "+48 600 123 456"},
                  result={"phone": "+48600123456"})
        described = job_summary.describe_many([job])[7]
        assert described is not None and described.values["tail"] == "3456"
        assert job_summary.summarize(job) == [("phone_tail", "••3456")]


# ── List ────────────────────────────────────────────────────────────────────
def test_list_describes_jobs_with_names_and_hides_system_jobs(app, admin):
    pid = make_product(app, name="Konto PL")
    with app.app_context():
        integration = Integration(name="Shop webhook", provider="generic_rest", auth_type="none",
                                  base_url="https://shop.example.com")
        db.session.add(integration)
        db.session.commit()
        iid = integration.id
    add_job(app, "tg_generator", params={"product_id": pid, "phone": "+48600111222", "order_id": 5})
    add_job(app, "integration.test", params={"integration_id": iid})
    add_job(app, "links.expire", result={"expired": 2})
    add_job(app, "stock.purge")

    html = admin.get("/jobs/").get_data(as_text=True)
    assert "Konto PL" in html and "Shop webhook" in html and "1222" in html
    assert "+48600111222" not in html  # the list shows the tail only
    assert "Expiring overdue links" not in html and "Wygaszanie" not in html
    assert "(2)" in html or " 2 " in html  # the hidden-system note counts them

    shown = admin.get("/jobs/?system=1").get_data(as_text=True)
    assert "Expiring overdue links" in shown or "Wygaszanie przeterminowanych linków" in shown

    system = admin.get("/jobs/?group=system").get_data(as_text=True)
    assert ("Expiring overdue links" in system or "Wygaszanie" in system) and "Konto PL" not in system

    telegram = admin.get("/jobs/?group=telegram").get_data(as_text=True)
    assert "Konto PL" in telegram and "Shop webhook" not in telegram



def test_hidden_system_note_counts_with_the_same_filters(app, admin):
    import re

    add_job(app, "links.expire", status="failed")
    add_job(app, "stock.purge")
    add_job(app, "stock.purge")

    def hidden(query: str) -> int | None:
        html = admin.get("/jobs/" + query).get_data(as_text=True)
        match = re.search(r"(\d+) system jobs|systemowe \((\d+)\)", html)
        return int(match.group(1) or match.group(2)) if match else None

    assert hidden("") == 3
    assert hidden("?status=failed") == 1  # the status filter applies to the hidden count too
    assert hidden("?status=queued") is None  # nothing hidden: no note
    assert hidden("?type=stock.purge") is None  # an explicit system type shows them, so no note
    assert hidden("?group=telegram") is None  # another group has no system jobs

def test_dashboard_type_link_still_filters_and_the_api_hides_nothing(app, admin):
    add_job(app, "delivery.action", status="failed", params={"link_id": 1, "action_id": 1})
    add_job(app, "integration.test", status="failed", params={"integration_id": 1})
    add_job(app, "links.expire")
    html = admin.get("/jobs/?type=delivery.action&status=failed").get_data(as_text=True)
    assert html.count('href="/jobs/') >= 2  # the delivery.action row (id + description link)
    assert "Connection test" not in html and "Test połączenia" not in html
    api = admin.get("/api/v1/jobs").get_json()
    assert api["total"] == 3  # the JSON API keeps listing system jobs


def test_list_descriptions_use_a_fixed_number_of_queries(app):
    pids = [make_product(app, name=f"P{i}") for i in range(3)]
    with app.app_context():
        few = [Job(id=1, type="tg_import_session", params={"product_id": pids[0]})]
        many = [Job(id=i, type="tg_import_session", params={"product_id": pids[i % 3]}) for i in range(1, 30)]
        counts = []
        for jobs in (few, many):
            statements: list[str] = []
            listener = lambda *args, sink=statements: sink.append(args[2])  # noqa: E731
            event.listen(db.engine, "before_cursor_execute", listener)
            try:
                job_summary.describe_many(jobs)
            finally:
                event.remove(db.engine, "before_cursor_execute", listener)
            counts.append(len(statements))
    assert counts[0] == counts[1] <= 4


def test_advanced_run_form_is_collapsed(app, admin):
    html = admin.get("/jobs/").get_data(as_text=True)
    start = html.index('<details class="advanced">')
    assert html.index('action="/jobs/run"') > start


# ── Detail ──────────────────────────────────────────────────────────────────
def test_detail_shows_a_summary_and_keeps_json_collapsed(app, admin):
    jid = add_job(app, "maintenance.prune", result={"jobs": 12, "alerts": 3})
    html = admin.get(f"/jobs/{jid}").get_data(as_text=True)
    assert ("Jobs removed" in html or "Usunięte zadania" in html) and ">12<" in html
    details = html.index('<details class="advanced">')
    assert html.index('<pre class="json">') > details
    assert "Removing old jobs and alerts" in html or "Usuwanie starych zadań i alertów" in html


def test_detail_explains_a_known_error_and_falls_back_for_an_unknown_one(app, admin):
    known = add_job(app, "integration.test", status="failed",
                    error="PermanentJobError: missing_secret: add the token or signing secret to this integration")
    html = admin.get(f"/jobs/{known}").get_data(as_text=True)
    advice = {catalog("en")["joberr.missing_secret"], catalog("pl")["joberr.missing_secret"]}
    assert any(text in html for text in advice)
    unknown = add_job(app, "integration.test", status="failed", error="ValueError: brand new failure")
    html = admin.get(f"/jobs/{unknown}").get_data(as_text=True)
    generic = {catalog("en")["joberr.generic"], catalog("pl")["joberr.generic"]}
    assert any(text in html for text in generic) and "brand new failure" in html


def test_detail_of_an_unknown_type_lists_scalar_result_keys(app, admin):
    jid = add_job(app, "retired.kind", result={"count": 4, "nested": {"secret": "x"}})
    html = admin.get(f"/jobs/{jid}").get_data(as_text=True)
    assert ">count<" in html and ">4<" in html
    # nested values stay in the collapsed technical JSON only
    summary_part = html[:html.index('<details class="advanced">')]
    assert "nested" not in summary_part
    assert "nested" in html[html.index('<details class="advanced">'):]
