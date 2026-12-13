import json
from pathlib import Path

import pytest

from scripts.check_payments_compose import check, main


@pytest.fixture
def model():
    memberships = {
        "tor": {"tor_wallet": "172.30.33.10", "tor_worker": "172.30.36.10", "tor_egress": None},
        "monero-wallet-rpc": {"wallet": "172.30.31.10", "tor_wallet": None, "monero": None},
        "moneropay": {"payments": None, "wallet": None},
        "worker-payments": {"data-hub-pay": None, "payments": None, "tor_worker": None},
        "monerod": {"monero": None, "monero_p2p": None},
        "bot": {"data-hub-pay": None, "egress-bot": None},
    }
    services = {}
    for role, attached in memberships.items():
        services[role] = {
            "image": "example/test@sha256:" + "a" * 64,
            "networks": {name: {"ipv4_address": ip} if ip else None for name, ip in attached.items()},
            "read_only": True,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "deploy": {"resources": {"limits": {"cpus": "0.5", "memory": "128M", "pids": 32}}},
            "healthcheck": {"test": ["CMD", "health"]},
        }
    services["tor"]["volumes"] = [{"type": "volume", "source": "tor_data", "target": "/var/lib/tor"}]
    services["monero-wallet-rpc"].update({
        "restart": "on-failure:5",
        "stop_grace_period": "1m0s",
        "tmpfs": ["/tmp:size=64m,mode=1777"],
        "environment": {"WALLET_TOR_PROXY": "172.30.33.10:9050", "WALLET_RPC_BIND_IP": "172.30.31.10"},
        "configs": [{"source": "nodes"}],
    })
    services["worker-payments"].update({
        "command": ["flask", "jobs", "worker", "--queue", "payments"],
        "env_file": [{"path": "/dummy/worker.env"}],
        "environment": {"MONERO_TOR_SOCKS": "socks5h://172.30.36.10:9050"},
        "healthcheck": {"disable": True},
    })
    services["bot"].update({"command": ["flask", "bot", "run"], "env_file": ["/dummy/bot.env"]})
    services["monerod"]["profiles"] = ["own-node"]
    services.update({
        "db": {"networks": ["data-hub", "data-hub-pay"]},
        "redis": {"networks": ["data-hub", "data-hub-pay"]},
        "web": {"networks": ["data-hub"]},
    })
    networks = {}
    for slot, name in enumerate(
        ("egress-bot", "data-hub-pay", "payments", "wallet", "tor_egress",
         "tor_wallet", "monero", "monero_p2p", "tor_worker"), start=28
    ):
        networks[name] = {
            "internal": name not in {"egress-bot", "tor_egress", "monero_p2p"},
            "driver_opts": {
                "com.docker.network.bridge.name": f"br-test-{slot}",
                "com.docker.network.bridge.enable_icc": "false",
            },
            "ipam": {"config": [{"subnet": f"172.30.{slot}.0/24", "ip_range": f"172.30.{slot}.128/25"}]},
        }
    networks["data-hub"] = {"ipam": {"config": [{"subnet": "172.30.2.0/24"}]}}
    return {"services": services, "networks": networks, "configs": {"nodes": {"file": "/dummy/nodes.json"}}}


@pytest.fixture
def torrc():
    return (Path(__file__).resolve().parents[1] / "infra/payments/tor/torrc").read_text()


def test_v2_models_with_and_without_bot(model, torrc):
    assert check(model, torrc) == []
    del model["services"]["bot"], model["networks"]["egress-bot"]
    assert check(model, torrc) == []


@pytest.mark.parametrize(("service", "change", "diagnostic"), [
    ("web", {"networks": ["data-hub", "payments"]}, "payments: unexpected network membership"),
    ("web", {"network_mode": "service:tor"}, "shares a payment service network namespace"),
    ("worker-payments", {"networks": ["data-hub-pay", "payments", "tor_worker", "data-hub"]},
     "worker-payments: unexpected service network attachments"),
    ("bot", {"networks": ["data-hub-pay", "egress-bot", "tor_egress"]}, "tor_egress: unexpected network membership"),
    ("bot", {"env_file": ["/dummy/worker.env"]}, "different role env_files"),
    ("bot", {"environment": {"TELEGRAM_API_HASH": "unprintable"}}, "environment outside role allow-list"),
    ("bot", {"command": None}, "explicit role command required"),
    ("monerod", {"profiles": ["payments-app"]}, "own-node must be the sole profile"),
    ("tor", {"ports": [{"host_ip": "127.0.0.1", "published": "19050"}]}, "publishing host ports is forbidden"),
    ("tor", {"volumes": []}, "tor_data must be mounted"),
    ("moneropay", {"image": "example/test@sha256:" + "0" * 64}, "nonzero SHA-256 digest"),
    ("moneropay", {"privileged": True}, "network_mode and privileged are forbidden"),
    ("moneropay", {"healthcheck": {"disable": True}}, "explicit healthcheck required"),
    ("moneropay", {"deploy": {}}, "positive memory, CPU and PID limits"),
    ("moneropay", {"volumes": [{"type": "bind", "source": "/run/docker.sock", "target": "/runtime"}]},
     "container runtime socket mount forbidden"),
    ("monero-wallet-rpc", {"command": []}, "wallet image entrypoint and command must be preserved"),
    ("monero-wallet-rpc", {"tmpfs": ["/tmp:size=63m"]}, "/tmp tmpfs must be >= 64 MiB"),
    ("monero-wallet-rpc", {"stop_grace_period": "59s"}, "stop_grace_period must be >= 60s"),
    ("monero-wallet-rpc", {"environment": {"WALLET_TOR_PROXY": "tor:9050"}}, "WALLET_TOR_PROXY must match"),
])
def test_rejects_policy_regressions(model, torrc, service, change, diagnostic):
    model["services"][service].update(change)
    errors = check(model, torrc)
    assert any(diagnostic in error for error in errors)
    assert "unprintable" not in repr(errors)


def test_rejects_ipv6_overlap_relative_paths_and_key_collision(model, torrc):
    model["networks"]["wallet"]["enable_ipv6"] = True
    model["configs"]["nodes"]["file"] = "relative/nodes.json"
    baseline = {"networks": {"monitoring": {"ipam": {"config": [{"subnet": "172.30.31.0/24"}]}}}}
    keys = {"payments": ["HUB_TAG"], "local": [], "platform": ["HUB_TAG"]}
    errors = check(model, torrc, [baseline], keys)
    assert "wallet: IPv6 must be disabled" in errors
    assert "wallet: subnet overlaps another network" in errors
    assert "monero-wallet-rpc: configs must use an absolute file source" in errors
    assert "payments interpolation keys collide with platform keys" in errors


def test_rejects_retired_dev_network_and_changed_tor_listener(model, torrc):
    model["networks"]["payments-devpub"] = {}
    errors = check(model, torrc.replace("172.30.36.10:9050", "0.0.0.0:9050"))
    assert any("payments-devpub" in error for error in errors)
    assert any("torrc SocksPort listeners" in error for error in errors)


def test_base_can_own_data_hub_pay(model, torrc):
    baseline = {"networks": {"data-hub-pay": model["networks"]["data-hub-pay"]}}
    assert check(model, torrc, [baseline]) == []


def test_cli_status_and_redaction(model, tmp_path, capsys):
    model_file = tmp_path / "model.json"
    model_file.write_text(json.dumps(model))
    assert main([str(model_file)]) == 0
    model["services"]["bot"]["environment"] = {"SECRET_SENTINEL": "value-sentinel"}
    model_file.write_text(json.dumps(model))
    assert main([str(model_file)]) == 1
    model_file.write_text('{"value-sentinel"')
    assert main([str(model_file)]) == 2
    assert "value-sentinel" not in capsys.readouterr().err
