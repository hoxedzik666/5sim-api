from __future__ import annotations

import pytest

from app import create_app
from app.config import TestConfig
from app.jobs import core
from app.services.payments.chain import nodes


@pytest.fixture(autouse=True)
def _unbind_worker_queues():
    """The worker CLI binds its queue for the whole process; later tests must not inherit it."""
    yield
    core.bind_worker_queues(None)


def _client(**values):
    settings = {"PUBLIC_BASE_URL": "https://shop.invalid", **values}
    config = type("WorkerTestConfig", (TestConfig,), settings)
    return create_app(config).test_cli_runner()


def test_payments_worker_refuses_missing_inventory_before_redis(monkeypatch):
    monkeypatch.setattr("app.extensions.get_redis", lambda: pytest.fail("worker contacted Redis before validation"))
    result = _client(PAYMENTS_ENABLED=True).invoke(args=["jobs", "worker", "--queue", "payments", "--burst"])
    assert result.exit_code == 1 and "missing_nodes_file" in result.output


def test_payments_worker_refuses_invalid_transport_limits_before_redis(monkeypatch):
    configs = []
    monkeypatch.setattr(nodes, "from_config", lambda config: configs.append(config) or [])
    monkeypatch.setattr("app.extensions.get_redis", lambda: pytest.fail("worker contacted Redis before validation"))
    result = _client(PAYMENTS_ENABLED=True, MONERO_NODE_MAX_BYTES=0).invoke(
        args=["jobs", "worker", "--queue", "payments", "--burst"])
    assert result.exit_code == 1 and "invalid_rpc_limits" in result.output
    assert configs[0]["MONERO_SECRETS_DIR"] == "/run/secrets"


@pytest.mark.parametrize(("enabled", "queue"), [(False, "payments"), (True, "ordinary")])
def test_other_workers_skip_inventory_validation(monkeypatch, enabled, queue):
    class ReachedRedis(Exception):
        pass

    def redis():
        raise ReachedRedis

    monkeypatch.setattr(nodes, "from_config", lambda *_: pytest.fail("unexpected inventory read"))
    monkeypatch.setattr("app.extensions.get_redis", redis)
    result = _client(PAYMENTS_ENABLED=enabled).invoke(args=["jobs", "worker", "--queue", queue, "--burst"])
    assert isinstance(result.exception, ReachedRedis)
