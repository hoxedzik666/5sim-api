"""`python -m panels.waf_panel.cli <command>`

    create-owner --email <e-mail>       first owner (password via getpass, TOTP in the browser)
    reset-totp --email <e-mail>         lost authenticator
    import-config --apps <apps.json> [--rules <ruleset.json>]
                                        store a first config version from repository files (draft;
                                        publish it in the panel: owner + step-up)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import sqlalchemy as sa

from panels.common import audit, cli
from panels.common.extensions import db
from panels.waf_panel.app import create_app
from panels.waf_panel.classify import classify
from panels.waf_panel.configdoc import default_doc, normalized, validate_doc
from panels.waf_panel.models import ConfigVersion


def import_config(apps_path: Path, rules_path: Path | None) -> int:
    app = create_app()
    with app.app_context():
        latest = db.session.scalar(sa.select(ConfigVersion).order_by(ConfigVersion.id.desc()).limit(1))
        base = normalized(latest.doc()) if latest else default_doc()
        doc = dict(base)
        doc["apps"] = json.loads(apps_path.read_text(encoding="utf-8"))
        if rules_path is not None:
            doc["rules"] = json.loads(rules_path.read_text(encoding="utf-8"))
        doc = normalized(doc)
        errors = validate_doc(doc)
        if errors:
            for err in errors[:20]:
                print(f"invalid: {err}", file=sys.stderr)
            return 1
        cls = classify(base if latest else None, doc)
        if not cls.changed:
            print("no changes")
            return 0
        version = ConfigVersion(created_by_label="cli", parent_id=latest.id if latest else None, comment="import-config",
                                apps=doc["apps"], rules=doc["rules"], settings=doc["settings"],
                                weakening=cls.weakening, changes=cls.as_list())
        db.session.add(version)
        db.session.flush()
        audit.record("config.imported", f"config_version:{version.id}", None,
                     {"apps": len(doc["apps"]["apps"]), "rules": rules_path is not None}, actor_label="cli")
        db.session.commit()
        print(f"config version {version.id} stored as a draft; publish it on the Config page")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] == "import-config":
        parser = argparse.ArgumentParser(prog="python -m panels.waf_panel.cli import-config")
        parser.add_argument("--apps", required=True, type=Path)
        parser.add_argument("--rules", type=Path)
        ns = parser.parse_args(args[1:])
        return import_config(ns.apps, ns.rules)
    return cli.main(create_app, "python -m panels.waf_panel.cli", args)


if __name__ == "__main__":
    sys.exit(main())
