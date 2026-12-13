"""Probe daemon health and publish the fail-closed intake state used by payments.policy."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from time import monotonic_ns
from typing import Any, Protocol

from sqlalchemy.dialects.postgresql import insert

from app.extensions import db
from app.models import AppSetting, MoneroNodeObservation
from app.services.payments.chain.rpc_transport import RpcError
from app.services.payments.chain.types import BlockView, ChainInfo, HealthStatus, NodeConfig, NodeHealth

_STATE = "payments.node_state"
_FRESH = timedelta(minutes=3)
_MANUAL_PAUSES = ("forked", "witness_conflict")


class ProbeClient(Protocol):
    node: NodeConfig

    def chain_info(self) -> ChainInfo: ...
    def header_at(self, height: int) -> BlockView: ...


def _observe(client: ProbeClient, now: datetime) -> MoneroNodeObservation:
    started = monotonic_ns()
    try:
        info = client.chain_info()
    except RpcError as exc:
        return MoneroNodeObservation(node_id=client.node.id, observed_at=now, ok=False, reason=exc.code,
                                     latency_ms=(monotonic_ns() - started) // 1_000_000)
    return MoneroNodeObservation(
        node_id=client.node.id, observed_at=now, ok=True, reason="ok", height=info.height, top_block_hash=info.top_block_hash,
        synchronized=info.synchronized, untrusted=info.untrusted, restricted=info.restricted,
        latency_ms=(monotonic_ns() - started) // 1_000_000,
    )


def _eligible(observation: MoneroNodeObservation, now: datetime) -> bool:
    return (observation.ok and observation.synchronized is True and observation.untrusted is False
            and observation.height is not None and timedelta(0) <= now - observation.observed_at <= _FRESH)


def _compare(primary: ProbeClient, witnesses: Sequence[tuple[ProbeClient, int]], height: int) -> tuple[bool, int]:
    primary_blocks: dict[int, BlockView] = {}
    agrees: set[str] = set()
    for witness, witness_height in witnesses:
        common = min(height, witness_height) - 2
        if common < 0:
            continue
        try:
            if common not in primary_blocks:
                primary_blocks[common] = primary.header_at(common)
            a, b = primary_blocks[common], witness.header_at(common)
        except RpcError:
            continue
        if a.orphan or b.orphan or a.height != common or b.height != common:
            continue
        if a.hash != b.hash:
            return True, len(agrees)
        agrees.add(witness.node.operator.casefold())
    return False, len(agrees)


def _assess(
    primary: ProbeClient, observation: MoneroNodeObservation, witnesses: Sequence[tuple[ProbeClient, int]],
    *, min_agree: int, max_lag_blocks: int,
) -> NodeHealth:
    if not observation.ok or observation.height is None:
        return NodeHealth("unreachable", True, "primary_unreachable", False)
    if observation.synchronized is not True or observation.untrusted is not False:
        return NodeHealth("unsynced", True, "primary_unsynced", False)
    forked, agrees = _compare(primary, witnesses, observation.height)
    available = agrees >= min_agree
    if forked:
        return NodeHealth("forked", True, "forked", False)
    heights = sorted([observation.height, *(height for _, height in witnesses)])
    reference_twice = heights[(len(heights) - 1) // 2] + heights[len(heights) // 2]
    if reference_twice - 2 * observation.height > 2 * max_lag_blocks:
        return NodeHealth("lagging", True, "primary_lagging", available)
    if not available:
        return NodeHealth("unknown", True, "no_witness", False)
    return NodeHealth("healthy", False, None, True)


def _publish(
    health: NodeHealth, *, primary_id: str | None, primary_height: int | None, config_hash: str, now: datetime,
) -> NodeHealth:
    # Read prior state after RPC calls; conditional write preserves concurrent operator pauses.
    previous = db.session.scalar(db.select(AppSetting.value).where(AppSetting.key == _STATE))
    old: dict[str, Any] = previous if isinstance(previous, dict) else {}
    unchanged_config = old.get("config_hash") == config_hash
    checked_at = now.isoformat()
    status: HealthStatus = health.status
    reason = health.reason
    paused = health.intake_paused
    healthy_streak = 0
    if old.get("reason") in _MANUAL_PAUSES and old.get("intake_paused") is True:
        status = "forked"
        reason = old["reason"]
        paused = True
    elif status == "healthy":
        prior_streak = old.get("healthy_streak", 0)
        healthy_streak = min(prior_streak + 1, 3) if unchanged_config and type(prior_streak) is int else 1
        if unchanged_config and old.get("intake_paused") is True and healthy_streak < 3:
            paused, reason = True, "recovering"
    same_state = unchanged_config and (old.get("status"), old.get("reason")) == (status, reason)
    state = {
        "primary_id": primary_id, "primary_height": primary_height, "config_hash": config_hash,
        "status": status, "reason": reason, "intake_paused": paused, "witness_available": health.witness_available,
        "checked_at": checked_at, "since": (old.get("since") or checked_at) if same_state else checked_at,
        "healthy_since": ((old.get("healthy_since") if same_state else None) or checked_at) if not paused else None,
        "healthy_streak": healthy_streak,
    }
    statement = insert(AppSetting).values(key=_STATE, value=state, updated_at=now)
    if previous is None:
        statement = statement.on_conflict_do_nothing(index_elements=[AppSetting.key])
    else:
        statement = statement.on_conflict_do_update(
            index_elements=[AppSetting.key], set_={"value": state, "updated_at": now},
            where=AppSetting.value == previous,
        )
    saved = db.session.scalar(statement.returning(AppSetting.key))
    if saved is None:
        return NodeHealth("unknown", True, "concurrent_probe", False)
    db.session.expire_all()
    return NodeHealth(status, paused, reason, health.witness_available)


def probe_nodes(
    clients: Sequence[ProbeClient], *, now: datetime | None = None, min_agree: int = 1, max_lag_blocks: int = 5,
) -> NodeHealth:
    """Write observations and intake state without commit. Run from a dedicated probe job session."""
    if (type(min_agree) is not int or min_agree < 1 or type(max_lag_blocks) is not int or max_lag_blocks < 0
            or (now is not None and now.utcoffset() is None)):
        raise ValueError("invalid_probe_policy")
    now = now or datetime.now(timezone.utc)
    active = [client for client in clients if client.node.role == "primary" and client.node.active]
    config = json.dumps([asdict(client.node) for client in sorted(clients, key=lambda value: value.node.id)], sort_keys=True)
    config_hash = hashlib.sha256(config.encode()).hexdigest()
    if len(active) != 1:
        return _publish(NodeHealth("unknown", True, "invalid_active_primary", False), primary_id=None,
                        primary_height=None, config_hash=config_hash, now=now)

    primary = active[0]
    potential = [client for client in clients if client.node.role == "witness"
                 and client.node.operator.casefold() != primary.node.operator.casefold()]
    ids = [client.node.id for client in potential]
    recent = db.session.scalars(db.select(MoneroNodeObservation).where(
        MoneroNodeObservation.node_id.in_(ids), MoneroNodeObservation.observed_at >= now - _FRESH,
    ).distinct(MoneroNodeObservation.node_id).order_by(
        MoneroNodeObservation.node_id, MoneroNodeObservation.observed_at.desc(), MoneroNodeObservation.id.desc(),
    )).all() if ids else []
    cached = {observation.node_id: observation for observation in recent}
    primary_observation = _observe(primary, now)
    new_observations = [primary_observation]
    witnesses: list[tuple[ProbeClient, int]] = []
    for client in potential:
        observation = cached.get(client.node.id)
        if observation is None or now - observation.observed_at >= timedelta(seconds=client.node.probe_interval_s):
            observation = _observe(client, now)
            new_observations.append(observation)
        if _eligible(observation, now) and observation.height is not None:
            witnesses.append((client, observation.height))
    health = _assess(primary, primary_observation, witnesses, min_agree=min_agree, max_lag_blocks=max_lag_blocks)
    db.session.add_all(new_observations)
    db.session.flush()
    return _publish(health, primary_id=primary.node.id, primary_height=primary_observation.height,
                    config_hash=config_hash, now=now)
