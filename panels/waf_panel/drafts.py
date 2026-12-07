"""Config editing: every change inserts a new `config_versions` row; publishing inserts a
`publish_requests` row that the publisher signs.

Authorisation (INFRA_V2 7.1, contract section 7):
- a change classified as weakening needs the owner role and a fresh step-up, both when it is saved
  as a draft and when a weakening diff (draft vs published) is published;
- "save and publish" uses one step-up for both;
- tightening and neutral changes may be made and published by an operator;
- `always_stepup` actions (rule promotion, allowlisting) need owner + step-up whatever the diff.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from flask_login import current_user

from panels.common import audit
from panels.common.auth import consume_stepup
from panels.common.extensions import db
from panels.waf_panel.classify import Classification, classify
from panels.waf_panel.configdoc import default_doc, normalized, validate_doc
from panels.waf_panel.models import ConfigVersion, PublishedSnapshot, PublishRequest


class DraftError(Exception):
    def __init__(self, key: str, details: list[str] | None = None) -> None:
        super().__init__(key)
        self.key = key
        self.details = details or []


@dataclass
class DraftResult:
    version: Any
    classification: Classification
    publish_request: Any = None
    stepup_used: bool = False
    notes: list[str] = field(default_factory=list)


def latest_version() -> Any:
    return db.session.scalar(sa.select(ConfigVersion).order_by(ConfigVersion.id.desc()).limit(1))


def last_snapshot() -> Any:
    return db.session.scalar(sa.select(PublishedSnapshot).order_by(PublishedSnapshot.serial.desc()).limit(1))


def published_version() -> Any:
    snap = last_snapshot()
    return db.session.get(ConfigVersion, snap.config_version_id) if snap else None


def current_doc() -> dict[str, Any]:
    row = latest_version()
    return normalized(row.doc()) if row else default_doc()


def pending_request() -> Any:
    return db.session.scalar(
        sa.select(PublishRequest).where(PublishRequest.status == "pending").order_by(PublishRequest.id.desc()).limit(1)
    )


def _authorise(weakening: bool, always: bool, purpose: str, code: str | None) -> bool:
    if not (weakening or always):
        return False
    if not current_user.has_role("owner"):
        raise DraftError("stepup.owner_required")
    if not consume_stepup(purpose, code):
        raise DraftError("stepup.required")
    return True


def _summary(cls: Classification) -> tuple[dict[str, Any], dict[str, Any]]:
    before = {c.path: c.old for c in cls.changes}
    after = {c.path: c.new for c in cls.changes}
    return before, after


def _insert_request(version: Any, base: Any, cls: Classification, stepup: bool) -> Any:
    req = PublishRequest(
        requested_by_id=current_user.id, requested_by_label=current_user.email, config_version_id=version.id,
        base_version_id=base.id if base else None, weakening=cls.weakening, stepup=stepup, changes=cls.as_list(),
    )
    db.session.add(req)
    db.session.flush()
    audit.record("config.publish_requested", f"publish_request:{req.id}",
                 {"published_version": base.id if base else None},
                 {"config_version": version.id, "weakening": cls.weakening, "stepup": stepup,
                  "changes": [f"{c.kind}:{c.path}" for c in cls.changes]})
    return req


def propose(mutate: Callable[[dict[str, Any]], None], action: str, *, comment: str = "", publish: bool = False,
            always_stepup: bool = False, stepup_code: str | None = None) -> DraftResult:
    """Apply `mutate` to a copy of the newest document and store it as a new version (caller commits).

    Raises DraftError (i18n key) when the change is invalid, empty or not authorised; nothing is
    written in that case.
    """
    base_row = latest_version()
    base_doc = normalized(base_row.doc()) if base_row else default_doc()
    new_doc = copy.deepcopy(base_doc)
    mutate(new_doc)
    new_doc = normalized(new_doc)
    errors = validate_doc(new_doc)
    if errors:
        raise DraftError("config.error.invalid", errors[:10])
    cls = classify(base_doc if base_row else None, new_doc)
    if not cls.changed:
        raise DraftError("config.no_changes")
    published = published_version()
    pub_cls = classify(normalized(published.doc()) if published else None, new_doc) if publish else None
    weak = cls.weakening or bool(pub_cls and pub_cls.weakening)
    stepup = _authorise(weak, always_stepup, action, stepup_code)
    version = ConfigVersion(
        created_by_id=current_user.id, created_by_label=current_user.email, parent_id=base_row.id if base_row else None,
        comment=comment[:200], apps=new_doc["apps"], rules=new_doc["rules"], settings=new_doc["settings"],
        weakening=cls.weakening, changes=cls.as_list(),
    )
    db.session.add(version)
    db.session.flush()
    before, after = _summary(cls)
    audit.record(action, f"config_version:{version.id}", before, {**after, "_weakening": cls.weakening, "_stepup": stepup})
    result = DraftResult(version=version, classification=cls, stepup_used=stepup)
    if publish and pub_cls is not None:
        result.publish_request = _insert_request(version, published, pub_cls, stepup)
    return result


def preview_publish() -> tuple[Any, Any, Classification | None]:
    """(latest version, published version, classification of publishing latest) for the Config page."""
    latest, published = latest_version(), published_version()
    if latest is None:
        return None, published, None
    if published is not None and published.id == latest.id:
        return latest, published, Classification(())
    return latest, published, classify(normalized(published.doc()) if published else None, normalized(latest.doc()))


def request_publish(stepup_code: str | None) -> Any:
    latest, published, cls = preview_publish()
    if latest is None or cls is None:
        raise DraftError("config.nothing_to_publish")
    if published is not None and published.id == latest.id:
        raise DraftError("config.nothing_to_publish")
    pending = pending_request()
    if pending is not None and pending.config_version_id == latest.id:
        raise DraftError("config.already_pending")
    stepup = _authorise(cls.weakening, False, "config.publish", stepup_code)
    return _insert_request(latest, published, cls, stepup)
