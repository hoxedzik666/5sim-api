"""Access to the running panel's spec, config and auth models from request code."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from flask import current_app

if TYPE_CHECKING:
    from panels.common.factory import PanelSpec
    from panels.common.models import AuthModels
    from panels.config import PanelConfig


def spec() -> PanelSpec:
    return current_app.extensions["panel_spec"]


def config() -> PanelConfig:
    return current_app.extensions["panel_config"]


def models() -> AuthModels:
    return spec().models


def User() -> Any:  # noqa: N802 - reads like the model class at call sites
    return spec().models.User
