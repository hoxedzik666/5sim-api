-- waf.pipeline: routes per mode, never_deceive, rate limits, under_attack, allowlists, experimental
-- rules, unknown hosts, deny paths, signals/reputation, canaries, payloads, 404 bursts, events.
local config = require "waf.config"
local json = require "waf.json"
local pipeline = require "waf.pipeline"
local rep = require "waf.reputation"
local T = {}

local NOW = 1765100000

-- Fake ngx.shared.DICT: get, set, incr(key, v, init, init_ttl), add, delete. Optionally broken.
local function store()
  local d = { data = {}, ttl = {}, calls = 0 }
  function d:get(k) self.calls = self.calls + 1; return self.data[k] end
  function d:set(k, v, ttl) self.calls = self.calls + 1; self.data[k] = v; self.ttl[k] = ttl; return true end
  function d:incr(k, v, init, ttl)
    self.calls = self.calls + 1
    if self.data[k] == nil then
      if init == nil then return nil, "not found" end
      self.data[k] = init; self.ttl[k] = ttl
    end
    self.data[k] = self.data[k] + v
    return self.data[k]
  end
  function d:add(k, v, ttl)
    self.calls = self.calls + 1
    if self.data[k] ~= nil then return false, "exists" end
    self.data[k] = v; self.ttl[k] = ttl; return true
  end
  function d:delete(k) self.calls = self.calls + 1; self.data[k] = nil end
  return d
end
local function broken()
  local b = {}
  for _, m in ipairs({ "get", "set", "incr", "add", "delete" }) do b[m] = function() error("no memory") end end
  return b
end
local function stores()
  return { ratelimit = store(), behavior = store(), reputation = store(), payloads = store(), canaries = store() }
end

local RULES = { schema = 1, version = "pipe-1", thresholds = { challenge = 10, block = 20 },
  category_caps = { scanner = 10 },
  rules = {
    { id = "WAF-0101", version = 1, stage = "validated", category = "sqli", description = "union select validated",
      targets = { "args" }, operator = "contains", value = "union select", score = 20 },
    { id = "WAF-0102", version = 1, stage = "validated", category = "sqli", description = "low score sqli marker",
      targets = { "args" }, operator = "contains", value = "sleep(", score = 12 },
    { id = "WAF-0103", version = 1, stage = "validated", category = "sqli", description = "tiny score sqli marker",
      targets = { "args" }, operator = "contains", value = "--x", score = 2 },
    { id = "WAF-0201", version = 1, stage = "validated", category = "honeypot", description = "honeypot dotenv path",
      targets = { "uri" }, operator = "contains", value = "/.env", score = 20 },
    { id = "WAF-0301", version = 1, stage = "validated", category = "scanner", description = "scanner user agent",
      targets = { "user_agent" }, operator = "contains", value = "sqlmap", score = 5 },
    { id = "WAF-0401", version = 1, stage = "experimental", category = "xss", description = "experimental script tag",
      targets = { "args" }, operator = "contains", value = "<script", score = 50 },
    { id = "WAF-0501", version = 1, stage = "validated", category = "rce", description = "only for the enf app",
      targets = { "args" }, operator = "contains", value = "only-enf", score = 20, apps = { "enf" } },
  } }

local function app(id, host, over)
  local a = { id = id, hosts = { host }, upstream = id .. "_up", never_deceive = { "/d/" }, deny_paths = { "/admin" },
              limits = { rps = 2 } }
  for k, v in pairs(over or {}) do a[k] = v end
  return a
end
local function registry()
  return { schema = 1, version = "apps-1", apps = {
    app("hub", "shop.example.com", { mode = "deceive" }),
    app("mon", "mon.example.com", { mode = "monitor" }),
    app("enf", "enf.example.com", { mode = "enforce" }),
    app("soft", "soft.example.com", { mode = "deceive", ratelimit_profile = "soft-200" }),
    app("glob", "glob.example.com", {}),
    app("allow", "allow.example.com", { mode = "enforce", allowlist = { "198.51.100.0/24" } }),
  } }
end
local function compiled(settings)
  local cfg = assert(config.from_image(registry(), RULES, settings or {}))
  return assert(pipeline.compile(cfg))
end
local function req(host, uri, over)
  local r = { method = "GET", host = host, uri = uri, args = {}, headers = { ["user-agent"] = "Mozilla/5.0" },
              client_ip = "203.0.113.7", cf = { country = "PL", ray = "8c1f2e3d4a5b6c7d-WAW" } }
  local q = uri:match("%?(.*)$")
  if q then
    for k, v in q:gmatch("([^&=]+)=([^&]*)") do r.args[k] = v:gsub("%%20", " ") end
  end
  for k, v in pairs(over or {}) do r[k] = v end
  return r
end
local function ctx(st, over)
  local c = { now = NOW, global_mode = "monitor", stores = st or stores() }
  for k, v in pairs(over or {}) do c[k] = v end
  return c
end
local function decide(r, c, settings) return pipeline.decide(r, compiled(settings), c or ctx()) end
local function has(list, v) for _, x in ipairs(list or {}) do if x == v then return true end end return false end

-- compile ------------------------------------------------------------------------------------------------
function T.compile_rejects_unprepared_config(t)
  t.eq((pipeline.compile(nil)), nil)
  t.eq((pipeline.compile({ apps = registry(), ruleset = RULES, settings = {} })), nil, "raw tables are not compiled")
  local cfg = assert(config.from_image(registry(), RULES))
  local c = assert(pipeline.compile(cfg))
  t.eq(c.ruleset_version, "pipe-1"); t.eq(c.serial, nil); t.eq(c.source, "image")
end

function T.programmer_errors_raise(t)
  t.raises(function() pipeline.decide(req("shop.example.com", "/"), nil, ctx()) end, "compiled config")
  t.raises(function() pipeline.decide(req("shop.example.com", "/"), compiled(), { global_mode = "monitor" }) end, "ctx.now")
  t.raises(function() decide(req("shop.example.com", "/"), ctx(nil, { global_mode = "block" })) end, "unknown global_mode")
end

-- unknown host / deny paths ---------------------------------------------------------------------------
function T.unknown_host_gets_default_decoy_never_proxied(t)
  for _, mode in ipairs({ "monitor", "deceive", "enforce" }) do
    for _, host in ipairs({ "evil.example.net", "", "203.0.113.1" }) do
      local d = decide(req(host, "/wp-login.php"), ctx(nil, { global_mode = mode }))
      t.eq(d.app, "default"); t.eq(d.route, "decoy"); t.eq(d.upstream, nil)
      t.eq(d.response.status, 404); t.eq(d.deception_profile, "default"); t.eq(d.action, "deceive")
    end
  end
  local d = decide(req(nil, "/"), ctx())
  t.eq(d.app, "default"); t.eq(d.route, "decoy")
end

function T.deny_paths_are_never_proxied_in_any_mode(t)
  for _, host in ipairs({ "shop.example.com", "mon.example.com", "enf.example.com", "glob.example.com" }) do
    for _, uri in ipairs({ "/admin", "/admin/users?x=1", "/ADMIN", "//admin", "/x/../admin", "/%61dmin" }) do
      local d = decide(req(host, uri))
      t.eq(d.route, "deny", host .. uri); t.eq(d.upstream, nil); t.eq(d.response.status, 404)
    end
  end
  -- even an allowlisted client
  local d = decide(req("allow.example.com", "/admin", { client_ip = "198.51.100.9" }))
  t.eq(d.allowlisted, true); t.eq(d.route, "deny")
end

-- monitor ---------------------------------------------------------------------------------------------
function T.monitor_always_proxies_and_reports_would(t)
  local d = decide(req("mon.example.com", "/search?q=1%20union%20select%201"))
  t.eq(d.mode, "monitor"); t.eq(d.route, "proxy"); t.eq(d.upstream, "mon_up"); t.eq(d.response, nil)
  t.eq(d.action, "log"); t.eq(d.would, "deceive"); t.eq(d.recommended, "block")
  local clean = decide(req("mon.example.com", "/products"))
  t.eq(clean.action, "allow"); t.eq(clean.would, "allow"); t.eq(clean.route, "proxy")
end

function T.monitor_never_deceive_path_just_proxies(t)
  local d = decide(req("mon.example.com", "/d/tok/claim?q=union%20select"))
  t.eq(d.route, "proxy"); t.eq(d.never_deceive, true); t.eq(d.would, "challenge"); t.eq(d.action, "log")
end

-- deceive ---------------------------------------------------------------------------------------------
function T.deceive_serves_decoy_for_validated_recommendation(t)
  local d = decide(req("shop.example.com", "/search?q=1%20union%20select%201"))
  t.eq(d.mode, "deceive"); t.eq(d.route, "decoy"); t.eq(d.action, "deceive"); t.eq(d.upstream, nil)
  t.eq(d.deception_profile, "sql-stable"); t.eq(d.response.status, 200)
  t.ok(not d.response.body:find("union", 1, true), "decoy does not echo the payload")
  local clean = decide(req("shop.example.com", "/search?q=shoes"))
  t.eq(clean.route, "proxy"); t.eq(clean.action, "allow"); t.eq(clean.upstream, "hub_up"); t.eq(clean.would, nil)
end

function T.never_deceive_path_gets_honest_429_not_a_decoy(t)
  local d = decide(req("shop.example.com", "/d/AbCtoken/claim?q=1%20union%20select"))
  t.eq(d.route, "honest429"); t.eq(d.action, "challenge"); t.eq(d.response.status, 429)
  t.eq(d.deception_profile, "never-deceive"); t.ok(d.response.headers["Retry-After"])
  t.eq(d.response.delay_ms, 0)
end

function T.experimental_rules_never_change_route_or_reputation(t)
  for _, host in ipairs({ "shop.example.com", "enf.example.com", "mon.example.com" }) do
    local st = stores()
    local d = decide(req(host, "/?q=%3Cscript%3Ealert(1)", { args = { q = "<script>alert(1)" } }), ctx(st))
    t.eq(d.route, "proxy", host); t.eq(d.action, "allow", host); t.eq(d.score, 0); t.eq(d.score_total, 50)
    t.eq(d.matches[1].stage, "experimental"); t.eq(#d.signals, 0)
    t.eq(next(st.reputation.data), nil, "no reputation entry from an experimental match")
    t.eq(next(st.behavior.data), nil, "no behaviour flag from an experimental match")
  end
end

function T.rules_with_apps_filter_run_only_for_those_apps(t)
  t.eq(decide(req("enf.example.com", "/?q=only-enf")).action, "block")
  t.eq(#decide(req("shop.example.com", "/?q=only-enf")).matches, 0)
end

-- enforce / challenge ---------------------------------------------------------------------------------
function T.enforce_blocks_and_challenges_with_validated_rules(t)
  local d = decide(req("enf.example.com", "/?q=union%20select"))
  t.eq(d.route, "deny"); t.eq(d.action, "block"); t.eq(d.response.status, 403); t.eq(d.upstream, nil)
  local c = decide(req("enf.example.com", "/?q=sleep(5)"))
  t.eq(c.recommended, "challenge"); t.eq(c.route, "honest429"); t.eq(c.action, "challenge"); t.eq(c.response.status, 429)
  local ok = decide(req("enf.example.com", "/?q=--x"))
  t.eq(ok.route, "proxy"); t.eq(ok.action, "allow")
end

function T.global_mode_applies_to_apps_without_mode(t)
  local r = req("glob.example.com", "/?q=union%20select")
  t.eq(decide(r, ctx(nil, { global_mode = "monitor" })).route, "proxy")
  t.eq(decide(r, ctx(nil, { global_mode = "deceive" })).route, "decoy")
  t.eq(decide(r, ctx(nil, { global_mode = "enforce" })).action, "block")
  local ch = decide(r, ctx(nil, { global_mode = "challenge" }))
  t.eq(ch.action, "challenge"); t.eq(ch.response.status, 429)
end

-- rate limits / under attack ----------------------------------------------------------------------------
function T.ratelimit_cheap_429_soft_200_and_never_deceive(t)
  local st = stores()
  local c = compiled()
  local function run(host, uri) return pipeline.decide(req(host, uri), c, ctx(st)) end
  run("shop.example.com", "/"); run("shop.example.com", "/")
  local d = run("shop.example.com", "/")
  t.eq(d.ratelimited, true); t.eq(d.route, "honest429"); t.eq(d.deception_profile, "cheap-429"); t.eq(d.response.status, 429)
  t.ok(has(d.signals, "ratelimit"))
  run("soft.example.com", "/"); run("soft.example.com", "/")
  local s = run("soft.example.com", "/")
  t.eq(s.route, "decoy"); t.eq(s.deception_profile, "soft-200"); t.eq(s.response.status, 200)
  run("soft.example.com", "/d/x/claim")
  local nd = run("soft.example.com", "/d/x/claim")
  t.eq(nd.ratelimited, true); t.eq(nd.route, "honest429"); t.eq(nd.deception_profile, "never-deceive")
  -- counters are per app and per client
  t.eq(pipeline.decide(req("shop.example.com", "/", { client_ip = "203.0.113.8" }), c, ctx(st)).ratelimited, false)
  local mon = stores()
  for _ = 1, 3 do d = pipeline.decide(req("mon.example.com", "/"), c, ctx(mon)) end
  t.eq(d.ratelimited, true); t.eq(d.route, "proxy"); t.eq(d.action, "log"); t.eq(d.would, "challenge")
end

function T.under_attack_halves_limits_forces_cheap_429_and_disables_tarpit_and_body(t)
  local c = compiled({ under_attack = true })
  local st = stores()
  t.eq(pipeline.decide(req("soft.example.com", "/"), c, ctx(st)).ratelimited, false)
  local d = pipeline.decide(req("soft.example.com", "/"), c, ctx(st))
  t.eq(d.ratelimited, true, "rps 2 halved to 1"); t.eq(d.deception_profile, "cheap-429")
  t.eq(pipeline.wants_body(c), false); t.eq(pipeline.wants_body(compiled()), true)
  local body = pipeline.decide(req("shop.example.com", "/x", { body = "x", args = {} }), c, ctx())
  t.eq(#body.matches, 0)
  local hp = pipeline.decide(req("shop.example.com", "/.env"), c, ctx(nil, { tarpit_active = 0, tarpit_ip_active = 0 }))
  t.eq(hp.response.delay_ms, 0, "tarpit off under attack")
end

function T.global_ratelimit_counts_across_apps(t)
  local c = compiled({ global_ratelimit = { limit = 2, window = 60 } })
  local st = stores()
  pipeline.decide(req("shop.example.com", "/"), c, ctx(st))
  pipeline.decide(req("enf.example.com", "/"), c, ctx(st))
  local d = pipeline.decide(req("mon.example.com", "/"), c, ctx(st))
  t.eq(d.ratelimited, true)
  local u = pipeline.decide(req("unknown.example.net", "/"), c, ctx(st))
  t.eq(u.ratelimited, true, "unknown hosts count against the global limit"); t.eq(u.route, "decoy")
end

-- allowlist / untrusted ip --------------------------------------------------------------------------------
function T.allowlisted_clients_skip_reputation_ratelimit_and_payloads(t)
  local c = compiled({ ip_allow = { "192.0.2.0/24" } })
  for _, case in ipairs({ { "allow.example.com", "198.51.100.20" }, { "enf.example.com", "192.0.2.5" } }) do
    local st = stores()
    local d
    for _ = 1, 5 do d = pipeline.decide(req(case[1], "/.env?q=union%20select", { client_ip = case[2] }), c, ctx(st)) end
    t.eq(d.allowlisted, true); t.eq(d.route, "proxy"); t.eq(d.action, "allow"); t.eq(d.ratelimited, false)
    t.eq(#d.payload_ids, 0); t.eq(#d.signals, 0)
    t.ok(#d.matches > 0, "matches are still reported for visibility")
    t.eq(next(st.reputation.data), nil); t.eq(next(st.payloads.data), nil); t.eq(next(st.ratelimit.data), nil)
  end
end

function T.untrusted_client_ip_disables_allowlist_and_reputation(t)
  local st = stores()
  local d = decide(req("allow.example.com", "/.env", { client_ip = "198.51.100.20" }), ctx(st, { ip_untrusted = true }))
  t.eq(d.ip_untrusted, true); t.eq(d.allowlisted, false); t.eq(d.client_key, nil)
  t.eq(next(st.reputation.data), nil); t.eq(next(st.ratelimit.data), nil)
  t.eq(d.action, "block", "rules still apply")
  local bad = decide(req("shop.example.com", "/", { client_ip = "not-an-ip" }), ctx(st))
  t.eq(bad.ip_untrusted, true); t.eq(bad.route, "proxy")
end

-- signals, reputation, canaries ---------------------------------------------------------------------------
function T.honeypot_signal_decoys_and_raises_reputation(t)
  local st = stores()
  local d = decide(req("shop.example.com", "/.env", { headers = { ["sec-fetch-site"] = "none" } }), ctx(st))
  t.eq(d.route, "decoy"); t.eq(d.deception_profile, "honeypot-env"); t.ok(has(d.signals, "honeypot"))
  t.eq(d.reputation.state, "clean", "reputation reported BEFORE the request")
  local r = rep.get(st.reputation, "203.0.113.7", NOW)
  t.ok(r.score >= 150, "honeypot weight applied: " .. r.score)
  -- cross-site embed: poisoning guard keeps the weight at 10
  local st2 = stores()
  decide(req("shop.example.com", "/.env", { client_ip = "203.0.113.50", headers = { ["sec-fetch-site"] = "cross-site" } }), ctx(st2))
  local r2 = rep.get(st2.reputation, "203.0.113.50", NOW)
  t.ok(r2.score >= 10 and r2.score < 60, "cross-site honeypot weight: " .. r2.score)
end

function T.served_canaries_are_recorded_and_reuse_confirms(t)
  local st = stores()
  local c = compiled()
  local first = pipeline.decide(req("shop.example.com", "/.env", { client_ip = "203.0.113.60" }), c, ctx(st))
  t.ok(#first.response.canaries > 0, "honeypot-env carries canaries")
  for _, h in ipairs(first.response.canary_hashes) do
    t.eq(st.canaries.data["c:" .. h], 1); t.eq(st.canaries.ttl["c:" .. h], pipeline.CANARY_TTL)
  end
  -- another client replays a canary in the Authorization header
  local token = first.response.canaries[1]
  local replay = pipeline.decide(req("shop.example.com", "/api", { client_ip = "203.0.113.61",
    headers = { authorization = "Bearer " .. token } }), c, ctx(st))
  t.ok(has(replay.signals, "canary")); t.eq(replay.route, "decoy", "canary signal decoys in deceive mode")
  t.eq(rep.get(st.reputation, "203.0.113.61", NOW).state, "confirmed")
  -- confirmed: every later request is a decoy (deceive) / 403 (enforce)
  t.eq(pipeline.decide(req("shop.example.com", "/products", { client_ip = "203.0.113.61" }), c, ctx(st)).route, "decoy")
  local e = pipeline.decide(req("enf.example.com", "/products", { client_ip = "203.0.113.61" }), c, ctx(st))
  t.eq(e.action, "block"); t.eq(e.reputation.state, "confirmed")
  -- a canary in the URL is only canary-url (not confirmed)
  pipeline.decide(req("shop.example.com", "/x?k=" .. token, { client_ip = "203.0.113.62" }), c, ctx(st))
  t.ok(rep.get(st.reputation, "203.0.113.62", NOW).state ~= "confirmed")
end

function T.suspicious_reputation_decoys_only_with_a_validated_match(t)
  local st = stores()
  rep.observe(st.reputation, "203.0.113.70", { { name = "rule", weight = 80 } }, NOW)
  local c = compiled()
  local clean = pipeline.decide(req("shop.example.com", "/products", { client_ip = "203.0.113.70" }), c, ctx(st))
  t.eq(clean.reputation.state, "suspicious"); t.eq(clean.route, "proxy")
  local low = pipeline.decide(req("shop.example.com", "/?q=--x", { client_ip = "203.0.113.70" }), c, ctx(st))
  t.eq(low.recommended, "allow"); t.eq(low.route, "decoy", "suspicious + validated match -> decoy")
end

function T.scanner_signal_is_raised(t)
  local st = stores()
  local d = decide(req("shop.example.com", "/", { headers = { ["user-agent"] = "sqlmap/1.7" } }), ctx(st))
  t.ok(has(d.signals, "scanner")); t.eq(d.route, "proxy", "score 5 alone does not act")
  t.eq(rep.get(st.reputation, "203.0.113.7", NOW).score, 40)
end

-- payloads ------------------------------------------------------------------------------------------------
function T.payloads_recorded_with_names_and_configured_ttl(t)
  local st = stores()
  local d = decide(req("mon.example.com", "/s?q=1%20union%20select%202"), ctx(st), { payload_ttl = 7200 })
  t.eq(#d.payload_ids, 1)
  local raw = st.payloads.data["p:" .. d.payload_ids[1]]
  local entry = assert(json.decode(raw))
  t.eq(entry.rule, "WAF-0101"); t.eq(entry.app, "mon"); t.ok(entry.excerpt_b64, "validated match keeps an excerpt")
  t.eq(st.payloads.ttl["p:" .. d.payload_ids[1]], 7200)
  t.eq(d.matches[1].name, nil, "argument names never leave the pipeline")
  -- a credential-named argument is never recorded
  local p = decide(req("mon.example.com", "/s", { args = { password = "1 union select 2" } }), ctx(stores()))
  t.eq(#p.payload_ids, 0); t.eq(p.matches[1].id, "WAF-0101")
  -- experimental: fingerprint only
  local st3 = stores()
  local x = decide(req("mon.example.com", "/s", { args = { q = "<script>" } }), ctx(st3))
  local xe = assert(json.decode(st3.payloads.data["p:" .. x.payload_ids[1]]))
  t.eq(xe.excerpt_b64, nil); t.eq(xe.stage, "experimental")
end

-- failure behaviour ---------------------------------------------------------------------------------------
function T.broken_stores_fail_open_with_errors_reported(t)
  local st = { ratelimit = broken(), behavior = broken(), reputation = broken(), payloads = broken(), canaries = broken() }
  local d = decide(req("enf.example.com", "/products?q=1", { headers = { authorization = "Bearer FAKE-AAAAAAAAAAAAAAAA" } }), ctx(st))
  t.eq(d.route, "proxy"); t.eq(d.action, "allow"); t.ok(#d.store_errors > 0)
  local h = decide(req("shop.example.com", "/.env?q=union%20select"), ctx(st))
  t.eq(h.route, "decoy", "hostile request still decoyed with broken stores"); t.ok(#h.store_errors > 0)
  local nostores = decide(req("shop.example.com", "/?q=union%20select"), { now = NOW, global_mode = "monitor" })
  t.eq(nostores.route, "decoy")
end

function T.hostile_request_shapes_never_raise(t)
  local c = compiled()
  local shapes = {
    nil, {}, { host = 42, uri = {}, args = "x", headers = "y" },
    { host = "shop.example.com", uri = "/" .. string.rep("a", 100000), args = { q = string.rep("u", 100000) } },
    { host = "shop.example.com", uri = "/?a=1", args = { a = { "1", { "nested" }, true } },
      headers = { ["sec-fetch-site"] = { "none", "cross-site" }, authorization = { "FAKE-x" }, ["user-agent"] = 5 } },
    { host = "SHOP.EXAMPLE.COM.:8080", uri = "/d/" .. string.rep("%", 5000), client_ip = string.rep("1", 5000),
      cf = { country = "<script>", ray = string.rep("z", 500) } },
  }
  for i = 1, #shapes + 1 do
    local ok, d = pcall(pipeline.decide, shapes[i], c, ctx())
    t.ok(ok, "shape " .. i .. " raised: " .. tostring(d))
    t.ok(d.route == "proxy" or d.route == "decoy" or d.route == "deny" or d.route == "honest429")
    local okev, e = pcall(pipeline.event, shapes[i], d, { ts = 1, array_mt = json.array_mt })
    t.ok(okev, "event " .. i .. " raised: " .. tostring(e))
    t.ok(pcall(json.encode, e))
  end
end

function T.tarpit_respects_settings_and_counters(t)
  local on = decide(req("shop.example.com", "/.env"), ctx(nil, { tarpit_active = 0, tarpit_ip_active = 0 }))
  t.ok(on.response.delay_ms >= 500 and on.response.delay_ms <= 3000, "honeypot tarpit " .. on.response.delay_ms)
  t.eq(decide(req("shop.example.com", "/.env"), ctx()).response.delay_ms, 0, "no counters -> no tarpit")
  local off = decide(req("shop.example.com", "/.env"), ctx(nil, { tarpit_active = 0, tarpit_ip_active = 0 }), { tarpit = false })
  t.eq(off.response.delay_ms, 0)
end

-- observe_response ------------------------------------------------------------------------------------------
function T.distinct_404_burst_raises_signal_once(t)
  local st = stores()
  st.ratelimit = nil                         -- isolate the 404-burst weight from rate-limit signals
  local c = compiled()
  local fired = 0
  local last
  for i = 1, 25 do
    local r = req("mon.example.com", "/missing-" .. i)
    last = pipeline.decide(r, c, ctx(st))
    local added = pipeline.observe_response(c, last, 404, { now = NOW, stores = st, request = r })
    if added[1] == "404-burst" then fired = fired + 1; t.eq(i, pipeline.BURST_404.threshold) end
    -- repeating a path does not count
    pipeline.observe_response(c, last, 404, { now = NOW, stores = st, request = r })
  end
  t.eq(fired, 1)
  t.eq(rep.get(st.reputation, "203.0.113.7", NOW).score, 60)
  local st2 = stores()
  for i = 1, 25 do
    local r = req("shop.example.com", "/.env" .. i)
    local d = pipeline.decide(r, c, ctx(st2))
    pipeline.observe_response(c, d, 404, { now = NOW, stores = st2, request = r })
  end
  t.eq(st2.behavior.data["f4n:203.0.113.7"], nil, "decoy responses are not counted")
  t.eq(#pipeline.observe_response(c, last, 200, { now = NOW, stores = st, request = req("mon.example.com", "/") }), 0)
  t.eq(#pipeline.observe_response(c, nil, 404, nil), 0)
end

function T.burst_signal_appears_in_the_event(t)
  local st, c = stores(), compiled()
  local d, r
  for i = 1, pipeline.BURST_404.threshold do
    r = req("mon.example.com", "/m" .. i)
    d = pipeline.decide(r, c, ctx(st))
    pipeline.observe_response(c, d, 404, { now = NOW, stores = st, request = r })
  end
  local e = pipeline.event(r, d, { ts = 1, array_mt = json.array_mt, status = 404 })
  t.ok(has(e.signals, "404-burst")); t.eq(e.status, 404)
end

-- events ----------------------------------------------------------------------------------------------------
function T.event_schema_2_fields_and_privacy(t)
  local st = stores()
  local r = req("mon.example.com", "/d/SeCrEtToKeN/claim?q=1%20union%20select%201&token=abc",
    { headers = { authorization = "Bearer FAKE-AAAAAAAAAAAAAAAAAAAA", cookie = "sid=s3cr3t", ["user-agent"] = "sqlmap" } })
  local d = pipeline.decide(r, compiled(), ctx(st))
  local e = pipeline.event(r, d, { ts = 1.5, request_id = "rid", array_mt = json.array_mt })
  t.eq(e.schema, 2); t.eq(e.app, "mon"); t.eq(e.mode, "monitor"); t.eq(e.action, "log")
  t.eq(e.would, "challenge", "/d/ is never_deceive: deceive mode would answer an honest 429")
  t.eq(e.path, "/d/[REDACTED]/claim"); t.eq(e.country, "PL"); t.eq(e.cf_ray, "8c1f2e3d4a5b6c7d-WAW")
  t.eq(e.reputation.state, "clean"); t.ok(has(e.signals, "scanner")); t.eq(#e.payload_ids, 2, "sqli arg + scanner UA")
  t.eq(e.deception_profile, nil, "no profile without a decoy")
  local s = json.encode(e)
  for _, needle in ipairs({ "SeCrEtToKeN", "token=abc", "union", "s3cr3t", "Bearer", "FAKE-", "sqlmap", "user-agent" }) do
    t.ok(not s:find(needle, 1, true), "event leaks " .. needle)
  end
  local dec = pipeline.decide(req("shop.example.com", "/?q=union%20select", { cf = { country = "pl", ray = "a b" } }), compiled(), ctx())
  local e2 = pipeline.event(req("shop.example.com", "/", { cf = { country = "pl", ray = "a b" } }), dec, { array_mt = json.array_mt })
  t.eq(e2.action, "deceive"); t.eq(e2.deception_profile, "sql-stable"); t.eq(e2.would, nil)
  t.eq(e2.country, "XX"); t.eq(e2.cf_ray, nil)
  t.ok(json.encode(e2):find('"signals":[]', 1, true), "empty arrays encode as []")
end

-- fallback / ip_clear -----------------------------------------------------------------------------------------
function T.fallback_keeps_host_and_deny_guards(t)
  local c = compiled()
  local u = pipeline.fallback(req("x.example.net", "/"), c)
  t.eq(u.route, "decoy"); t.eq(u.response.status, 404); t.eq(u.fallback, true)
  t.eq(pipeline.fallback(req("shop.example.com", "/admin"), c).route, "deny")
  local p = pipeline.fallback(req("shop.example.com", "/products?q=union%20select"), c)
  t.eq(p.route, "proxy"); t.eq(p.upstream, "hub_up")
  t.eq(pipeline.fallback(nil, nil).route, "decoy")
end

function T.ip_clear_deletes_reputation_once_per_at(t)
  local st = stores()
  rep.observe(st.reputation, "203.0.113.80", { "honeypot" }, NOW)
  local c = compiled({ ip_clear = { { ip = "203.0.113.80", at = 100 } } })
  local n = pipeline.apply_ip_clear(c, st, NOW)
  t.eq(n, 1); t.eq(rep.get(st.reputation, "203.0.113.80", NOW).score, 0)
  rep.observe(st.reputation, "203.0.113.80", { "honeypot" }, NOW)
  t.eq((pipeline.apply_ip_clear(c, st, NOW)), 0, "same at is applied once")
  t.ok(rep.get(st.reputation, "203.0.113.80", NOW).score > 0)
  local c2 = compiled({ ip_clear = { { ip = "203.0.113.80", at = 200 } } })
  t.eq((pipeline.apply_ip_clear(c2, st, NOW)), 1)
  t.eq((pipeline.apply_ip_clear(c2, nil, NOW)), 0)
end

-- public_paths --------------------------------------------------------------------------------------------
local function public_compiled(settings)
  local r = registry()
  for _, a in ipairs(r.apps) do a.public_paths = { "/", "/d/", "/static/", "/healthz", "/contact" } end
  local cfg = assert(config.from_image(r, RULES, settings or {}))
  return assert(pipeline.compile(cfg))
end

function T.paths_outside_public_paths_are_denied_in_every_mode(t)
  local c = public_compiled({ ip_allow = { "192.0.2.0/24" } })
  for _, host in ipairs({ "shop.example.com", "mon.example.com", "enf.example.com", "glob.example.com" }) do
    for _, mode in ipairs({ "monitor", "deceive", "enforce" }) do
      for _, uri in ipairs({ "/login", "/readyz", "/index.php", "/static", "/contact/x", "/static/../login" }) do
        local d = pipeline.decide(req(host, uri), c, ctx(nil, { global_mode = mode }))
        t.eq(d.route, "deny", host .. uri .. " " .. mode); t.eq(d.upstream, nil); t.eq(d.response.status, 404)
        t.eq(d.not_public, true); t.eq(d.action, "deceive")
      end
    end
  end
  -- allowlisted clients cannot reach non-public paths either
  local d = pipeline.decide(req("enf.example.com", "/login", { client_ip = "192.0.2.5" }), c, ctx())
  t.eq(d.allowlisted, true); t.eq(d.route, "deny")
  -- deny_paths keep precedence and are not flagged as not_public
  local dp = pipeline.decide(req("shop.example.com", "/admin"), c, ctx())
  t.eq(dp.route, "deny"); t.eq(dp.not_public, false)
end

function T.public_paths_are_proxied_normally(t)
  local c = public_compiled()
  for _, uri in ipairs({ "/", "/?q=shoes", "/d/tok", "/d/tok/claim", "/static/app.css", "/healthz", "/contact" }) do
    local d = pipeline.decide(req("mon.example.com", uri), c, ctx())
    t.eq(d.route, "proxy", uri); t.eq(d.not_public, false); t.eq(d.upstream, "mon_up")
  end
  -- public paths still get the normal deceive logic
  local hostile = pipeline.decide(req("shop.example.com", "/?q=union%20select"), c, ctx())
  t.eq(hostile.route, "decoy")
  local nd = pipeline.decide(req("shop.example.com", "/d/tok/claim?q=union%20select"), c, ctx())
  t.eq(nd.route, "honest429")
end

function T.monitor_reports_would_for_non_public_paths(t)
  local d = pipeline.decide(req("mon.example.com", "/wp-admin/"), public_compiled(), ctx())
  t.eq(d.route, "deny"); t.eq(d.would, "deceive"); t.eq(d.mode, "monitor")
end

function T.fallback_enforces_public_paths(t)
  local c = public_compiled()
  t.eq(pipeline.fallback(req("shop.example.com", "/login"), c).route, "deny")
  t.eq(pipeline.fallback(req("shop.example.com", "/d/tok"), c).route, "proxy")
end

function T.non_public_404s_feed_the_burst_counter(t)
  local c = public_compiled()
  local st = stores()
  st.ratelimit = nil
  local fired
  for i = 1, pipeline.BURST_404.threshold do
    local r = req("mon.example.com", "/probe-" .. i)
    local d = pipeline.decide(r, c, ctx(st))
    t.eq(d.route, "deny")
    local added = pipeline.observe_response(c, d, d.response.status, { now = NOW, stores = st, request = r })
    fired = added[1]
  end
  t.eq(fired, "404-burst")
  t.eq(rep.get(st.reputation, "203.0.113.7", NOW).score, 60)
end

function T.benign_fixtures_are_never_decoyed_without_public_paths(t)
  -- waf/fixtures/benign.json through the pipeline in deceive and enforce mode on apps without
  -- public_paths (core.json rules all promoted to validated): no benign request may lose its upstream.
  local function load(path)
    local f = assert(io.open(path, "rb")); local s = f:read("*a"); f:close(); return assert(json.decode(s))
  end
  local rs = load(t.root .. "/rules/core.json")
  for _, r in ipairs(rs.rules) do r.stage = "validated" end
  local reg = { schema = 1, version = "b", apps = {
    { id = "shop", hosts = { "shop.example" }, upstream = "s" }, { id = "panel", hosts = { "panel.example" }, upstream = "p" } } }
  local c = assert(pipeline.compile(assert(config.from_image(reg, rs))))
  local fx = load(t.root .. "/fixtures/benign.json")
  for _, mode in ipairs({ "deceive", "enforce" }) do
    for _, case in ipairs(fx.cases) do
      local d = pipeline.decide(case.request, c, ctx(stores(), { global_mode = mode }))
      t.eq(d.route, "proxy", mode .. " " .. tostring(case.name))
    end
  end
end

-- A payload past the adapter's parsed-argument limit arrives in args_overflow (raw query string):
-- sanitize must keep the field, and enforce must act on it like on a parsed argument.
function T.args_overflow_reaches_inspection_and_enforce(t)
  local args, raw = {}, {}
  for i = 1, 100 do args["a" .. i] = "1"; raw[#raw + 1] = "a" .. i .. "=1" end
  raw[#raw + 1] = "q=1%20union%20select%202"
  local r = req("enf.example.com", "/", { args = args })
  t.eq(decide(r).action, "allow", "parsed arguments alone are clean")
  r.args_overflow = table.concat(raw, "&")
  local d = decide(r)
  t.eq(d.action, "block"); t.eq(d.matches[1].id, "WAF-0101"); t.eq(d.matches[1].target, "args")
  -- The raw query string has no argument name (it may hold a password=): never recorded.
  t.eq(#d.payload_ids, 0, "args_overflow is not put into the payload cache")
  r.args_overflow, r.args = nil, { q = "1 union select 2" }
  t.ok(#decide(r).payload_ids > 0, "control: a named argument match is recorded")
end
return T
