from sqlalchemy import or_

from app.common.crud import Column, CrudSpec, Filter, FormField, ensure_exists, iso, register
from app.common.validation import F
from app.extensions import db
from app.models import Integration, Monitor, Project, Resource, Runbook, User
from app.modules import api, options, ui


def _search(query, model, args, *cols):
    if args.get("q"):
        term = f"%{args['q'][:80]}%"
        query = query.where(or_(*[c.ilike(term) for c in cols]))
    if args.get("tag"):
        query = query.where(model.tags.any(args["tag"].lower()))
    return query


# ── Projects ─────────────────────────────────────────────────────────────────
def _project_save(obj, data, is_new):
    ensure_exists(User, data.get("owner_id"), "owner_id")


def project_json(p: Project) -> dict:
    return {"id": p.id, "name": p.name, "slug": p.slug, "description": p.description, "status": p.status,
            "tags": list(p.tags or []), "owner_id": p.owner_id, "created_at": iso(p.created_at),
            "updated_at": iso(p.updated_at)}


def _project_filters(query, args):
    query = _search(query, Project, args, Project.name, Project.slug, Project.description)
    if args.get("status"):
        query = query.where(Project.status == args["status"])
    return query


def _project_detail(p: Project) -> dict:
    return {
        "resources": db.session.scalars(db.select(Resource).where(Resource.project_id == p.id).order_by(Resource.name)).all(),
        "integrations": db.session.scalars(db.select(Integration).where(Integration.project_id == p.id).order_by(Integration.name)).all(),
        "runbooks": db.session.scalars(db.select(Runbook).where(Runbook.project_id == p.id).order_by(Runbook.title)).all(),
        "monitors": db.session.scalars(db.select(Monitor).where(Monitor.project_id == p.id).order_by(Monitor.name)).all(),
    }


projects_spec = CrudSpec(
    name="projects", model=Project, write_perm="projects.write",
    schema={
        "name": F("str", required=True, max_len=120),
        "slug": F("slug", required=True),
        "description": F("text", max_len=4000, default=""),
        "status": F("str", choices=options.STATUSES, default="active"),
        "tags": F("tags"),
        "owner_id": F("id"),
    },
    form=[FormField("name"), FormField("slug", help=True), FormField("description", "textarea"),
          FormField("status", "select", options.enum(options.STATUSES, "status"), translate_options=True),
          FormField("tags", "tags", help=True), FormField("owner_id", "select", options.users)],
    columns=[Column("name", "link"), Column("slug"), Column("status", "status"), Column("tags", "tags"),
             Column("updated_at", "datetime")],
    filters=[Filter("q"), Filter("status", options.enum(options.STATUSES, "status"), True), Filter("tag")],
    apply_filters=_project_filters, order_by=Project.name, serialize=project_json, before_save=_project_save,
    detail_template="catalog/project_detail.html", detail_context=_project_detail,
)

# ── Resources ────────────────────────────────────────────────────────────────
def _resource_save(obj, data, is_new):
    ensure_exists(Project, data.get("project_id"), "project_id")
    ensure_exists(User, data.get("owner_id"), "owner_id")


def resource_json(r: Resource) -> dict:
    return {"id": r.id, "project_id": r.project_id, "kind": r.kind, "name": r.name, "environment": r.environment,
            "status": r.status, "url": r.url, "tags": list(r.tags or []), "notes": r.notes,
            "attributes": r.attributes or {}, "owner_id": r.owner_id, "created_at": iso(r.created_at),
            "updated_at": iso(r.updated_at)}


def _resource_filters(query, args):
    query = _search(query, Resource, args, Resource.name, Resource.url, Resource.notes)
    for key, col in (("kind", Resource.kind), ("environment", Resource.environment), ("status", Resource.status)):
        if args.get(key):
            query = query.where(col == args[key])
    if args.get("project_id", "").isdigit():
        query = query.where(Resource.project_id == int(args["project_id"]))
    return query


resources_spec = CrudSpec(
    name="resources", model=Resource, write_perm="resources.write",
    schema={
        "name": F("str", required=True, max_len=160),
        "kind": F("str", required=True, choices=options.RESOURCE_KINDS),
        "project_id": F("id"),
        "environment": F("str", choices=options.ENVIRONMENTS, default="production"),
        "status": F("str", choices=options.STATUSES, default="active"),
        "url": F("url", default=""),
        "tags": F("tags"),
        "notes": F("text", max_len=8000, default=""),
        "owner_id": F("id"),
    },
    form=[FormField("name"), FormField("kind", "select", options.enum(options.RESOURCE_KINDS, "kind"), translate_options=True),
          FormField("project_id", "select", options.projects),
          FormField("environment", "select", options.enum(options.ENVIRONMENTS, "env"), translate_options=True),
          FormField("status", "select", options.enum(options.STATUSES, "status"), translate_options=True),
          FormField("url", "url"), FormField("tags", "tags", help=True), FormField("owner_id", "select", options.users),
          FormField("notes", "textarea", help=True)],
    columns=[Column("name", "link"), Column("kind", "enum:kind"), Column("project", "ref"),
             Column("environment", "enum:env"), Column("status", "status"), Column("tags", "tags")],
    filters=[Filter("q"), Filter("kind", options.enum(options.RESOURCE_KINDS, "kind"), True),
             Filter("project_id", options.projects),
             Filter("environment", options.enum(options.ENVIRONMENTS, "env"), True),
             Filter("status", options.enum(options.STATUSES, "status"), True), Filter("tag")],
    apply_filters=_resource_filters, order_by=Resource.name, serialize=resource_json, before_save=_resource_save,
    detail_template="catalog/resource_detail.html",
    detail_context=lambda r: {"runbooks": db.session.scalars(db.select(Runbook).where(Runbook.resource_id == r.id)).all()},
)

# ── Runbooks ─────────────────────────────────────────────────────────────────
def _runbook_save(obj, data, is_new):
    ensure_exists(Project, data.get("project_id"), "project_id")
    ensure_exists(Resource, data.get("resource_id"), "resource_id")


def runbook_json(r: Runbook) -> dict:
    return {"id": r.id, "title": r.title, "body": r.body, "project_id": r.project_id, "resource_id": r.resource_id,
            "tags": list(r.tags or []), "created_at": iso(r.created_at), "updated_at": iso(r.updated_at)}


def _runbook_filters(query, args):
    query = _search(query, Runbook, args, Runbook.title, Runbook.body)
    if args.get("project_id", "").isdigit():
        query = query.where(Runbook.project_id == int(args["project_id"]))
    return query


runbooks_spec = CrudSpec(
    name="runbooks", model=Runbook, write_perm="runbooks.write",
    schema={
        "title": F("str", required=True, max_len=200),
        "body": F("text", max_len=50000, default=""),
        "project_id": F("id"),
        "resource_id": F("id"),
        "tags": F("tags"),
    },
    form=[FormField("title"), FormField("project_id", "select", options.projects),
          FormField("resource_id", "select", options.resources), FormField("tags", "tags", help=True),
          FormField("body", "textarea", help=True)],
    columns=[Column("title", "link"), Column("project", "ref"), Column("tags", "tags"), Column("updated_at", "datetime")],
    filters=[Filter("q"), Filter("project_id", options.projects), Filter("tag")],
    apply_filters=_runbook_filters, order_by=Runbook.title, serialize=runbook_json, before_save=_runbook_save,
    detail_template="catalog/runbook_detail.html",
)

for _spec in (projects_spec, resources_spec, runbooks_spec):
    register(ui, api, _spec)
