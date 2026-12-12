local core = require "waf.core"
local T = {}
local function ruleset(stage)
  return assert(core.load({ schema = 1, version = "t", thresholds = { challenge = 10, block = 20 },
    behavior = { window = 60, flagged = 1, score = 10 },
    rules = {
      { id = "WAF-0001", version = 1, stage = stage, category = "sqli", description = "union select test",
        targets = { "args" }, operator = "contains", value = "union select", score = 20 },
      { id = "WAF-0002", version = 1, stage = "validated", category = "policy", description = "pcre only rule",
        targets = { "uri" }, operator = "regex", value = "^/x", score = 1 },
    } }))
end
local req = { method = "GET", uri = "/x?id=1", args = { id = "1%20UNION%20SELECT%201" }, headers = {}, client_ip = "192.0.2.1" }
local function store()
  local d = { data = {} }
  function d:incr(k, v, init) self.data[k] = (self.data[k] or init) + v; return self.data[k] end
  function d:get(k) return self.data[k] end
  return d
end
function T.monitor_logs_but_allows(t)
  local d = core.evaluate(req, ruleset("validated"), { mode = "monitor" })
  t.eq(d.recommended, "block"); t.eq(d.action, "log"); t.eq(d.matches[1].id, "WAF-0001")
end
function T.enforce_blocks_validated(t)
  t.eq(core.evaluate(req, ruleset("validated"), { mode = "enforce" }).action, "block")
end
function T.experimental_cannot_block_in_enforce(t)
  local d = core.evaluate(req, ruleset("experimental"), { mode = "enforce" })
  t.eq(d.action, "allow"); t.eq(d.score, 0); t.eq(d.score_total, 20)
end
function T.regex_reported_as_skipped_outside_openresty(t)
  local d = core.evaluate(req, ruleset("validated"), {}); t.contains(d.skipped, "WAF-0002")
end
function T.default_mode_is_monitor(t) t.eq(core.evaluate(req, ruleset("validated")).mode, "monitor") end
function T.unknown_mode(t) t.raises(function() core.evaluate(req, ruleset("validated"), { mode = "x" }) end, "unknown mode") end
function T.ratelimit_turns_allow_into_challenge(t)
  local clean = { method = "GET", uri = "/", args = {}, headers = {}, client_ip = "192.0.2.9" }
  local opts = { mode = "enforce", stores = { ratelimit = store() }, ratelimit = { limit = 1, window = 60 } }
  t.eq(core.evaluate(clean, ruleset("validated"), opts).action, "allow")
  local d = core.evaluate(clean, ruleset("validated"), opts); t.eq(d.action, "challenge"); t.eq(d.ratelimited, true)
end
function T.validated_match_flags_client_for_behavior_bonus(t)
  local rs, beh = ruleset("validated"), store()
  local clean = { method = "GET", uri = "/", args = {}, headers = {}, client_ip = "192.0.2.1" }
  core.evaluate(req, rs, { stores = { behavior = beh } })      -- validated match flags the client
  local d = core.evaluate(clean, rs, { mode = "enforce", stores = { behavior = beh } })
  t.eq(d.score, 10); t.eq(d.action, "challenge")
end
function T.experimental_matches_never_lead_to_challenge(t)
  local rs, beh = ruleset("experimental"), store()
  local clean = { method = "GET", uri = "/", args = {}, headers = {}, client_ip = "192.0.2.1" }
  for _ = 1, 10 do core.evaluate(req, rs, { mode = "enforce", stores = { behavior = beh } }) end
  for _, mode in ipairs({ "challenge", "enforce" }) do
    local d = core.evaluate(clean, rs, { mode = mode, stores = { behavior = beh } })
    t.eq(d.score, 0); t.eq(d.action, "allow")
    t.eq(core.evaluate(req, rs, { mode = mode, stores = { behavior = beh } }).action, "allow")
  end
end
function T.ratelimit_store_error_fails_open_and_is_reported(t)
  local broken = { incr = function() return nil, "no memory" end }
  local clean = { method = "GET", uri = "/", args = {}, headers = {}, client_ip = "192.0.2.3" }
  local d = core.evaluate(clean, ruleset("validated"), { mode = "enforce", stores = { ratelimit = broken },
                                                         ratelimit = { limit = 1, window = 60 } })
  t.eq(d.action, "allow"); t.eq(d.store_error, "no memory")
end
function T.inspect_reports_names_and_transformed_values(t)
  local rs = ruleset("validated")
  local matches, skipped, values = core.inspect(req, rs)
  t.eq(matches[1].id, "WAF-0001"); t.eq(matches[1].name, "id"); t.eq(values[1], "1 union select 1")
  t.contains(skipped, "WAF-0002")
  local d = core.evaluate(req, rs, {})
  t.eq(d.matches[1].name, "id", "evaluate keeps its fields and adds name")
end
function T.inspect_header_and_ua_names(t)
  local rs = assert(core.load({ schema = 1, version = "h", thresholds = { challenge = 10, block = 20 }, rules = {
    { id = "WAF-0003", version = 1, stage = "experimental", category = "scanner", description = "ua scanner marker",
      targets = { "user_agent" }, operator = "contains", value = "sqlmap", score = 5 },
    { id = "WAF-0004", version = 1, stage = "experimental", category = "expansion", description = "header jndi marker",
      targets = { "headers" }, operator = "contains", value = "${jndi", score = 5 } } }))
  local m = core.inspect({ uri = "/", headers = { ["user-agent"] = "sqlmap/1", ["X-Api-Version"] = "${jndi:x}",
                                                   authorization = "${jndi:y}" } }, rs)
  t.eq(m[1].name, "user-agent"); t.eq(m[2].name, "x-api-version", "header names lowercased, authorization skipped")
end
function T.rule_apps_filter_and_skip_body(t)
  local rs = assert(core.load({ schema = 1, version = "a", thresholds = { challenge = 10, block = 20 }, rules = {
    { id = "WAF-0005", version = 1, stage = "validated", category = "sqli", description = "app filtered rule",
      targets = { "args", "body" }, operator = "contains", value = "union select", score = 20, apps = { "hub" } } } }))
  local r = { uri = "/", args = {}, body = "x union select y" }
  t.eq(#core.inspect(r, rs, { app = "hub" }), 1)
  t.eq(#core.inspect(r, rs, { app = "other" }), 0)
  t.eq(#core.inspect(r, rs), 1, "no app (offline tools): every rule runs")
  t.eq(#core.inspect(r, rs, { app = "hub", skip_body = true }), 0)
end

-- Padding bypasses: the payload must be seen even when it lies past an inspection limit.
local function body_args_rules()
  return assert(core.load({ schema = 1, version = "p", thresholds = { challenge = 10, block = 20 }, rules = {
    { id = "WAF-0006", version = 1, stage = "validated", category = "rce", description = "command substitution",
      targets = { "args", "body" }, transforms = { "urldecode_multi", "lowercase" }, operator = "contains",
      value = "$(id", score = 20 } } }))
end
function T.args_overflow_is_inspected(t)
  local rs = body_args_rules()
  local args = {}
  for i = 1, 100 do args["a" .. i] = "1" end            -- what nginx returns: the first 100 only
  local raw = {}
  for i = 1, 100 do raw[#raw + 1] = "a" .. i .. "=1" end
  raw[#raw + 1] = "cmd=x%24%28id%29"                     -- the 101st argument, dropped by the parser
  local r = { uri = "/", args = args }
  t.eq(#core.inspect(r, rs), 0, "without overflow the 101st argument is invisible")
  r.args_overflow = table.concat(raw, "&")
  local m = core.inspect(r, rs)
  t.eq(#m, 1); t.eq(m[1].target, "args"); t.eq(m[1].name, nil, "raw query string has no argument name")
end
function T.args_overflow_counts_past_max_values(t)
  local inspectors = require "waf.inspectors"
  local args = {}
  for i = 1, inspectors.MAX_VALUES + 5 do args["k" .. i] = "v" end
  local values = inspectors.collect({ args = args, args_overflow = "q=$(id)" }, "args")
  t.eq(#values, inspectors.MAX_VALUES + 1); t.eq(values[#values], "q=$(id)")
end
function T.long_body_is_inspected_in_windows(t)
  local rs = body_args_rules()
  local inspectors = require "waf.inspectors"
  local pad = string.rep("a", 60000)
  t.eq(#core.inspect({ uri = "/", body = pad .. "$(id)" }, rs), 1, "payload at the end of a 60 KB body")
  -- A needle straddling a window boundary is fully inside the next (overlapping) window.
  local step = inspectors.BODY_WINDOW - inspectors.BODY_OVERLAP
  local edge = string.rep("b", step + inspectors.BODY_OVERLAP - 2) .. "$(id)"
  t.eq(#core.inspect({ uri = "/", body = edge }, rs), 1, "needle across the first window boundary")
  t.eq(#core.inspect({ uri = "/", body = pad }, rs), 0)
end
function T.body_windows_cover_and_are_bounded(t)
  local inspectors = require "waf.inspectors"
  t.eq(#inspectors.body_windows("short"), 1)
  t.eq(#inspectors.body_windows(string.rep("x", inspectors.BODY_WINDOW)), 1)
  local s = string.rep("x", 65536)
  local w = inspectors.body_windows(s)
  local step = inspectors.BODY_WINDOW - inspectors.BODY_OVERLAP
  t.ok(#w <= inspectors.MAX_BODY_WINDOWS)
  t.eq((#w - 1) * step + #w[#w], #s, "the windows reach the last byte of a 64 KB body")
  for i = 1, #w do t.ok(#w[i] <= inspectors.BODY_WINDOW) end
  t.eq(#inspectors.body_windows(string.rep("x", 10 * 1024 * 1024)), inspectors.MAX_BODY_WINDOWS, "capped")
end
function T.memo_does_not_leak_between_targets_or_rules(t)
  -- Two rules, same value, different chains: each must see its own transform result.
  local rs = assert(core.load({ schema = 1, version = "m", thresholds = { challenge = 10, block = 20 }, rules = {
    { id = "WAF-0007", version = 1, stage = "experimental", category = "sqli", description = "decoded only rule",
      targets = { "args" }, transforms = { "urldecode_multi" }, operator = "contains", value = "UNION", score = 1 },
    { id = "WAF-0008", version = 1, stage = "experimental", category = "sqli", description = "lowercased rule",
      targets = { "args" }, transforms = { "urldecode_multi", "lowercase" }, operator = "contains", value = "UNION", score = 1 },
    { id = "WAF-0009", version = 1, stage = "experimental", category = "sqli", description = "raw value rule xx",
      targets = { "args" }, transforms = { "lowercase" }, operator = "contains", value = "%55nion", score = 1 } } }))
  local m = core.inspect({ uri = "/", args = { q = "%55NION" } }, rs)
  t.eq(#m, 2); t.eq(m[1].id, "WAF-0007"); t.eq(m[2].id, "WAF-0009")
end
return T
