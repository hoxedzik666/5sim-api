import json
import os
from functools import cache

from flask import g, request
from markupsafe import Markup, escape

LANGS = ("pl", "en")
DEFAULT_LANG = "pl"
_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "i18n")


@cache
def catalog(lang: str) -> dict[str, str]:
    with open(os.path.join(_DIR, f"{lang}.json"), encoding="utf-8") as fh:
        return json.load(fh)


def current_lang() -> str:
    if "lang" not in g:
        cookie = request.cookies.get("lang")
        g.lang = cookie if cookie in LANGS else (request.accept_languages.best_match(LANGS) or DEFAULT_LANG)
    return g.lang


def t(key: str, **kwargs) -> str:
    return t_for(current_lang(), key, **kwargs)


def t_for(lang: str, key: str, **kwargs) -> str:
    text = catalog(lang if lang in LANGS else DEFAULT_LANG).get(key) or catalog("en").get(key) or key
    if kwargs:
        try:
            text = text.format(**{k: escape(v) for k, v in kwargs.items()})
            return Markup(text)  # noqa: S704 (catalog text is trusted, arguments are escaped)  # nosec B704
        except (KeyError, IndexError):
            return text
    return text


def t_or(key: str, fallback: str) -> str:
    value = catalog(current_lang()).get(key) or catalog("en").get(key)
    return value or fallback
