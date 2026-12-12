-- Request pipeline for WAF v2 (INFRA_V2 sections 3, 4, 6.3-6.8, 6.11). Pure Lua 5.1 / LuaJIT: the
-- adapter builds the request table, passes ngx.shared dicts as stores, and acts on the decision.
--
--   compile(cfg) -> compiled | nil, err
--     cfg from waf.config.parse (signed snapshot) or waf.config.from_image (bootstrap files).
--
--   decide(request, compiled, ctx) -> decision                  (access phase)
--     request = { method, uri (with query), args = {name = value | {values}},
--                 args_overflow = raw query string when args holds only the first N (waf.inspectors),
--                 headers = {lowercase
--                 name = value | {values}}, client_ip, host, body (string or nil),
--                 cf = { country = CF-IPCountry, ray = CF-Ray } }
--     ctx = { now = epoch seconds (required), global_mode = WAF_MODE (monitor|deceive|challenge|enforce,
--             default monitor; applies to apps without `mode`),
--             stores = { ratelimit, behavior, reputation, payloads, canaries } (each optional;
--                        ngx.shared.DICT-like, see STORES below),
--             tarpit_active = tarpits running on this node, tarpit_ip_active = tarpits for this client,
--             tarpit_cap = node cap (default waf.deception 50); missing counters -> no tarpit,
--             ip_untrusted = true when real-IP resolution did not apply (CF-Connecting-IP missing or not
--                            from cloudflared): no allowlist, no per-client rate limit, no reputation }
--     decision = {
--       app            app id, "default" for an unknown Host
--       mode           monitor | deceive | challenge | enforce (app mode or global_mode)
--       route          "proxy" | "decoy" | "deny" | "honest429"   (anything but proxy: write `response`)
--       action         allow | log | deceive | challenge | block    (event field)
--       would          monitor mode only: allow | deceive | challenge (what deceive mode would do)
--       upstream       app.upstream when route == "proxy", else nil
--       response       route ~= "proxy": { status, headers, body, delay_ms, profile, canaries,
--                      canary_hashes[, err] } (waf.deception.respond shape; 403 for enforce blocks)
--       deception_profile  response.profile when a response was generated
--       matches        { {id, category, score, stage, target} }  (no values, no names)
--       skipped, score, score_total, recommended   as waf.core
--       signals        { "honeypot" | "canary" | "scanner" | "ratelimit" | "404-burst" }
--       reputation     { score, state } BEFORE this request
--       payload_ids    payload-cache fingerprints recorded for this request
--       ratelimited, allowlisted, never_deceive, ip_untrusted   booleans
--       not_public     true when route is deny because the path is outside public_paths
--       client_key     "<ipv4>" or "<first four hextets>::/64" (nil when the client IP is unusable);
--                      use it for tarpit counters
--       store_errors   short strings (log them as "waf: store_error ..."; the request fails open)
--       response_error deception template fallback reason or nil
--       ruleset_version, config_serial (0 for image config)
--     }
--
--   observe_response(compiled, decision, status, ctx) -> added_signals, err      (log phase)
--     ctx = { now, stores = { behavior, reputation }, request = the request given to decide }
--     Counts distinct 404 paths per client on proxied responses and on the deny route (deny_paths and
--     paths outside public_paths: deterministic per path, so no feedback loop; decoys for unknown
--     hosts or attacks are not counted); at BURST_404.threshold distinct
--     paths within BURST_404.window seconds the client gets the "404-burst" reputation signal (once per
--     window) and "404-burst" is appended to decision.signals.
--
--   event(request, decision, ctx) -> schema 2 event table (waf.event.build); ctx = { ts, request_id,
--     array_mt, status }
--   fallback(request, compiled) -> decision   no stores, no scoring: unknown host -> decoy, deny path or
--     path outside public_paths -> deny, anything else -> proxy. For the adapter when decide() raised (fail open, guards kept).
--   wants_body(compiled) -> bool              false while settings.under_attack (body inspection off)
--   apply_ip_clear(compiled, stores, now) -> cleared, errs   run once per accepted config (timer):
--     deletes the reputation entry (and behaviour flag) of every settings.ip_clear {ip, at} not yet
--     applied; marker "clr:<ip>:<at>" in the reputation store, CLEAR_MARK_TTL.
--
-- STORES (keys are prefixed and bounded; client keys come from waf.reputation.key, never raw input):
--   ratelimit   incr(key, 1, 0, ttl)          "rl:<app>:<client>" (window RATE_WINDOW), "rlg:<client>"
--   behavior    get, incr, add(key, v, ttl)   "flagged:<client>" (waf.ratelimit), "f4:<client>:<fp>",
--                                             "f4n:<client>" (404-burst)
--   reputation  get, set(key, v, ttl), delete "rep:<client>" (waf.reputation), "clr:<ip>:<at>"
--   payloads    get, set                      "p:<fingerprint>" (waf.payload_cache)
--   canaries    get, set                      "c:<fingerprint>" = 1, CANARY_TTL
--
-- Policy (INFRA_V2 6.3): only VALIDATED rules change route or action and only they raise reputation;
-- experimental matches are scored into score_total and recorded (fingerprint only) but never act.
--   unknown host            decoy "default" (404), never proxied, in every mode
--   deny_paths              deny: decoy "default" (404), never proxied, in every mode, even allowlisted
--   outside public_paths    same as deny_paths when the app's public_paths is non-empty ("/" = root
--                           only, "x/" = prefix, else exact; waf.apps.path_public); decision.not_public
--                           = true. Empty/absent public_paths: no restriction (only deny_paths apply)
--   allowlisted client      proxy; no reputation, no rate limit, no payload recording
--   monitor                 proxy always; action log when deceive mode would act or score recommends
--   deceive                 decoy when the validated recommendation is not allow, reputation is
--                           confirmed (or suspicious with a validated match), or a honeypot/canary signal
--                           fired; rate limit -> cheap-429 (honest) or soft-200 (decoy) per app
--                           (under_attack: limits halved and always cheap-429)
--   challenge / enforce     rate limit or challenge -> honest 429; block or reputation confirmed -> 403
--                           (challenge mode: block downgraded to 429)
--   never_deceive paths     never a decoy: honest 429 instead (monitor: proxy)
-- Failure policy: store errors fail open (clean reputation, request allowed, error in store_errors);
-- invalid ctx (no now, unknown global_mode, no compiled config) is a programmer error -> error().
local apps = require "waf.apps"
local core = require "waf.core"
local deception = require "waf.deception"
local event = require "waf.event"
local fingerprint = require "waf.fingerprint"
local payload_cache = require "waf.payload_cache"
local ratelimit = require "waf.ratelimit"
local reputation = require "waf.reputation"
local scoring = require "waf.scoring"

local M = {}

local find, sub, lower, match = string.find, string.sub, string.lower, string.match
local floor = math.floor

M.MODES = { monitor = true, deceive = true, challenge = true, enforce = true }
M.RATE_WINDOW = 1
M.CANARY_TTL = 7 * 86400
M.MAX_CANARY_LOOKUPS = 16
M.MAX_PAYLOAD_RECORDS = 8
M.BURST_404 = { threshold = 20, window = 60 }
M.CLEAR_MARK_TTL = 30 * 86400
M.MAX_HEADER_VALUE = 8192
M.SCANNER_CATEGORIES = { scanner = true, fuzzing = true }

local ACTION_FOR_ROUTE = { proxy = "allow", decoy = "deceive", deny = "deceive", honest429 = "challenge" }

-- Helpers -------------------------------------------------------------------------------------------
local function add_err(d, err)
  if err and #d.store_errors < 16 then d.store_errors[#d.store_errors + 1] = sub(tostring(err), 1, 160) end
end

local function scall(store, method, ...)
  local fn = type(store) == "table" and store[method]
  if type(fn) ~= "function" then return nil, "store has no " .. method end
  local ok, v, err = pcall(fn, store, ...)
  if not ok then return nil, "store " .. method .. " failed" end
  return v, err
end

local function first_string(v)
  if type(v) == "table" then v = v[1] end
  if type(v) ~= "string" then return nil end
  if #v > M.MAX_HEADER_VALUE then v = sub(v, 1, M.MAX_HEADER_VALUE) end
  return v
end

local function path_of(uri)
  local p = match(uri, "^[^?#]*") or "/"
  if #p > 2048 then p = sub(p, 1, 2048) end
  return p
end

local function round2(x)
  if type(x) ~= "number" or x ~= x then return 0 end
  return floor(x * 100 + 0.5) / 100
end

local function sanitize(r)
  if type(r) ~= "table" then r = {} end
  local cf = type(r.cf) == "table" and r.cf or {}
  return { method = type(r.method) == "string" and r.method or "",
           uri = type(r.uri) == "string" and r.uri or "/",
           args = type(r.args) == "table" and r.args or {},
           args_overflow = type(r.args_overflow) == "string" and r.args_overflow or nil,
           headers = type(r.headers) == "table" and r.headers or {},
           client_ip = type(r.client_ip) == "string" and r.client_ip or nil,
           host = type(r.host) == "string" and r.host or nil,
           body = type(r.body) == "string" and r.body or nil,
           cf = { country = cf.country, ray = cf.ray,
                  threat_score = tonumber(cf.threat_score) } }
end

local function client_key_of(ip)
  local key = reputation.key(ip)
  if not key then return nil end
  return sub(key, #reputation.KEY_PREFIX + 1)
end

local function new_decision(compiled)
  return { app = "default", mode = "monitor", route = "proxy", action = "allow", matches = {}, skipped = {},
           score = 0, score_total = 0, recommended = "allow", signals = {}, reputation = { score = 0, state = "clean" },
           payload_ids = {}, ratelimited = false, allowlisted = false, never_deceive = false, ip_untrusted = false,
           not_public = false,
           store_errors = {}, ruleset_version = compiled.ruleset_version, config_serial = compiled.serial or 0 }
end

local function forbidden()
  return { status = 403, profile = "forbidden", delay_ms = 0, canaries = {}, canary_hashes = {},
           headers = { ["Content-Type"] = "text/plain; charset=utf-8", ["Cache-Control"] = "no-store",
                       ["X-Content-Type-Options"] = "nosniff" },
           body = "Forbidden\n" }
end

-- compile -------------------------------------------------------------------------------------------
function M.compile(cfg)
  if type(cfg) ~= "table" then return nil, "pipeline: cfg must be a table" end
  if type(cfg.apps) ~= "table" or type(cfg.apps.exact) ~= "table" or type(cfg.apps.by_id) ~= "table" then
    return nil, "pipeline: cfg.apps must be a compiled registry (waf.apps.compile)"
  end
  local rs = cfg.ruleset
  if type(rs) ~= "table" or type(rs.rules) ~= "table" or type(rs.thresholds) ~= "table" or type(rs.category_caps) ~= "table" then
    return nil, "pipeline: cfg.ruleset must be a compiled ruleset (waf.rules.compile)"
  end
  local s = cfg.settings
  if type(s) ~= "table" or type(s.ip_allow_compiled) ~= "table" or type(s.payload_ttl) ~= "number" then
    return nil, "pipeline: cfg.settings must come from waf.config"
  end
  return { apps = cfg.apps, ruleset = rs, settings = s, serial = cfg.serial, source = cfg.source or "image",
           expires_at = cfg.expires_at, ruleset_version = rs.version, apps_version = cfg.apps.version }
end

function M.wants_body(compiled)
  return not (type(compiled) == "table" and type(compiled.settings) == "table" and compiled.settings.under_attack)
end

-- Canary lookups --------------------------------------------------------------------------------------
-- Returns true when a FAKE-... token in s hashes to a recorded canary. budget = { n } lookups left.
local function canary_hit(store, s, budget)
  if type(s) ~= "string" or not find(s, deception.CANARY_PREFIX, 1, true) then return false end
  local hashes = deception.canary_candidates(s)
  for i = 1, #hashes do
    if budget[1] <= 0 then return false end
    budget[1] = budget[1] - 1
    local v = scall(store, "get", "c:" .. hashes[i])
    if v then return true end
  end
  return false
end

local function find_canary(store, req, budget)
  if canary_hit(store, first_string(req.headers.authorization), budget) then return "authorization" end
  if canary_hit(store, req.body, budget) then return "body" end
  if canary_hit(store, req.uri, budget) then return "uri" end
  local n = 0
  for _, v in pairs(req.args) do
    n = n + 1
    if n > 100 or budget[1] <= 0 then break end
    if type(v) == "table" then
      for i = 1, math.min(#v, 10) do
        if canary_hit(store, v[i], budget) then return "args" end
      end
    elseif canary_hit(store, v, budget) then return "args" end
  end
  return nil
end

-- Routing -------------------------------------------------------------------------------------------
-- What deceive mode does: "proxy" | "decoy" | "honest429", and the response kind.
local function deceive_outcome(st)
  if st.limited then
    if st.never_deceive then return "honest429", "never-deceive" end
    if st.under_attack or st.app.ratelimit_profile ~= "soft-200" then return "honest429", "cheap-429" end
    return "decoy", "soft-200"
  end
  if st.rules_hostile or st.rep_hostile or st.signal_hostile then
    if st.never_deceive then return "honest429", "never-deceive" end
    return "decoy", nil
  end
  return "proxy", nil
end

local function enforce_outcome(st, mode)
  if st.limited or st.recommended == "challenge" then return "honest429", "challenge" end
  if st.recommended == "block" or st.rep_state == "confirmed" then
    if mode == "challenge" then return "honest429", "challenge" end
    return "deny", "block"
  end
  return "proxy", "allow"
end

local function make_response(d, kind, st, ctx, settings)
  local tarpit = settings.tarpit and not settings.under_attack
  local rctx = { app = st.app, path = st.path, seed = st.seed, input = st.input, category = st.category,
                 signals = d.signals, tarpit_cap = ctx.tarpit_cap,
                 tarpit_active = tarpit and ctx.tarpit_active or nil,
                 tarpit_ip_active = tarpit and ctx.tarpit_ip_active or nil }
  if kind == "never-deceive" then rctx.never_deceive = true
  elseif kind ~= nil then rctx.profile = kind end
  local r = deception.respond(rctx)
  if r.err then d.response_error = sub(tostring(r.err), 1, 120) end
  return r
end

local function record_canaries(d, store, resp)
  if type(store) ~= "table" or type(resp.canary_hashes) ~= "table" then return end
  for i = 1, math.min(#resp.canary_hashes, 8) do
    local h = resp.canary_hashes[i]
    if type(h) == "string" then
      local ok, err = scall(store, "set", "c:" .. h, 1, M.CANARY_TTL)
      if not ok then add_err(d, "canaries: " .. tostring(err or "set failed")) end
    end
  end
end

local function finish_matches(d, matches)
  for i = 1, #matches do
    local m = matches[i]
    d.matches[i] = { id = m.id, category = m.category, score = m.score, stage = m.stage, target = m.target }
  end
end

-- decide --------------------------------------------------------------------------------------------
function M.decide(request, compiled, ctx)
  if type(compiled) ~= "table" or type(compiled.ruleset) ~= "table" or type(compiled.settings) ~= "table" then
    error("pipeline: compiled config required (pipeline.compile)")
  end
  if type(ctx) ~= "table" or type(ctx.now) ~= "number" or ctx.now ~= ctx.now then
    error("pipeline: ctx.now must be a number")
  end
  local global_mode = ctx.global_mode or "monitor"
  if not M.MODES[global_mode] then error("pipeline: unknown global_mode " .. tostring(global_mode)) end
  local now, settings = ctx.now, compiled.settings
  local stores = type(ctx.stores) == "table" and ctx.stores or {}
  local req = sanitize(request)
  local d = new_decision(compiled)

  local app = apps.match(compiled.apps, req.host)
  local app_id = app and app.id or "default"
  d.app = app_id
  d.mode = app and app.mode or global_mode

  local ck = (not ctx.ip_untrusted) and client_key_of(req.client_ip) or nil
  d.client_key, d.ip_untrusted = ck, ck == nil
  local allowlisted = false
  if ck then
    allowlisted = reputation.allowlisted(req.client_ip, settings.ip_allow_compiled)
      or (app ~= nil and type(app.allowlist_compiled) == "table" and reputation.allowlisted(req.client_ip, app.allowlist_compiled))
  end
  d.allowlisted = allowlisted
  local tracked = ck ~= nil and not allowlisted       -- reputation, rate limits, behaviour, canaries

  -- 1. Inspection (validated and experimental rules; only validated ones can act).
  local matches, skipped, values = core.inspect(req, compiled.ruleset, { app = app_id, skip_body = settings.under_attack })
  d.skipped = skipped
  local any_validated, top, top_score, rule_weight, honeypot, scanner = false, nil, -1, 0, false, false
  for i = 1, #matches do
    local m = matches[i]
    if m.stage == "validated" then
      any_validated = true
      if m.score > top_score then top, top_score = i, m.score end
      if m.category == "honeypot" then honeypot = true
      elseif M.SCANNER_CATEGORIES[m.category] then scanner = true
      else rule_weight = rule_weight + m.score end
    end
  end

  local bonus = 0
  if tracked and stores.behavior then
    local ok, b = pcall(ratelimit.behavior_bonus, stores.behavior, ck, compiled.ruleset.behavior)
    if ok then bonus = b else add_err(d, "behavior: get failed") end
    if any_validated then
      if not pcall(ratelimit.mark_flagged, stores.behavior, ck, compiled.ruleset.behavior) then
        add_err(d, "behavior: incr failed")
      end
    end
  end
  d.score, d.score_total = scoring.aggregate(matches, compiled.ruleset, bonus)
  d.recommended = scoring.recommend(d.score, compiled.ruleset.thresholds)

  -- 2. Reputation before this request.
  local rep_state = "clean"
  if tracked and type(stores.reputation) == "table" then
    local r = reputation.get(stores.reputation, req.client_ip, now)
    if r.err then add_err(d, r.err) end
    d.reputation = { score = round2(r.score), state = r.state }
    rep_state = r.state
  end

  -- 3. Rate limits (app limit per client, global limit per client).
  local limited = false
  if tracked and type(stores.ratelimit) == "table" then
    local rps = app and type(app.limits) == "table" and app.limits.rps
    if type(rps) == "number" and rps >= 1 then
      local limit = rps
      if settings.under_attack then limit = math.max(1, floor(rps / 2)) end
      local ok, allowed, _, err = pcall(ratelimit.check, stores.ratelimit, "rl:" .. app_id .. ":" .. ck, limit, M.RATE_WINDOW)
      if not ok then add_err(d, "ratelimit: check failed")
      else
        if err then add_err(d, "ratelimit: " .. tostring(err)) end
        if not allowed then limited = true end
      end
    end
    local g = settings.global_ratelimit
    if type(g) == "table" then
      local ok, allowed, _, err = pcall(ratelimit.check, stores.ratelimit, "rlg:" .. ck, g.limit, g.window)
      if not ok then add_err(d, "ratelimit: check failed")
      else
        if err then add_err(d, "ratelimit: " .. tostring(err)) end
        if not allowed then limited = true end
      end
    end
  end
  d.ratelimited = limited

  -- 4. Signals (validated rules, canaries, rate limit) -> reputation.
  local site = first_string(req.headers["sec-fetch-site"])
  if site and #site > 32 then site = "cross-site" end   -- oversized value: treat as untrusted
  local rep_signals, canary_pos = {}, nil
  if tracked and type(stores.canaries) == "table" then
    canary_pos = find_canary(stores.canaries, req, { M.MAX_CANARY_LOOKUPS })
  end
  if tracked then
    if honeypot then
      rep_signals[#rep_signals + 1] = { name = "honeypot", sec_fetch_site = site }
      d.signals[#d.signals + 1] = "honeypot"
    end
    if scanner then
      rep_signals[#rep_signals + 1] = { name = "scanner" }
      d.signals[#d.signals + 1] = "scanner"
    end
    if canary_pos then
      rep_signals[#rep_signals + 1] = { name = "canary", position = canary_pos, sec_fetch_site = site }
      d.signals[#d.signals + 1] = "canary"
    end
    if rule_weight > 0 then rep_signals[#rep_signals + 1] = { name = "rule", weight = rule_weight, stage = "validated" } end
    if limited then
      rep_signals[#rep_signals + 1] = { name = "ratelimit" }
      d.signals[#d.signals + 1] = "ratelimit"
    end
    -- Fingerprint signals (CF threat score, empty UA): amplify reputation but do not drive routing.
    local fp_sigs = fingerprint.analyze(req)
    for i = 1, #fp_sigs do rep_signals[#rep_signals + 1] = fp_sigs[i] end
    if #rep_signals > 0 and type(stores.reputation) == "table" then
      local r = reputation.observe(stores.reputation, req.client_ip, rep_signals, now)
      if r.err then add_err(d, r.err) end
    end
  end

  -- 5. Route.
  local path = path_of(req.uri)
  local st = { app = app or {}, path = path, limited = limited, under_attack = settings.under_attack,
               recommended = d.recommended, rep_state = rep_state,
               rules_hostile = d.recommended ~= "allow",
               rep_hostile = rep_state == "confirmed" or (rep_state == "suspicious" and any_validated),
               signal_hostile = honeypot or canary_pos ~= nil,
               category = top and matches[top].category or nil, input = top and values[top] or nil,
               seed = deception.seed(app_id, path, req.client_ip, floor(now / 86400)) }
  st.never_deceive = app ~= nil and apps.never_deceive(app, req.uri)
  d.never_deceive = st.never_deceive

  local route, kind, action
  local denied = app ~= nil and apps.path_denied(app, req.uri)
  local public = app ~= nil and not denied and apps.path_public(app, req.uri)
  if not app then
    route, kind, action = "decoy", "default", "deceive"
    if d.mode == "monitor" then d.would = "deceive" end
  elseif denied or not public then
    route, kind, action = "deny", "default", "deceive"
    d.not_public = not denied
    if d.mode == "monitor" then d.would = "deceive" end
  elseif allowlisted then
    route, action = "proxy", "allow"
    if d.mode == "monitor" then d.would = "allow" end
  elseif d.mode == "monitor" then
    local would_route = deceive_outcome(st)
    d.would = ACTION_FOR_ROUTE[would_route]
    route = "proxy"
    action = (d.would ~= "allow" or d.recommended ~= "allow" or limited) and "log" or "allow"
  elseif d.mode == "deceive" then
    route, kind = deceive_outcome(st)
    action = ACTION_FOR_ROUTE[route]
  else
    route, action = enforce_outcome(st, d.mode)
    if route == "honest429" then kind = st.never_deceive and "never-deceive" or "cheap-429" end
  end
  d.route, d.action = route, action

  if route == "proxy" then
    d.upstream = app and app.upstream or nil
  elseif action == "block" then
    d.response = forbidden()
    d.deception_profile = d.response.profile
  else
    d.response = make_response(d, kind, st, ctx, settings)
    d.deception_profile = d.response.profile
    record_canaries(d, stores.canaries, d.response)
  end

  -- 6. Payload cache (never for allowlisted clients; experimental matches keep fingerprints only).
  if not allowlisted and type(stores.payloads) == "table" then
    local seen = {}
    for i = 1, math.min(#matches, M.MAX_PAYLOAD_RECORDS) do
      local m = matches[i]
      local id, err = payload_cache.record(stores.payloads, m, values[i],
        { app = app_id, client_ip = ck and req.client_ip or nil, name = m.name, ttl = settings.payload_ttl }, now)
      if id and not seen[id] then seen[id] = true; d.payload_ids[#d.payload_ids + 1] = id end
      if err then add_err(d, err) end
    end
  end

  finish_matches(d, matches)
  return d
end

-- observe_response ------------------------------------------------------------------------------------
function M.observe_response(compiled, decision, status, ctx)
  local added = {}
  if type(decision) ~= "table" or status ~= 404 or (decision.route ~= "proxy" and decision.route ~= "deny")
      or decision.allowlisted
      or type(decision.client_key) ~= "string" then
    return added
  end
  ctx = type(ctx) == "table" and ctx or {}
  local stores = type(ctx.stores) == "table" and ctx.stores or {}
  local store, request = stores.behavior, type(ctx.request) == "table" and ctx.request or {}
  if type(store) ~= "table" or type(ctx.now) ~= "number" or type(request.uri) ~= "string" then return added end
  local cfg = M.BURST_404
  local ck = decision.client_key
  local nkey = "f4n:" .. ck
  local count = scall(store, "get", nkey)
  if type(count) == "number" and count >= cfg.threshold then return added end   -- fired this window
  local fp = payload_cache.fingerprint(path_of(request.uri))
  local fresh, aerr = scall(store, "add", "f4:" .. ck .. ":" .. fp, 1, cfg.window)
  if not fresh then
    if aerr and aerr ~= "exists" then return added, "behavior: " .. tostring(aerr) end
    return added                                                      -- path already counted
  end
  local n, ierr = scall(store, "incr", nkey, 1, 0, cfg.window)
  if not n then return added, "behavior: " .. tostring(ierr or "incr failed") end
  if n ~= cfg.threshold then return added end
  added[1] = "404-burst"
  if type(decision.signals) == "table" then decision.signals[#decision.signals + 1] = "404-burst" end
  if type(stores.reputation) == "table" then
    local r = reputation.observe(stores.reputation, request.client_ip, { "404-burst" }, ctx.now)
    if r.err then return added, r.err end
  end
  return added
end

-- event / fallback / ip_clear -------------------------------------------------------------------------
function M.event(request, decision, ctx)
  return event.build(type(request) == "table" and request or {}, decision, ctx)
end

function M.fallback(request, compiled)
  local req = sanitize(request)
  local d = new_decision(type(compiled) == "table" and compiled or {})
  d.fallback = true
  local app = type(compiled) == "table" and apps.match(compiled.apps, req.host) or nil
  d.app = app and app.id or "default"
  local seed = deception.seed(d.app, path_of(req.uri), req.client_ip, 0)
  if not app then
    d.route, d.action = "decoy", "deceive"
  elseif apps.path_denied(app, req.uri) or not apps.path_public(app, req.uri) then
    d.route, d.action = "deny", "deceive"
  else
    d.upstream = app.upstream
    return d
  end
  d.response = deception.respond({ profile = "default", seed = seed })
  d.deception_profile = d.response.profile
  return d
end

function M.apply_ip_clear(compiled, stores, now)
  local errs, cleared = {}, 0
  local list = type(compiled) == "table" and type(compiled.settings) == "table" and compiled.settings.ip_clear
  stores = type(stores) == "table" and stores or {}
  local rep = stores.reputation
  if type(list) ~= "table" or type(rep) ~= "table" then return 0, errs end
  for i = 1, math.min(#list, 1000) do
    local e = list[i]
    local key = type(e) == "table" and reputation.key(e.ip)
    if key and type(e.at) == "number" then
      local mark = "clr:" .. sub(key, #reputation.KEY_PREFIX + 1) .. ":" .. string.format("%d", e.at)
      local done = scall(rep, "get", mark)
      if not done then
        local _, derr = scall(rep, "delete", key)
        if derr then errs[#errs + 1] = "reputation: " .. tostring(derr)
        else
          if type(stores.behavior) == "table" then
            scall(stores.behavior, "delete", "flagged:" .. sub(key, #reputation.KEY_PREFIX + 1))
          end
          local ok, serr = scall(rep, "set", mark, 1, M.CLEAR_MARK_TTL)
          if not ok then errs[#errs + 1] = "reputation: " .. tostring(serr or "set failed") end
          cleared = cleared + 1
        end
      end
    end
  end
  return cleared, errs
end

return M
