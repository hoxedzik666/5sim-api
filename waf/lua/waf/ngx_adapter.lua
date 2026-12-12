-- OpenResty glue for the WAF v2 pipeline (INFRA_V2 sections 4, 6.9, 6.11, 6.12; contracts sections 4,
-- 5 and 8). The only module that calls ngx; the logic lives in waf.pipeline, waf.config and the pure
-- helpers in waf.adapter_util / waf.ngx_redis (unit-tested). Wiring (waf/conf/nginx.conf, public.conf):
--
--   init_by_lua_block         require("waf.ngx_adapter").init({ rules, apps, keys_dir, min_serial, ... })
--     master, once: read the image files (ruleset, apps.json, public keys, min_serial, Redis password),
--     compile the bootstrap config (config.from_image + pipeline.compile), check every regex with
--     ngx.re. A broken ruleset, apps.json, WAF_MODE or min_serial stops startup with an error. Forked
--     workers inherit the module state (read-only after init).
--   init_worker_by_lua_block  require("waf.ngx_adapter").init_worker()
--     per worker: config sync timer (every 1 s, picks up a snapshot accepted by worker 0 through the
--     waf_config generation counter); worker 0 only: Redis timer (every 1 s: flush the event and
--     payload queues; every POLL_INTERVAL s: GET waf:config:current, verify and swap).
--   access_by_lua_block       require("waf.ngx_adapter").access()
--     per request: build the request table, pipeline.decide in pcall (pipeline.fallback on error: fail
--     open except the unknown-host / deny-path guards), then either set $waf_upstream for proxy_pass
--     or write decision.response (bounded tarpit sleep first). No Redis call in the request path.
--   log_by_lua_block          require("waf.ngx_adapter").log()
--     per request: release the tarpit slot, pipeline.observe_response (404 burst), store errors to
--     the error log (rate-limited), event (schema 2) to the bounded queue for waf:events; the
--     `waf_event ` error-log line when Redis is not configured, down, or the queue is full.
--
-- Planes (ADR-018): init({ plane = "public" | "management" }), default public. Each gateway compiles
-- only its plane's apps from the shared registry/snapshot. The management gateway (mgmt-gateway, mTLS,
-- WireGuard peers only) differs in four ways: the client is the TCP peer (no Cloudflare in front, so
-- no CF-Connecting-IP and no CF-* headers are read); upstream names are not checked or used (its server
-- blocks proxy to fixed, lazily resolved targets); payload excerpts are never recorded (admin forms carry
-- passwords, PGP keys and sessions; events still carry rule ids and categories, never values); and the
-- inspected app is chosen from the host nginx routed to (`set $waf_mgmt_host <server_name>` per server),
-- never the client-controlled Host header, so a peer cannot pick an unregistered host to skip inspection.
-- The management plane can never lock the owner out of the panel that repairs it: a snapshot without
-- any management app is rejected (plane_empty, the previous config stays), and a server block whose
-- $waf_mgmt_host is not a plane=management app passes through uninspected (fail open, `waf:
-- mgmt_host_unregistered`) instead of the public plane's decoy. Its server blocks, the client-certificate
-- check and the address allow-list decide which hosts exist there; the WAF only observes them.
--
-- Per-request state lives in ngx.ctx.waf; module-level state is the compiled config (swapped
-- atomically by the timers), counters for rate-limited logging and timer bookkeeping.
-- Never logged: request values (headers, query, body), snapshot contents, the Redis password.
-- luacheck: globals ngx
local config = require "waf.config"
local deception = require "waf.deception"
local ed25519 = require "waf.ed25519"
local pipeline = require "waf.pipeline"
local util = require "waf.adapter_util"
local wjson = require "waf.json"
local ngx_redis = require "waf.ngx_redis"

-- cjson only when it can encode empty arrays as [] (OpenResty's lua-cjson fork: empty_array_mt); a
-- stock lua-cjson would turn empty `matches`/`signals` into {} and break the schema (event-sink types).
local ok_cjson, cjson = pcall(require, "cjson.safe")
local use_cjson = ok_cjson and type(cjson) == "table" and cjson.empty_array_mt ~= nil
local enc = use_cjson and cjson.encode or wjson.encode
local array_mt = use_cjson and cjson.empty_array_mt or wjson.array_mt

local M = {
  compiled = nil,        -- pipeline.compile result in use
  image = nil,           -- bootstrap compiled config (image files)
  image_ruleset = nil,   -- compiled image ruleset (snapshots with "rules": null)
  serial = nil,          -- serial of the accepted snapshot (nil = image config)
  applied_raw = nil,     -- envelope string the current config came from
  gen = nil,             -- waf_config generation this worker has seen
  mode = "monitor",
  plane = "public",      -- "public" (waf-gateway) or "management" (mgmt-gateway), ADR-018
  keys = {}, min_serial = 0,
  inspect_body = false, max_body = 16384,
  redis = nil,           -- { host, port, user, password } or nil (events: error-log line only)
  upstreams = nil,       -- set of nginx upstream names (ngx.upstream), nil when the module is missing
}

M.MAX_ARGS = 100             -- parsed query arguments; past it the raw query string is inspected
M.POLL_INTERVAL = 5
M.FLUSH_INTERVAL = 1
M.SYNC_INTERVAL = 1
M.CONFIG_KEY = "waf:config:current"
-- MAXLEN is the backstop for a stopped event-sink (which normally trims below its oldest pending entry).
-- Sized so both full streams fit waf-redis' maxmemory 200mb with room for the config key: measured
-- ~0.7 KiB per event entry, ~1 KiB per payload entry (256-byte excerpt) -> ~85 MB + ~50 MB.
-- Above it Redis would refuse writes (noeviction), which also blocks config publishing.
-- Worst case is larger: an event with event.MAX_MATCHES (64) matches is ~6.7 KB, so a sustained flood of such
-- requests while event-sink is stopped fills maxmemory near 30000 entries. RedisMemoryNearMax (85 %),
-- RedisRejectingWrites and WafEventSinkLag* fire before or at that point; the gateway keeps serving.
M.EVENTS_STREAM, M.EVENTS_MAXLEN = "waf:events", 120000
M.PAYLOADS_STREAM, M.PAYLOADS_MAXLEN = "waf:payloads", 50000
M.MAX_EVENTS = 5000          -- queued events (waf_queue, ~1 KB each)
M.MAX_PAYLOAD_IDS = 2000
M.BATCH = 200
M.MAX_BATCHES = 10           -- per tick: at most 2000 events
M.PAYLOAD_PUSH_INTERVAL = 60
M.REDIS_DOWN_TTL = 15
M.EVENT_LINES_PER_SEC = 50   -- per worker, fallback `waf_event` lines
M.ERR_LINES_PER_SEC = 5      -- per worker, store/evaluation errors
M.UNTRUSTED_LOG_EVERY = 60   -- seconds between ip_untrusted alerts per worker
M.REDIS_ERR_LOG_EVERY = 30
M.REJECT_RETRY = 60          -- a rejected snapshot is re-checked (and re-logged) at most this often
M.MAX_TARPIT_MS = deception.MAX_DELAY
-- Headers nginx already adds on every response of the public server (add_header ... always).
M.SKIP_RESPONSE_HEADERS = { ["x-content-type-options"] = true }

local event_budget, err_budget = {}, {}
local last_untrusted_log, last_redis_err_log = 0, 0
local ticking, last_poll, last_raw, rejected_at = false, 0, nil, nil

-- Request-phase log lines are written from a zero-delay timer: in access/log phase nginx appends the
-- request context to every error-log line (`request: "GET /path?query"`, the upstream URL, host), i.e.
-- query strings and /d/<token> links, and neither ngx.log nor ngx.errlog.raw_log can suppress it.
-- A timer has no request attached. When no timer can be created the line is dropped, never written
-- with request data. Callers are rate-limited (log_err / emit_line budgets), so timers stay few.
local function write_line(premature, level, msg)
  if premature then return end
  ngx.log(level, msg)
end

local function rlog(level, ...)
  local parts = { ... }
  for i = 1, #parts do parts[i] = tostring(parts[i]) end
  local ok = ngx.timer.at(0, write_line, level, table.concat(parts))
  return ok ~= nil
end
M.rlog = rlog

local function log_err(...)
  if util.log_allowed(err_budget, ngx.now(), M.ERR_LINES_PER_SEC) then rlog(ngx.ERR, ...) end
end

local function read_file(path)
  local f, err = io.open(path, "rb")
  if not f then return nil, err end
  local data = f:read("*a")
  f:close()
  return data
end

local function decode_file(path, what)
  local data, err = read_file(path)
  if not data then error("waf: cannot read " .. what .. " " .. path .. ": " .. tostring(err)) end
  local decoded = wjson.decode(data)
  if type(decoded) ~= "table" then error("waf: cannot parse " .. what .. " " .. path) end
  return decoded
end

-- ngx.re compile check for config.parse (a snapshot with a broken regex is rejected).
local function regex_check(pattern)
  local _, _, err = ngx.re.find("", pattern, "jo")
  if err then return nil, err end
  return true
end

-- Public key files: the key ids are listed one per line in <keys_dir>/keys.list (written at image
-- build from the *.pub files; no directory listing and no shell at runtime), each read from
-- <keys_dir>/<key_id>.pub. init phase only (blocking file IO is fine in the master during startup).
M.MAX_KEY_LIST = 64
local function read_key_files(dir)
  local files = {}
  if type(dir) ~= "string" or not dir:match("^/[%w/%._-]+$") then return files, "invalid keys_dir" end
  local list = read_file(dir .. "/keys.list")
  if not list then return files, "keys.list missing: no public keys loaded" end
  local n = 0
  for line in list:gmatch("[^\r\n]+") do
    local id = line:match("^%s*(.-)%s*$")
    if id ~= "" and id:sub(1, 1) ~= "#" then
      n = n + 1
      if n > M.MAX_KEY_LIST then return files, "keys.list has too many entries" end
      if id:match("^[%w][%w%._-]*$") and #id <= 64 then
        local data = read_file(dir .. "/" .. id .. ".pub")
        if data then files[id .. ".pub"] = data
        else ngx.log(ngx.ERR, "waf: keys: ", id, ".pub listed in keys.list but unreadable") end
      else
        ngx.log(ngx.ERR, "waf: keys: invalid key id in keys.list")
      end
    end
  end
  return files
end

local function stores()
  return { ratelimit = ngx.shared.waf_ratelimit, behavior = ngx.shared.waf_behavior,
           reputation = ngx.shared.waf_reputation,
           -- management plane: no payload excerpts (admin forms), see the header
           payloads = M.plane ~= "management" and ngx.shared.waf_payloads or nil,
           canaries = ngx.shared.waf_canaries }
end

-- init (master) -------------------------------------------------------------------------------------
function M.init(opts)
  opts = opts or {}
  local mode = opts.mode or os.getenv("WAF_MODE") or "monitor"
  if mode == "" then mode = "monitor" end
  if not pipeline.MODES[mode] then
    error("waf: invalid WAF_MODE " .. tostring(mode) .. " (monitor, deceive, challenge or enforce)")
  end
  M.mode = mode
  local plane = opts.plane or "public"
  if not require("waf.apps").PLANES[plane] then
    error("waf: invalid plane " .. tostring(plane) .. " (public or management)")
  end
  M.plane = plane

  local ruleset = decode_file(opts.rules or "/etc/openresty/waf/rules/core.json", "ruleset")
  local registry = decode_file(opts.apps or "/etc/openresty/waf/apps/apps.json", "apps registry")
  local cfg, reason = config.from_image(registry, ruleset, nil, M.plane)
  if not cfg then
    local detail = ""
    if reason == "apps_invalid" then
      local _, errs = require("waf.apps").validate(registry)
      detail = ": " .. table.concat(errs or {}, "; ")
    elseif reason == "rules_invalid" then
      local _, errs = require("waf.rules").compile(ruleset)
      detail = ": " .. table.concat(type(errs) == "table" and errs or {}, "; ")
    end
    error("waf: invalid image config (" .. tostring(reason) .. ")" .. detail)
  end
  for _, r in ipairs(cfg.ruleset.rules) do
    if r.operator == "regex" then  -- compile every PCRE once at startup: a bad regex must fail loudly
      local ok, rerr = regex_check(r.value)
      if not ok then error("waf: invalid regex in " .. tostring(r.id) .. ": " .. tostring(rerr)) end
    end
  end
  local compiled, cerr = pipeline.compile(cfg)
  if not compiled then error("waf: " .. tostring(cerr)) end
  M.image, M.compiled, M.image_ruleset = compiled, compiled, cfg.ruleset

  -- Public keys and min_serial (contract section 5). No key -> every snapshot is rejected
  -- (unknown_key) and the image files stay the config.
  local files, lerr = read_key_files(opts.keys_dir or "/etc/openresty/waf/keys")
  if lerr then ngx.log(ngx.ERR, "waf: keys: ", lerr) end
  local keys, kerrs = config.load_keys(files)
  for _, e in ipairs(kerrs) do ngx.log(ngx.ERR, "waf: keys: ", e) end
  M.keys = keys
  local min_path = opts.min_serial or "/etc/openresty/waf/keys/min_serial"
  local min_text = read_file(min_path)
  if min_text then
    local n, merr = config.parse_min_serial(min_text)
    if not n then error("waf: invalid " .. min_path .. " (" .. tostring(merr) .. ")") end
    M.min_serial = n
  else
    ngx.log(ngx.WARN, "waf: ", min_path, " missing, min_serial = 0")
    M.min_serial = 0
  end
  local nkeys = 0
  for _ in pairs(keys) do nkeys = nkeys + 1 end
  if M.plane == "management" and #compiled.apps.apps == 0 then
    ngx.log(ngx.ERR, "waf: the image registry has no plane=management app: management hosts pass uninspected",
      " until a snapshot with one is published (ADR-018)")
  end

  M.inspect_body = opts.inspect_body == true
  M.max_body = tonumber(opts.max_body) or 16384

  -- waf-redis (contract sections 2 and 4). The password is read once, here; never logged.
  local host = os.getenv("WAF_REDIS_HOST")
  if host and host ~= "" then
    local r = { host = host, port = tonumber(os.getenv("WAF_REDIS_PORT") or "") or ngx_redis.DEFAULT_PORT,
                user = os.getenv("WAF_REDIS_USER") or "gateway" }
    local pfile = os.getenv("WAF_REDIS_PASSWORD_FILE")
    if pfile and pfile ~= "" then
      local pw = util.strip_line(read_file(pfile))
      if pw and pw ~= "" then r.password = pw
      else ngx.log(ngx.ERR, "waf: WAF_REDIS_PASSWORD_FILE unreadable or empty; Redis disabled (events go to the error log)") end
    end
    if r.password or not pfile or pfile == "" then M.redis = r end
  end

  local ed_ok, ed_err = ed25519.available()
  if not ed_ok then
    ngx.log(ngx.ERR, "waf: ed25519 verifier unavailable (", tostring(ed_err),
      "): signed config snapshots cannot be accepted, the image config stays in use")
  end
  ngx.log(ngx.NOTICE, "waf: image config loaded: plane=", M.plane, " mode=", M.mode, " apps=", tostring(compiled.apps_version),
    " ruleset=", tostring(compiled.ruleset_version), " keys=", nkeys, " min_serial=", M.min_serial,
    " redis=", M.redis and "on" or "off", " ed25519=", ed_ok and "on" or "off")
end

-- Config swap ---------------------------------------------------------------------------------------
local function check_upstreams(compiled)
  if not M.upstreams then return true end
  local missing = util.unknown_upstreams(compiled.apps, M.upstreams)
  return #missing == 0, missing
end

local function parse_snapshot(raw, last_serial)
  local cfg, reason = config.parse(raw, { keys = M.keys, now = ngx.time(), last_serial = last_serial,
    min_serial = M.min_serial, image_rules = M.image_ruleset, regex_check = regex_check, plane = M.plane })
  if not cfg then return nil, reason end
  local compiled, cerr = pipeline.compile(cfg)
  if not compiled then return nil, "compile_failed", cerr end
  if not check_upstreams(compiled) then return nil, "upstream_unknown" end
  return compiled
end

local function use(compiled, raw, gen)
  M.compiled, M.serial, M.applied_raw, M.gen = compiled, compiled.serial, raw, gen
end

-- Every worker: adopt the snapshot worker 0 stored in waf_config.
local function sync_config(premature)
  if premature then return end
  local dict = ngx.shared.waf_config
  if not dict then return end
  local gen = dict:get("gen")
  if gen == nil or gen == M.gen then return end
  local raw = dict:get("envelope")
  if raw == nil or raw == M.applied_raw then M.gen = gen; return end
  local compiled, reason = parse_snapshot(raw, M.serial)
  M.gen = gen
  if not compiled then
    ngx.log(ngx.ERR, "waf: config_rejected ", reason, " (worker ", ngx.worker.id(), ")")
    return
  end
  use(compiled, raw, gen)
end

-- Worker 0: poll waf:config:current.
local function poll_config(red, now)
  last_poll = now
  local raw, gerr = ngx_redis.get(red, M.CONFIG_KEY, ngx.null)
  if gerr then return gerr end
  if raw == nil then return nil end                           -- no snapshot published yet
  if raw == last_raw and (rejected_at == nil or now - rejected_at < M.REJECT_RETRY) then return nil end
  last_raw, rejected_at = raw, nil
  local dict = ngx.shared.waf_config
  if raw == M.applied_raw or (dict and raw == dict:get("envelope")) then return nil end
  local compiled, reason = parse_snapshot(raw, M.serial)
  if not compiled then
    rejected_at = now
    ngx.log(ngx.ERR, "waf: config_rejected ", reason)
    return nil
  end
  if not dict then
    ngx.log(ngx.ERR, "waf: config_rejected no_config_dict")
    return nil
  end
  local ok, serr = dict:set("envelope", raw)
  if not ok then
    rejected_at = now
    ngx.log(ngx.ERR, "waf: config_rejected store_failed ", tostring(serr))
    return nil
  end
  dict:set("serial", compiled.serial)
  local gen = dict:incr("gen", 1, 0)
  use(compiled, raw, gen)
  local cleared, errs = pipeline.apply_ip_clear(compiled, stores(), ngx.time())
  for _, e in ipairs(errs) do log_err("waf: store_error ip_clear ", e) end
  -- WARN, not NOTICE: error_log is at warn, and acceptance must be visible in the logs.
  ngx.log(ngx.WARN, "waf: config_accepted serial=", compiled.serial, " apps=", tostring(compiled.apps_version),
    " ruleset=", tostring(compiled.ruleset_version), " ip_cleared=", cleared)
  return nil
end

-- Worker 0: queues -> streams.
local function flush_events(red, q)
  for _ = 1, M.MAX_BATCHES do
    local items = util.queue_pop(q, "e", M.BATCH)
    if #items == 0 then return nil end
    local res = ngx_redis.xadd_batch(red, M.EVENTS_STREAM, M.EVENTS_MAXLEN, "e", items)
    if res.conn_err then
      local dropped = util.queue_requeue(q, "e", items, M.MAX_EVENTS)
      if dropped > 0 then q:incr("dropped_events", dropped, 0) end
      return res.conn_err
    end
    if res.failed > 0 then log_err("waf: redis_error xadd events failed=", res.failed, " ", res.cmd_err or "") end
    if #items < M.BATCH then return nil end
  end
  return nil
end

local function flush_payloads(red, q)
  local pdict = ngx.shared.waf_payloads
  if not pdict then return nil end
  local ids = util.queue_pop(q, "p", M.BATCH)
  if #ids == 0 then return nil end
  local entries = {}
  for i = 1, #ids do
    local e = util.payload_entry(pdict:get("p:" .. ids[i]), wjson.decode, enc)
    if e then entries[#entries + 1] = e end
  end
  local res = ngx_redis.xadd_batch(red, M.PAYLOADS_STREAM, M.PAYLOADS_MAXLEN, "p", entries)
  if res.conn_err then
    util.queue_requeue(q, "p", ids, M.MAX_PAYLOAD_IDS)
    return res.conn_err
  end
  if res.failed > 0 then log_err("waf: redis_error xadd payloads failed=", res.failed, " ", res.cmd_err or "") end
  return nil
end

local function redis_down(err)
  local dict = ngx.shared.waf_config
  if dict then dict:set("redis_down", true, M.REDIS_DOWN_TTL) end
  local now = ngx.now()
  if now - last_redis_err_log >= M.REDIS_ERR_LOG_EVERY then
    last_redis_err_log = now
    ngx.log(ngx.ERR, "waf: redis_error ", tostring(err), " (config: keeping the current one; events: error log)")
  end
end

local function redis_tick(premature)
  if premature or ticking then return end
  ticking = true
  local ok, perr = pcall(function()
    local now = ngx.now()
    local q = ngx.shared.waf_queue
    local need_poll = now - last_poll >= M.POLL_INTERVAL
    local has_work = need_poll or (q and ((q:llen("e") or 0) > 0 or (q:llen("p") or 0) > 0))
    if not has_work then return end
    local red, err = ngx_redis.connect(M.redis, require("resty.redis"))
    if not red then return redis_down(err) end
    local ferr
    if need_poll then ferr = poll_config(red, now) end
    if not ferr and q then ferr = flush_events(red, q) end
    if not ferr and q then ferr = flush_payloads(red, q) end
    if ferr then
      red:close()
      return redis_down(ferr)
    end
    ngx_redis.release(red, M.redis)
    local dict = ngx.shared.waf_config
    if dict then dict:delete("redis_down") end
    local dropped = q and q:get("dropped_events")
    if type(dropped) == "number" and dropped > 0 then
      q:incr("dropped_events", -dropped, 0)
      ngx.log(ngx.ERR, "waf: events_dropped ", dropped, " (queue full or Redis unavailable)")
    end
  end)
  ticking = false
  if not ok then log_err("waf: timer_error ", ngx_redis.short(perr)) end
end

-- init_worker ---------------------------------------------------------------------------------------
function M.init_worker()
  local wid = ngx.worker.id()
  local ok_up, upstream = pcall(require, "ngx.upstream")
  if M.plane == "management" then
    -- Upstream names are labels on this plane: the server blocks own the targets (ADR-018).
    M.upstreams = nil
  elseif ok_up and type(upstream) == "table" and upstream.get_upstreams then
    local set = {}
    for _, name in ipairs(upstream.get_upstreams()) do set[name] = true end
    M.upstreams = set
    if wid == 0 and M.image then
      local ok, missing = check_upstreams(M.image)
      if not ok then
        ngx.log(ngx.ERR, "waf: upstream_unknown in the image apps.json for app(s) ", table.concat(missing, ","),
          ": requests for them get 502")
      end
    end
  elseif wid == 0 then
    -- Without it upstream names in apps.json / snapshots are not checked against upstreams.conf; the
    -- image build fails on this line (waf/docker/Dockerfile), so it should never appear at runtime.
    ngx.log(ngx.ERR, "waf: ngx.upstream unavailable: upstream names in the config are not checked")
  end
  if wid == 0 and not ed25519.available() then
    ngx.log(ngx.ERR, "waf: ed25519 verifier unavailable: signed config snapshots cannot be accepted")
  end
  ngx.timer.at(0, sync_config)
  ngx.timer.every(M.SYNC_INTERVAL, sync_config)
  if wid == 0 and M.redis then
    if not pcall(require, "resty.redis") then
      ngx.log(ngx.ERR, "waf: resty.redis not available; Redis disabled")
      return
    end
    ngx.timer.at(0, redis_tick)
    ngx.timer.every(M.FLUSH_INTERVAL, redis_tick)
  end
end

-- access --------------------------------------------------------------------------------------------
-- skip_cf: CF-* headers are not read (untrusted peer, or the management plane with no Cloudflare).
local function request_table(headers, skip_cf, host)
  local body
  if M.inspect_body and pipeline.wants_body(M.compiled) then
    local len = util.content_length(headers["content-length"])
    if len and len > 0 and len <= M.max_body then
      ngx.req.read_body()
      body = ngx.req.get_body_data()          -- nil when nginx spooled the body to a file
    end
  end
  local cf = {}
  if not skip_cf then
    cf.country, cf.ray = headers["cf-ipcountry"], headers["cf-ray"]
    cf.threat_score = tonumber(headers["cf-threat-score"])
  end
  -- More than MAX_ARGS arguments: nginx returns the first MAX_ARGS and "truncated". The raw query string
  -- (bounded by the request line, large_client_header_buffers) is then inspected as well, so a payload
  -- placed after MAX_ARGS padding arguments is not skipped (waf.inspectors args_overflow).
  local args, args_err = ngx.req.get_uri_args(M.MAX_ARGS)
  local overflow = nil
  if args_err == "truncated" then overflow = ngx.var.args end
  return { method = ngx.req.get_method(), uri = ngx.var.request_uri, args = args, args_overflow = overflow,
           headers = headers, client_ip = ngx.var.remote_addr, host = host, body = body, cf = cf }
end

local function write_response(resp)
  ngx.status = resp.status
  for _, h in ipairs(util.response_headers(resp.headers, deception.ALLOWED_HEADERS, M.SKIP_RESPONSE_HEADERS)) do
    ngx.header[h[1]] = h[2]
  end
  local body = type(resp.body) == "string" and resp.body or ""
  ngx.header["Content-Length"] = #body
  ngx.print(body)
  return ngx.exit(ngx.HTTP_OK)
end

local function plain(status, text, extra)
  ngx.status = status
  ngx.header["Content-Type"] = "text/plain; charset=utf-8"
  ngx.header["Cache-Control"] = "no-store"
  if extra then for k, v in pairs(extra) do ngx.header[k] = v end end
  ngx.header["Content-Length"] = #text
  ngx.print(text)
  return ngx.exit(ngx.HTTP_OK)
end

function M.access()
  local compiled = M.compiled
  if not compiled then
    -- init() errors on a broken image config, so this means init did not run: fail open is impossible
    -- without a route table.
    log_err("waf: config not loaded, refusing request")
    return plain(503, "Service Unavailable\n", { ["Retry-After"] = "30" })
  end
  local var = ngx.var
  local headers = ngx.req.get_headers(100)
  -- Management plane: the client is the TCP peer (a WireGuard address); nothing sits in front of it.
  local direct = M.plane == "management"
  -- The inspected host identity. Public plane: the client Host (the gateway serves by Host; unknown
  -- Host -> decoy). Management plane: the server block nginx actually routed to, read from the
  -- per-server `set $waf_mgmt_host <server_name>`, NEVER the client-controlled Host header -- otherwise
  -- an mTLS peer could send an unregistered Host, skip inspection (fail open) and still be proxied to
  -- the fixed upstream. No silent fallback to the client Host on this plane.
  local host_id
  if direct then host_id = var.waf_mgmt_host else host_id = var.host end
  if direct and (not host_id or host_id == "" or not require("waf.apps").match(compiled.apps, host_id)) then
    -- nginx already decided the host exists (it routed here); this only triggers on a management
    -- server block that did not set $waf_mgmt_host to a plane=management app, i.e. a config gap.
    log_err("waf: mgmt_host_unregistered (fail open; set $waf_mgmt_host to a plane=management app host)")
    return
  end
  local untrusted = (not direct) and util.ip_untrusted(var.remote_addr, var.realip_remote_addr,
                                                       headers["cf-connecting-ip"])
  local request = request_table(headers, untrusted or direct, host_id)
  local st = stores()
  local tarpit = ngx.shared.waf_tarpit
  local pre_ck = (not untrusted) and util.client_key(request.client_ip) or nil
  local t_active, t_ip = util.tarpit_counts(tarpit, pre_ck)
  local ok, decision = pcall(pipeline.decide, request, compiled, {
    now = ngx.now(), global_mode = M.mode, stores = st, ip_untrusted = untrusted,
    tarpit_active = t_active, tarpit_ip_active = t_ip, tarpit_cap = deception.DEFAULT_TARPIT_CAP })
  if not ok then
    log_err("waf: evaluation_error ", ngx_redis.short(decision), " (fail open, guards kept)")
    local fok, fd = pcall(pipeline.fallback, request, compiled)
    if not fok then
      log_err("waf: fallback_error ", ngx_redis.short(fd))
      return plain(503, "Service Unavailable\n", { ["Retry-After"] = "30" })
    end
    decision = fd
  end
  local w = { request = request, decision = decision }
  ngx.ctx.waf = w
  var.waf_app, var.waf_action = decision.app, decision.action

  if decision.route == "proxy" then
    local up = decision.upstream
    if type(up) ~= "string" or (M.upstreams and not M.upstreams[up]) then
      log_err("waf: upstream_unknown app=", decision.app)
      return plain(502, "Bad Gateway\n")
    end
    local app = compiled.apps.by_id[decision.app]
    local body_kb = app and type(app.limits) == "table" and app.limits.body_kb
    if body_kb then
      local len = util.content_length(request.headers["content-length"])
      if len and len > body_kb * 1024 then
        w.status_reason = "body_too_large"
        return plain(413, "Request Entity Too Large\n")
      end
    end
    var.waf_upstream = up
    return
  end

  local resp = decision.response
  if type(resp) ~= "table" then
    resp = deception.respond({ profile = "default", seed = 0 })
  end
  local delay = tonumber(resp.delay_ms) or 0
  if delay > 0 and tarpit then
    local token = util.tarpit_enter(tarpit, decision.client_key, deception.DEFAULT_TARPIT_CAP, deception.PER_IP_TARPITS)
    if token then
      w.tarpit = token
      ngx.sleep(math.min(delay, M.MAX_TARPIT_MS) / 1000)
    end
  end
  return write_response(resp)
end

-- log -----------------------------------------------------------------------------------------------
local function emit_line(json)
  if util.log_allowed(event_budget, ngx.now(), M.EVENT_LINES_PER_SEC) then
    rlog(ngx.WARN, "waf_event ", json)
  end
end

function M.log()
  local w = ngx.ctx.waf
  if not w then return end
  local d = w.decision
  if w.tarpit then
    util.tarpit_leave(ngx.shared.waf_tarpit, w.tarpit)
    w.tarpit = nil
  end
  local status = ngx.status
  local compiled = M.compiled
  if not d.fallback and compiled then
    local ok, added, oerr = pcall(pipeline.observe_response, compiled, d, status, {
      now = ngx.now(), stores = { behavior = ngx.shared.waf_behavior, reputation = ngx.shared.waf_reputation },
      request = w.request })
    if not ok then log_err("waf: observe_error ", ngx_redis.short(added))
    elseif oerr then log_err("waf: store_error ", oerr) end
  end
  for i = 1, #(d.store_errors or {}) do log_err("waf: store_error ", d.store_errors[i]) end
  if d.response_error then log_err("waf: response_error ", d.response_error) end
  if d.ip_untrusted and not d.allowlisted then
    local now = ngx.now()
    if now - last_untrusted_log >= M.UNTRUSTED_LOG_EVERY then
      last_untrusted_log = now
      rlog(ngx.ERR, "waf: ip_untrusted real-IP did not apply (no CF-Connecting-IP from the trusted proxy): ",
        "client not scored, no reputation, no per-client rate limit")
    end
  end

  if not util.event_wanted(d) then return end
  local ok, e = pcall(pipeline.event, w.request, d, { ts = ngx.now(), request_id = ngx.var.request_id,
    array_mt = array_mt, status = status })
  if not ok then log_err("waf: event_error ", ngx_redis.short(e)); return end
  local json = enc(e)
  if type(json) ~= "string" then log_err("waf: event_error encode failed"); return end

  local q = ngx.shared.waf_queue
  if not (M.redis and q) then return emit_line(json) end
  local pushed, perr = util.queue_push(q, "e", json, M.MAX_EVENTS)
  if not pushed then
    q:incr("dropped_events", 1, 0)
    log_err("waf: event_queue ", perr)
    emit_line(json)
  elseif ngx.shared.waf_config and ngx.shared.waf_config:get("redis_down") then
    emit_line(json)
  end
  local ids = d.payload_ids
  for i = 1, math.min(#(ids or {}), 16) do
    if util.payload_push_due(q, ids[i], M.PAYLOAD_PUSH_INTERVAL) then
      local okp, pe = util.queue_push(q, "p", ids[i], M.MAX_PAYLOAD_IDS)
      if not okp then log_err("waf: payload_queue ", pe) end
    end
  end
end

return M
