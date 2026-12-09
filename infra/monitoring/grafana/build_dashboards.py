#!/usr/bin/env python3
"""Generate the provisioned Grafana dashboards (PROPOSED — not deployed, D9).

    python3 infra/monitoring/grafana/build_dashboards.py      # rewrites dashboards/*.json

The JSON files are versioned; this script is their source. Every panel answers one operational
question (grafana-dashboards skill) and names it in its description. Datasources are template
variables (${prometheus}, ${loki}), so the dashboards do not depend on datasource uids.
Metric names: infra-status /metrics (panels/infra_status/metrics.py), postgres-exporter custom queries
(infra/monitoring/postgres-exporter/*.yml), redis_exporter, node-exporter, blackbox, Loki log queries
on the gateway access log (waf/conf/nginx.conf waf_json).
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent / "dashboards"
PROM = {"type": "prometheus", "uid": "${prometheus}"}
LOKI = {"type": "loki", "uid": "${loki}"}
GW_JSON = '{service="waf-gateway"} |= "\\"status\\":"'


class Board:
    def __init__(self, uid: str, title: str, tags: list[str]) -> None:
        self.uid, self.title, self.tags = uid, title, tags
        self.panels: list[dict] = []
        self.y = 0
        self.x = 0
        self.row_h = 0
        self.next_id = 1

    def row(self, title: str) -> None:
        self._newline()
        self.panels.append({"type": "row", "title": title, "id": self._id(), "collapsed": False,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})
        self.y += 1

    def _newline(self) -> None:
        if self.x:
            self.y += self.row_h
            self.x, self.row_h = 0, 0

    def _id(self) -> int:
        self.next_id += 1
        return self.next_id - 1

    def panel(self, kind: str, title: str, question: str, targets: list[dict], w: int = 8, h: int = 8,
              unit: str | None = None, ds: dict = PROM, thresholds: list[tuple[str, float | None]] | None = None,
              options: dict | None = None, field_extra: dict | None = None, overrides: list | None = None) -> None:
        if self.x + w > 24:
            self._newline()
        defaults: dict = {}
        if unit:
            defaults["unit"] = unit
        if thresholds:
            defaults["thresholds"] = {"mode": "absolute",
                                      "steps": [{"color": c, "value": v} for c, v in thresholds]}
            defaults["color"] = {"mode": "thresholds"}
        if field_extra:
            defaults.update(field_extra)
        for i, t in enumerate(targets):
            t.setdefault("refId", chr(65 + i))
            t["datasource"] = ds
        p = {"id": self._id(), "type": kind, "title": title, "description": question, "datasource": ds,
             "gridPos": {"x": self.x, "y": self.y, "w": w, "h": h}, "targets": targets,
             "fieldConfig": {"defaults": defaults, "overrides": overrides or []}, "options": options or {}}
        self.panels.append(p)
        self.x += w
        self.row_h = max(self.row_h, h)

    def json(self) -> dict:
        variables = [
            {"name": "prometheus", "label": "Prometheus", "type": "datasource", "query": "prometheus",
             "current": {"text": "Prometheus", "value": "prometheus"}, "hide": 0},
            {"name": "loki", "label": "Loki", "type": "datasource", "query": "loki",
             "current": {"text": "Loki", "value": "loki"}, "hide": 0},
        ]
        return {"uid": self.uid, "title": self.title, "tags": ["platform", *self.tags], "timezone": "browser",
                "schemaVersion": 39, "version": 1, "editable": False, "graphTooltip": 1, "refresh": "1m",
                "time": {"from": "now-6h", "to": "now"}, "templating": {"list": variables},
                "annotations": {"list": []}, "links": [], "panels": self.panels}


def q(expr: str, legend: str = "", instant: bool = False, fmt: str | None = None) -> dict:
    t: dict = {"expr": expr, "legendFormat": legend}
    if instant:
        t["instant"] = True
        t["range"] = False
    if fmt:
        t["format"] = fmt
    return t


def ts(board: Board, title: str, question: str, targets: list[dict], **kw) -> None:
    board.panel("timeseries", title, question, targets, **kw)


def stat(board: Board, title: str, question: str, targets: list[dict], **kw) -> None:
    kw.setdefault("w", 4)
    kw.setdefault("h", 4)
    board.panel("stat", title, question, targets, **kw)


def gateway_waf() -> Board:
    b = Board("platform-gateway-waf", "Gateway / WAF", ["waf", "gateway"])
    b.row("Is the public site up, and how is the gateway answering?")
    stat(b, "Public probes up", "Do the black-box probes through the gateway and to the shop succeed?",
         [q('min(probe_success{probe_group="public"})', instant=True)], thresholds=[("red", None), ("green", 1)])
    stat(b, "Requests / s", "How much traffic reaches the gateway (access log)?",
         [{"expr": f"sum(rate({GW_JSON} [$__auto]))", "queryType": "range"}], ds=LOKI, unit="reqps")
    stat(b, "5xx share", "Which share of public responses are server errors (alert GatewayUpstream5xxRate > 5%)?",
         [{"expr": f'sum(count_over_time({GW_JSON} | json status | status >= 500 [5m])) / sum(count_over_time({GW_JSON} [5m]))'}],
         ds=LOKI, unit="percentunit", thresholds=[("green", None), ("orange", 0.01), ("red", 0.05)])
    stat(b, "p99 gateway time", "How long does the gateway take end to end (rt, incl. upstream)?",
         [{"expr": f'quantile_over_time(0.99, {GW_JSON} | json rt | unwrap rt [5m]) by (service)'}], ds=LOKI, unit="s")
    stat(b, "Fail-open (1h)", "Did the WAF pass requests uninspected (evaluation_error, alert WafFailOpen)?",
         [{"expr": 'sum(count_over_time({service="waf-gateway"} |= "waf: evaluation_error" [1h])) or vector(0)'}],
         ds=LOKI, thresholds=[("green", None), ("red", 1)])
    stat(b, "Config rejected (24h)", "Did the gateway refuse a signed snapshot (alert WafConfigRejected)?",
         [{"expr": 'sum(count_over_time({service="waf-gateway"} |= "waf: config_rejected" [24h])) or vector(0)'}],
         ds=LOKI, thresholds=[("green", None), ("orange", 1)])
    ts(b, "Responses by status", "Which status codes does the gateway return over time?",
       [{"expr": f"sum by (status) (count_over_time({GW_JSON} | json status [$__auto]))", "legendFormat": "{{status}}"}],
       ds=LOKI, w=12, unit="short")
    ts(b, "Gateway actions (access log)", "What does the WAF do with requests: allow / log / deceive / block?",
       [{"expr": f"sum by (action) (count_over_time({GW_JSON} | json action [$__auto]))", "legendFormat": "{{action}}"}],
       ds=LOKI, w=12, unit="short")
    ts(b, "Probe latency", "Is the public path getting slower (alert PublicProbeSlow > 2 s)?",
       [q('probe_duration_seconds{probe_group="public"}', "{{instance}}")], w=12, unit="s")
    ts(b, "Gateway time p50/p99 vs upstream", "Is latency added by the gateway or by the upstream app?",
       [{"expr": f'quantile_over_time(0.99, {GW_JSON} | json rt | unwrap rt [5m]) by (service)', "legendFormat": "rt p99"},
        {"expr": f'quantile_over_time(0.5, {GW_JSON} | json rt | unwrap rt [5m]) by (service)', "legendFormat": "rt p50"},
        {"expr": f'quantile_over_time(0.99, {GW_JSON} | json urt | urt != "" | urt != "-" | unwrap urt [5m]) by (service)',
         "legendFormat": "upstream p99"}], ds=LOKI, w=12, unit="s")

    b.row("WAF decisions (events in waf-db)")
    ts(b, "Events by mode / action (5 min)", "How many WAF events per mode and action (allow/log/deceive/challenge/block)?",
       [q("sum by (mode, action) (waf_events_5m_count)", "{{mode}} / {{action}}")], w=12, unit="short")
    ts(b, "Deceive (served + would in monitor)", "How many requests got a decoy, or would get one once the app leaves monitor mode?",
       [q('sum(waf_events_5m_count{action="deceive"}) or vector(0)', "deceived"),
        q('sum(waf_events_5m_count{mode="monitor", would="deceive"}) or vector(0)', "would deceive (monitor)")], w=12, unit="short")
    b.panel("table", "Top rules (15 min)", "Which rules fire most (candidates for tuning or attack focus)?",
            [q("topk(20, sum by (rule) (waf_events_top_rules_15m_count))", instant=True, fmt="table")], w=8, h=10,
            options={"sortBy": [{"displayName": "Value", "desc": True}]})
    ts(b, "Events by app (5 min)", "Which app attracts the WAF events?",
       [q("sum by (app) (waf_events_5m_count)", "{{app}}")], w=8, h=10, unit="short")
    ts(b, "Events per action and app", "Does one app get blocked/deceived more than the others?",
       [q("sum by (app, action) (waf_events_5m_count)", "{{app}} {{action}}")], w=8, h=10, unit="short")

    b.row("Event pipeline (gateway -> waf:events -> event-sink -> waf-db) and config")
    ts(b, "Sink lag (entries)", "How many events has event-sink not read yet (alert WafEventSinkLag > 10k)?",
       [q('redis_stream_group_lag{db="waf", stream="waf:events"}', "lag {{group}}"),
        q('redis_stream_group_messages_pending{db="waf", stream="waf:events"}', "pending {{group}}")], w=8, unit="short")
    ts(b, "Ingest delay", "How long after the request does an event land in waf-db (alert WafEventIngestDelay > 120 s)?",
       [q("waf_sink_ingest_delay_max_seconds", "max"), q("waf_sink_ingest_delay_avg_seconds", "avg")], w=8, unit="s")
    ts(b, "Stream length",
       "Is waf:events approaching MAXLEN ~120k (unread entries trimmed = evidence lost)? The sink trims what it stored.",
       [q('redis_stream_length{db="waf"}', "{{stream}}")], w=8, unit="short")
    stat(b, "Snapshot serial", "Which config snapshot serial was published last?", [q("waf_snapshot_serial", instant=True)])
    stat(b, "Snapshot expires in", "Time until the newest snapshot expires (re-signed every 24 h, valid 72 h)",
         [q("waf_snapshot_expires_time_seconds - time()", instant=True)], unit="s",
         thresholds=[("red", None), ("orange", 6 * 3600), ("green", 24 * 3600)])
    stat(b, "Events dropped (24h)", "Did the gateway drop events (queue full / Redis down)?",
         [{"expr": 'sum(count_over_time({service="waf-gateway"} |= "waf: events_dropped" [24h])) or vector(0)'}],
         ds=LOKI, thresholds=[("green", None), ("orange", 1)])
    stat(b, "Redis errors (1h)", "Is the gateway losing its Redis connection?",
         [{"expr": 'sum(count_over_time({service="waf-gateway"} |= "waf: redis_error" [1h])) or vector(0)'}],
         ds=LOKI, thresholds=[("green", None), ("orange", 1)])
    stat(b, "waf-redis memory", "How full is waf-redis (noeviction: full = XADD fails)?",
         [q('redis_memory_used_bytes{db="waf"} / redis_memory_max_bytes{db="waf"}', instant=True)], unit="percentunit",
         thresholds=[("green", None), ("orange", 0.7), ("red", 0.85)])
    b.panel("logs", "Gateway errors", "What is the gateway complaining about right now?",
            [{"expr": '{service="waf-gateway", level=~"err|crit|alert|emerg|warning"} != "\\"status\\":"'}], ds=LOKI, w=24, h=10)
    return b


def hub() -> Board:
    b = Board("platform-hub", "Delivery Hub", ["hub"])
    b.row("Are buyers being served?")
    stat(b, "Shop probe", "Does the shop answer /healthz directly (blackbox-edge)?",
         [q('probe_success{target_service="shop"}', instant=True)], thresholds=[("red", None), ("green", 1)])
    stat(b, "Hub admin probe", "Does the admin UI (web) answer /healthz?",
         [q('probe_success{target_service="web"}', instant=True)], thresholds=[("red", None), ("green", 1)])
    stat(b, "Hub 5xx share (5 min)", "Which share of hub responses through the gateway are 5xx?",
         [{"expr": f'sum(count_over_time({GW_JSON} | json status, app | app="hub" | status >= 500 [5m])) / '
                   f'sum(count_over_time({GW_JSON} | json app | app="hub" [5m]))'}], ds=LOKI, unit="percentunit",
         thresholds=[("green", None), ("orange", 0.01), ("red", 0.05)])
    stat(b, "Failed jobs (1h)", "Did background jobs fail in the last hour (alert HubJobsFailed)?",
         [q("sum(hub_jobs_finished_1h_count{status=\"failed\"})", instant=True)], thresholds=[("green", None), ("red", 1)])
    stat(b, "Queued jobs", "How many jobs wait for a worker (alert HubJobQueueBacklog > 50)?",
         [q('sum(hub_jobs_active_count{status="queued"})', instant=True)], thresholds=[("green", None), ("orange", 20), ("red", 50)])
    stat(b, "Scheduler overdue", "Is the scheduler enqueuing (alert HubSchedulerStalled > 10 min)?",
         [q("hub_schedules_max_overdue_seconds", instant=True)], unit="s", thresholds=[("green", None), ("orange", 300), ("red", 600)])
    ts(b, "HTTP status (public, via gateway)", "Which status codes do hub buyers get?",
       [{"expr": f'sum by (status) (count_over_time({GW_JSON} | json status, app | app="hub" [$__auto]))', "legendFormat": "{{status}}"}],
       ds=LOKI, w=12, unit="short")
    ts(b, "Hub admin HTTP status (mgmt-gateway)", "Does the admin UI return errors (mgmt-gateway access log, host hub-admin.internal)?",
       [{"expr": 'sum by (status) (count_over_time({service="mgmt-gateway"} |= "\\"status\\":" '
                 '| json status, host | host="hub-admin.internal" [$__auto]))',
         "legendFormat": "{{status}}"}], ds=LOKI, w=12, unit="short")
    b.row("Background jobs (jobs table + RQ)")
    ts(b, "Job queue depth", "How many jobs are queued / running per queue?",
       [q("hub_jobs_active_count", "{{queue}} {{status}}")], w=8, unit="short")
    ts(b, "Oldest queued job", "How long has the oldest queued job waited (alert HubJobStuckQueued > 30 min)?",
       [q('hub_jobs_active_oldest_age_seconds{status="queued"}', "{{queue}}")], w=8, unit="s")
    ts(b, "RQ list length", "Does Redis agree with the jobs table (RQ ids waiting per queue)?",
       [q('redis_key_size{db="hub", key=~"rq:queue:.+"}', "{{key}}")], w=8, unit="short")
    ts(b, "Finished jobs (last hour)", "How many jobs succeeded / failed / were cancelled in the last hour?",
       [q("hub_jobs_finished_1h_count", "{{queue}} {{status}}")], w=12, unit="short")
    b.panel("table", "Failed jobs by type (1h)", "Which job types fail (delivery.action = buyer action did not run)?",
            [q("hub_jobs_failed_1h_by_type_count", instant=True, fmt="table")], w=12, h=8)
    b.row("Hub containers")
    ts(b, "Running containers", "Are shop, web, workers and scheduler running?",
       [q('platform_service_containers_running{app="hub"}', "{{service}}")], w=8, unit="short")
    ts(b, "Memory vs limit", "Is a hub process near its memory limit (alert > 90%)?",
       [q('platform_container_memory_bytes{app="hub"} / platform_container_memory_limit_bytes{app="hub"}', "{{service}}")],
       w=8, unit="percentunit")
    ts(b, "Restarts (30 min)", "Is a hub process crash-looping (alert >= 3 in 30 min)?",
       [q('increase(platform_container_restarts_total{app="hub"}[30m])', "{{service}}")], w=8, unit="short")
    b.panel("logs", "Hub errors", "What do the hub processes log at error level?",
            [{"expr": '{service=~"shop|web|worker|worker-telegram|scheduler|migrate", level=~"err|crit|alert|emerg"}'}],
            ds=LOKI, w=24, h=10)
    return b


def postgres() -> Board:
    b = Board("platform-postgres", "PostgreSQL", ["postgres"])
    b.row("hub db and waf-db")
    stat(b, "Up", "Do both databases answer the exporter (alert PostgresDown)?",
         [q("pg_up", "{{db}}", instant=True)], w=6, thresholds=[("red", None), ("green", 1)])
    stat(b, "Connections used", "How close to max_connections (alert > 80%)?",
         [q("sum by (db) (pg_stat_database_numbackends) / max by (db) (pg_settings_max_connections)", "{{db}}", instant=True)],
         w=6, unit="percentunit", thresholds=[("green", None), ("orange", 0.6), ("red", 0.8)])
    stat(b, "Database size", "How big are the databases (disk planning)?",
         [q("sum by (db) (pg_database_size_bytes)", "{{db}}", instant=True)], w=6, unit="bytes")
    stat(b, "Deadlocks (1h)", "Any deadlocks (alert PostgresDeadlocks)?",
         [q("sum by (db) (increase(pg_stat_database_deadlocks[1h]))", "{{db}}", instant=True)], w=6,
         thresholds=[("green", None), ("orange", 1)])
    ts(b, "Connections by state", "Who holds the connections (idle in transaction = leak)?",
       [q("sum by (db, state) (pg_stat_activity_count)", "{{db}} {{state}}")], w=12, unit="short")
    ts(b, "Transactions / s", "How busy is each database?",
       [q("sum by (db) (rate(pg_stat_database_xact_commit[5m]))", "{{db}} commit"),
        q("sum by (db) (rate(pg_stat_database_xact_rollback[5m]))", "{{db}} rollback")], w=12, unit="ops")
    ts(b, "Cache hit ratio", "Is the working set in memory?",
       [q("sum by (db) (rate(pg_stat_database_blks_hit[5m])) / (sum by (db) (rate(pg_stat_database_blks_hit[5m])) + "
          "sum by (db) (rate(pg_stat_database_blks_read[5m])))", "{{db}}")], w=12, unit="percentunit")
    ts(b, "Locks", "Are queries waiting on locks?", [q("sum by (db, mode) (pg_locks_count)", "{{db}} {{mode}}")], w=12, unit="short")
    ts(b, "Longest transaction", "Is a long transaction blocking vacuum or holding locks?",
       [q("max by (db) (pg_stat_activity_max_tx_duration)", "{{db}} max tx")], w=12, unit="s")
    ts(b, "Rows changed / s", "Write load per database", [
        q("sum by (db) (rate(pg_stat_database_tup_inserted[5m]))", "{{db}} ins"),
        q("sum by (db) (rate(pg_stat_database_tup_updated[5m]))", "{{db}} upd"),
        q("sum by (db) (rate(pg_stat_database_tup_deleted[5m]))", "{{db}} del")], w=12, unit="ops")
    return b


def redis() -> Board:
    b = Board("platform-redis", "Redis", ["redis"])
    b.row("hub redis (RQ) and waf-redis (config, events)")
    stat(b, "Up", "Do both Redis instances answer (alert RedisDown)?", [q("redis_up", "{{db}}", instant=True)], w=6,
         thresholds=[("red", None), ("green", 1)])
    stat(b, "Memory vs maxmemory", "How full (alert > 85%; hub has no maxmemory until integration step 4)?",
         [q("redis_memory_used_bytes / (redis_memory_max_bytes > 0)", "{{db}}", instant=True)], w=6, unit="percentunit",
         thresholds=[("green", None), ("orange", 0.7), ("red", 0.85)])
    stat(b, "Clients", "How many clients are connected?", [q("redis_connected_clients", "{{db}}", instant=True)], w=6)
    stat(b, "Rejected connections (1h)", "Is maxclients being hit?",
         [q("increase(redis_rejected_connections_total[1h])", "{{db}}", instant=True)], w=6, thresholds=[("green", None), ("red", 1)])
    ts(b, "Memory used", "Memory trend per instance",
       [q("redis_memory_used_bytes", "{{db}}"), q("redis_memory_max_bytes > 0", "{{db}} max")], w=12, unit="bytes")
    ts(b, "Commands / s", "How busy is each instance?", [q("rate(redis_commands_processed_total[5m])", "{{db}}")], w=12, unit="ops")
    ts(b, "Keys", "How many keys (RQ jobs, waf keys)?", [q("sum by (db) (redis_db_keys)", "{{db}}")], w=12, unit="short")
    ts(b, "Errors / s by type",
       "NOPERM = an ACL user ran a command it may not run. Baseline: about 1 NOPERM per scrape from the exporter's "
       "SLOWLOG GET, denied on purpose so slow-log arguments never leave Redis. OOM = maxmemory reached (writes refused)",
       [q("sum by (db, err) (rate(redis_errors_total[5m]))", "{{db}} {{err}}")], w=12, unit="ops")
    ts(b, "waf:events / waf:payloads length",
       "Stream sizes (MAXLEN ~120k / 50k; the sink trims stored entries every 30 s)",
       [q('redis_stream_length{db="waf"}', "{{stream}}")], w=12, unit="short")
    ts(b, "RQ queues", "Hub job ids waiting in Redis", [q('redis_key_size{db="hub", key=~"rq:queue:.+"}', "{{key}}")], w=12, unit="short")
    return b


def host() -> Board:
    b = Board("platform-host", "Host and containers", ["host", "containers"])
    b.row("Host (node-exporter)")
    stat(b, "CPU busy", "How busy is the host CPU?",
         [q('1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m]))', instant=True)], unit="percentunit",
         thresholds=[("green", None), ("orange", 0.7), ("red", 0.9)])
    stat(b, "Memory used", "Host memory use (alert > 90%)",
         [q("1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes", instant=True)], unit="percentunit",
         thresholds=[("green", None), ("orange", 0.8), ("red", 0.9)])
    stat(b, "Fullest filesystem", "Most-used real filesystem (alert > 85%)",
         [q('max(1 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs|nsfs|ramfs"} / '
            'node_filesystem_size_bytes{fstype!~"tmpfs|overlay|squashfs|nsfs|ramfs"})', instant=True)], unit="percentunit",
         thresholds=[("green", None), ("orange", 0.85), ("red", 0.95)])
    stat(b, "Load (5m) per core", "Is the host overloaded?",
         [q('node_load5 / count(node_cpu_seconds_total{mode="idle"})', instant=True)],
         thresholds=[("green", None), ("orange", 1), ("red", 2)])
    stat(b, "OOM kills (24h)", "Did the kernel kill processes for memory?", [q("increase(node_vmstat_oom_kill[24h])", instant=True)],
         thresholds=[("green", None), ("red", 1)])
    stat(b, "Docker API", "Can infra-status see the containers (else container panels are blind)?",
         [q("platform_docker_up", instant=True)], thresholds=[("red", None), ("green", 1)])
    ts(b, "CPU by mode", "Where does host CPU time go?",
       [q('sum by (mode) (rate(node_cpu_seconds_total{mode!="idle"}[5m]))', "{{mode}}")], w=12, unit="short")
    ts(b, "Filesystem use", "Which filesystem fills up?",
       [q('1 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs|nsfs|ramfs"} / '
          'node_filesystem_size_bytes{fstype!~"tmpfs|overlay|squashfs|nsfs|ramfs"}', "{{mountpoint}}")], w=12, unit="percentunit")
    b.row("Containers (infra-status /metrics)")
    ts(b, "CPU per service", "Which service uses the CPU (percent of one core)?",
       [q("platform_container_cpu_percent", "{{service}}")], w=12, unit="percent")
    ts(b, "Memory per service", "Which service uses the memory?", [q("platform_container_memory_bytes", "{{service}}")], w=12, unit="bytes")
    ts(b, "Memory vs limit", "Who is near its memory limit (alert > 90%)?",
       [q("platform_container_memory_bytes / platform_container_memory_limit_bytes", "{{service}}")], w=12, unit="percentunit")
    ts(b, "pids vs limit", "Who is near its pids limit?", [q("platform_container_pids / platform_container_pids_limit", "{{service}}")],
       w=12, unit="percentunit")
    b.panel("table", "Service state", "Every service: containers, running, unhealthy, restarts",
            [q("platform_service_containers", instant=True, fmt="table"),
             q("platform_service_containers_running", instant=True, fmt="table"),
             q('platform_service_containers_health{health="unhealthy"}', instant=True, fmt="table"),
             q("platform_container_restarts_total", instant=True, fmt="table")], w=12, h=10,
            options={"showHeader": True})
    ts(b, "Restarts (30 min)", "Which service restarts (alert >= 3 in 30 min)?",
       [q("increase(platform_container_restarts_total[30m]) > 0", "{{service}}")], w=12, h=10, unit="short")
    b.row("Host status (backups, certificates, WireGuard)")
    b.panel("bargauge", "Backup age", "How old is the newest backup per database (alert > 26 h)?",
            [q("time() - platform_backup_last_time_seconds", "{{database}}", instant=True)], w=8, unit="s",
            thresholds=[("green", None), ("orange", 24 * 3600), ("red", 26 * 3600)])
    b.panel("bargauge", "Certificate / CRL expiry", "Days left per certificate and CRL (alert < 21 days)",
            [q("(platform_cert_not_after_time_seconds - time()) / 86400", "{{name}}", instant=True)], w=8, unit="d",
            thresholds=[("red", None), ("orange", 7), ("green", 21)])
    b.panel("bargauge", "WireGuard last handshake", "How long ago did each peer connect (review after 30 days)?",
            [q("time() - platform_wireguard_peer_latest_handshake_time_seconds", "{{peer}}", instant=True)], w=8, unit="s",
            thresholds=[("green", None), ("orange", 7 * 86400), ("red", 30 * 86400)])
    return b


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for board in (gateway_waf(), hub(), postgres(), redis(), host()):
        path = OUT / f"{board.uid.removeprefix('platform-')}.json"
        path.write_text(json.dumps(board.json(), indent=2, sort_keys=True) + "\n")
        print(f"{path.name}: {len([p for p in board.panels if p['type'] != 'row'])} panels")


if __name__ == "__main__":
    main()
