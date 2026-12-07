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
return T
