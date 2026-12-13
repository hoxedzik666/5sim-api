local event = require "waf.event"
local json = require "waf.json"
local T = {}
function T.no_query_or_headers(t)
  local req = { method = "GET", uri = "/a?token=secret", headers = { cookie = "sid=1", authorization = "Bearer x" },
                client_ip = "192.0.2.1", host = "h" }
  local d = { mode = "monitor", action = "log", recommended = "block", score = 20, score_total = 20,
              ruleset_version = "v", matches = { { id = "WAF-1", category = "sqli", score = 20, stage = "validated", target = "args" } },
              skipped = {} }
  local e = event.build(req, d, { array_mt = json.array_mt, ts = 1 })
  local s = json.encode(e)
  t.eq(e.path, "/a"); t.ok(not s:find("secret", 1, true)); t.ok(not s:find("sid=", 1, true)); t.ok(not s:find("Bearer", 1, true))
  t.ok(s:find('"skipped":[]', 1, true), "empty array encoded as []")
  t.eq(e.schema, 1)
end
function T.delivery_link_token_is_masked(t)
  local d = { mode = "monitor", action = "allow", recommended = "allow", score = 0, score_total = 5,
              ruleset_version = "v", matches = {}, skipped = {} }
  local e = event.build({ uri = "/d/AbC123secretTok/claim?x=1" }, d, { array_mt = json.array_mt })
  t.eq(e.path, "/d/[REDACTED]/claim")
  t.eq(event.build({ uri = "/download/x" }, d, {}).path, "/download/x")
end
function T.encoded_delivery_routes_never_put_the_token_in_events(t)
  local d = { mode = "monitor", action = "allow", recommended = "allow", score = 0, score_total = 0,
              ruleset_version = "v", matches = {}, skipped = {} }
  -- These path forms are decoded by the WSGI server before Werkzeug matches /d/<token>.
  local paths = {
    "/%64/fixture-token-A",       -- encoded route name
    "/d%2Ffixture-token-B",       -- encoded route separator
    "/%64%2Ffixture-token-C",     -- both encoded in the route prefix
  }
  for _, path in ipairs(paths) do
    local raw = path .. "/claim?keep=fixture-query-secret"
    local e = event.build({ uri = raw }, d, { array_mt = json.array_mt })
    local encoded = json.encode(e)
    t.eq(e.path, "/d/[REDACTED]/claim", path)
    t.ok(not encoded:find("fixture-token-", 1, true), "token omitted from event: " .. path)
    t.ok(not encoded:find("fixture-query-secret", 1, true), "query omitted from event: " .. path)
  end
  local repeated = event.build({ uri = "/d%2Ffixture-token-D/fixture-token-D" }, d,
                              { array_mt = json.array_mt })
  t.eq(repeated.path, "/d/[REDACTED]", "unknown suffixes are discarded")
  t.ok(not json.encode(repeated):find("fixture-token-D", 1, true), "repeated token omitted from event")
end
-- Order pages /o/<token> (XMR checkout, spec 05 section 2.2): same contract as /d/<token>.
local function allow_decision()
  return { mode = "monitor", action = "allow", recommended = "allow", score = 0, score_total = 0,
           ruleset_version = "v", matches = {}, skipped = {} }
end
local function masked(t, uri, want, needle)
  local e = event.build({ uri = uri }, allow_decision(), { array_mt = json.array_mt })
  t.eq(e.path, want, uri)
  if needle then t.ok(not json.encode(e):find(needle, 1, true), "token omitted from event: " .. uri) end
end
function T.order_token_is_masked(t)
  masked(t, "/o/fixture-order-A?keep=fixture-query", "/o/[REDACTED]", "fixture-order-A")
  t.eq(event.path_only("/o/fixture-order-A"), "/o/[REDACTED]")
end
function T.order_allowed_suffixes_are_kept(t)
  masked(t, "/o/fixture-order-B/refund-address", "/o/[REDACTED]/refund-address", "fixture-order-B")
  masked(t, "/o/fixture-order-C/cancel?x=1", "/o/[REDACTED]/cancel", "fixture-order-C")
end
function T.order_unknown_suffixes_are_dropped(t)
  masked(t, "/o/fixture-order-D/fixture-order-D", "/o/[REDACTED]", "fixture-order-D")
  masked(t, "/o/fixture-order-E/claim", "/o/[REDACTED]", "fixture-order-E")   -- /d/ suffixes are per prefix
  masked(t, "/o/fixture-order-F/", "/o/[REDACTED]", "fixture-order-F")
  masked(t, "/o/fixture-order-G/cancel/x", "/o/[REDACTED]", "fixture-order-G")
  masked(t, "/o/fixture-order-H/CANCEL", "/o/[REDACTED]", "fixture-order-H")
  masked(t, "/d/fixture-order-I/cancel", "/d/[REDACTED]", "fixture-order-I")    -- and the other way round
end
function T.order_encoded_routes_are_masked(t)
  masked(t, "/o%2Ffixture-order-J/cancel", "/o/[REDACTED]/cancel", "fixture-order-J")
  masked(t, "/o%2ffixture-order-K", "/o/[REDACTED]", "fixture-order-K")
  masked(t, "/%6F/fixture-order-L/refund-address", "/o/[REDACTED]/refund-address", "fixture-order-L")
  masked(t, "/%4f/fixture-order-M", "/o/[REDACTED]", "fixture-order-M")
  masked(t, "/%6F%2Ffixture-order-N/cancel", "/o/[REDACTED]/cancel", "fixture-order-N")
  -- double and triple encoding (the WAF's decode depth is 3)
  masked(t, "/%256F%252Ffixture-order-O/cancel", "/o/[REDACTED]/cancel", "fixture-order-O")
  masked(t, "/%25256F/fixture-order-P", "/o/[REDACTED]", "fixture-order-P")
  -- an encoded suffix is not an allowed suffix in the reading that matched first: dropped
  masked(t, "/o/fixture-order-Q/%63ancel", "/o/[REDACTED]", "fixture-order-Q")
end
function T.order_uppercase_and_merged_slashes_are_masked(t)
  masked(t, "/O/fixture-order-R/cancel", "/o/[REDACTED]/cancel", "fixture-order-R")
  masked(t, "/D/fixture-order-S/claim", "/d/[REDACTED]/claim", "fixture-order-S")
  -- Werkzeug merges repeated slashes (redirects to the merged route), so they are masked too
  masked(t, "//o/fixture-order-T", "/o/[REDACTED]", "fixture-order-T")
  masked(t, "/o//fixture-order-U/cancel", "/o/[REDACTED]/cancel", "fixture-order-U")
  masked(t, "/%2F%2Fd%2Ffixture-order-V", "/d/[REDACTED]", "fixture-order-V")
end
function T.non_order_paths_are_untouched(t)
  for _, p in ipairs({ "/o", "/o/", "/o//", "/ox/abc", "/oo/abc", "/order/abc", "/x/o/abc", "/shop",
                       "/%6F", "/d", "/dx/abc", "/" }) do
    t.eq(event.path_only(p), p, p)
  end
  t.eq(event.path_only(nil), "/"); t.eq(event.path_only(42), "42")
end
function T.order_mask_is_bounded_on_hostile_paths(t)
  local started = os.clock()
  t.eq(event.path_only("/o/" .. string.rep("A", 200000) .. "/cancel"), "/o/[REDACTED]/cancel")
  t.eq(#event.path_only("/" .. string.rep("%25", 50000)), 512, "unmasked paths are still cut to 512")
  t.eq(#event.path_only(string.rep("/", 100000)), 512)
  t.ok(os.clock() - started < 0.5, "bounded work on hostile paths")
end
local function v2(over)
  local d = { app = "hub", mode = "monitor", action = "log", would = "deceive", recommended = "block", score = 20,
              score_total = 20, ruleset_version = "v", ratelimited = false, matches = {}, skipped = {},
              reputation = { score = 12.3456, state = "watch" }, payload_ids = { "0123abcd" }, signals = { "scanner" },
              deception_profile = "sql-stable" }
  for k, v in pairs(over or {}) do d[k] = v end
  return d
end
function T.schema2_fields(t)
  local e = event.build({ uri = "/x?q=1", host = "h", client_ip = "192.0.2.1", method = "GET",
                          cf = { country = "DE", ray = "8c1f2e3d4a5b6c7d-FRA" } }, v2(), { array_mt = json.array_mt, ts = 1, status = 200 })
  t.eq(e.schema, 2); t.eq(e.app, "hub"); t.eq(e.would, "deceive"); t.eq(e.country, "DE"); t.eq(e.cf_ray, "8c1f2e3d4a5b6c7d-FRA")
  t.eq(e.reputation.score, 12.35); t.eq(e.reputation.state, "watch"); t.eq(e.payload_ids[1], "0123abcd")
  t.eq(e.signals[1], "scanner"); t.eq(e.status, 200); t.eq(e.path, "/x")
  t.eq(e.deception_profile, nil, "profile only with action deceive")
end
function T.schema2_sanitizes_attacker_fields(t)
  local d = v2({ mode = "deceive", action = "deceive", would = "deceive", app = "Bad App", signals = { "scanner", "x", "scanner" },
                 payload_ids = { "nothex!!", "0123abcd" }, reputation = { score = 0 / 0, state = "evil" } })
  local e = event.build({ uri = "/d/tok", host = string.rep("h", 400), method = string.rep("M", 100),
                          cf = { country = "pl", ray = "<script>" } }, d, { array_mt = json.array_mt })
  t.eq(e.would, nil, "would only in monitor"); t.eq(e.deception_profile, "sql-stable"); t.eq(e.app, "default")
  t.eq(#e.signals, 1); t.eq(#e.payload_ids, 1); t.eq(e.reputation.score, 0); t.eq(e.reputation.state, "clean")
  t.eq(e.country, "XX"); t.eq(e.cf_ray, nil); t.eq(#e.host, 255); t.eq(#e.method, 32); t.eq(e.path, "/d/[REDACTED]")
  t.eq(event.country("T1"), "T1"); t.eq(event.country("XX"), "XX"); t.eq(event.country("D1"), "XX"); t.eq(event.country(nil), "XX")
end
function T.legacy_core_decision_still_builds_schema1(t)
  local d = { mode = "enforce", action = "block", recommended = "block", score = 20, score_total = 20,
              ruleset_version = "v", matches = {}, skipped = {} }
  local e = event.build({ uri = "/" }, d, { array_mt = json.array_mt })
  t.eq(e.schema, 1); t.eq(e.app, nil); t.eq(e.signals, nil)
end
function T.match_and_skip_lists_are_capped_at_consumer_limits(t)
  local matches, skipped = {}, {}
  for i = 1, 100 do
    matches[i] = { id = "WAF-" .. i, category = "sqli", score = (i == 90) and 99 or 5, stage = "validated", target = "args" }
    skipped[i] = "WAF-S" .. i
  end
  local e = event.build({ uri = "/" }, v2({ matches = matches, skipped = skipped }), { array_mt = json.array_mt })
  t.eq(#e.matches, event.MAX_MATCHES); t.eq(#e.skipped, event.MAX_SKIPPED)
  local ids = {}
  for _, m in ipairs(e.matches) do ids[m.id] = true end
  t.ok(ids["WAF-90"], "the strongest match survives the cap")
  t.eq(e.matches[1].id, "WAF-1", "kept in rule order"); t.eq(e.matches[#e.matches].id, "WAF-90")
  t.eq(e.skipped[1], "WAF-S1")
  local small = event.build({ uri = "/" }, v2({ matches = { matches[1], matches[2] } }), { array_mt = json.array_mt })
  t.eq(#small.matches, 2); t.eq(small.matches[2].id, "WAF-2")
end
return T
