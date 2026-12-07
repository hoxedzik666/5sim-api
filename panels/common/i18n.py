"""`t("key")` with catalogues in panels/i18n/{pl,en}.json (Polish default, same keys in both)."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from flask import g, has_request_context, request
from markupsafe import Markup, escape

LANGS = ("pl", "en")
DEFAULT_LANG = "pl"
I18N_DIR = Path(__file__).resolve().parent.parent / "i18n"


@cache
def catalog(lang: str) -> dict[str, str]:
    with open(I18N_DIR / f"{lang}.json", encoding="utf-8") as fh:
        return json.load(fh)


def current_lang() -> str:
    if not has_request_context():
        return DEFAULT_LANG
    if "lang" not in g:
        cookie = request.cookies.get("lang")
        g.lang = cookie if cookie in LANGS else DEFAULT_LANG
    return g.lang


def t(key: str, **kwargs: object) -> str:
    text = catalog(current_lang()).get(key) or catalog("en").get(key) or key
    if kwargs:
        try:
            # Catalogue text is trusted; every argument is escaped before it is inserted.
            return Markup(text.format(**{k: escape(v) for k, v in kwargs.items()}))  # noqa: S704  # nosec B704
        except (KeyError, IndexError):
            return text
    return text
