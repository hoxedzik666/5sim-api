from __future__ import annotations

import pytest
from flask.testing import FlaskClient

from .conftest import TOKEN
from .fake_docker import FakeDocker

ROUTES = [
    ("GET", "/v1/containers"),
    ("GET", "/v1/stats"),
    ("GET", "/v1/networks"),
    ("GET", "/v1/host"),
    ("POST", "/v1/restart/web"),
    ("GET", "/does-not-exist"),
    ("POST", "/healthz"),
]

BAD_HEADERS = [
    {},
    {"Authorization": ""},
    {"Authorization": "Bearer"},
    {"Authorization": "Bearer "},
    {"Authorization": "Bearer wrong-token-value-0000000000"},
    {"Authorization": f"Bearer {TOKEN[:-1]}"},
    {"Authorization": f"Bearer {TOKEN}x"},
    {"Authorization": f"Basic {TOKEN}"},
    {"Authorization": TOKEN},
    {"Authorization": f"Bearer {TOKEN.upper()}"},
    {"Authorization": "Bearer töken"},
    {"X-Auth-Token": TOKEN},
]


def test_healthz_is_open(client: FlaskClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.mimetype == "application/json"


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.parametrize("headers", BAD_HEADERS)
def test_unauthorized_is_uniform(
    client: FlaskClient, fake_docker: FakeDocker, method: str, path: str, headers: dict[str, str]
) -> None:
    resp = client.open(path, method=method, headers=headers, json={"actor": "a"} if method == "POST" else None)
    assert resp.status_code == 401
    assert resp.get_json() == {"error": "unauthorized"}
    assert resp.headers["WWW-Authenticate"] == "Bearer"
    assert resp.headers["Cache-Control"] == "no-store"
    assert fake_docker.requests == []  # nothing reaches Docker before auth
    assert fake_docker.restarted == []


@pytest.mark.parametrize("path", ["/v1/containers", "/v1/stats", "/v1/networks", "/v1/host"])
def test_right_token(client: FlaskClient, auth: dict[str, str], path: str) -> None:
    resp = client.get(path, headers=auth)
    assert resp.status_code == 200
    assert resp.mimetype == "application/json"
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


def test_lowercase_scheme_accepted(client: FlaskClient) -> None:
    assert client.get("/v1/host", headers={"Authorization": f"bearer {TOKEN}"}).status_code == 200


def test_authenticated_unknown_route_is_json_404(client: FlaskClient, auth: dict[str, str]) -> None:
    resp = client.get("/v1/nope", headers=auth)
    assert resp.status_code == 404
    assert resp.get_json() == {"error": "not_found"}


def test_wrong_method_is_json_405(client: FlaskClient, auth: dict[str, str]) -> None:
    resp = client.post("/v1/containers", headers=auth)
    assert resp.status_code == 405
    assert resp.get_json() == {"error": "method_not_allowed"}
    resp = client.get("/v1/restart/web", headers=auth)
    assert resp.status_code == 405
