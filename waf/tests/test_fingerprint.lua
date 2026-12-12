local fp = require "waf.fingerprint"
local T = {}

local function req(cf, ua)
  return { cf = cf or {}, headers = { ["user-agent"] = ua } }
end

function T.no_signals_clean_request(t)
  local sigs = fp.analyze(req({ threat_score = 0 }, "Mozilla/5.0"))
  t.eq(#sigs, 0)
end

function T.cf_threat_low_threshold(t)
  local sigs = fp.analyze(req({ threat_score = fp.CF_THREAT_LOW }, "Mozilla/5.0"))
  t.eq(#sigs, 1)
  t.eq(sigs[1].name, "cf_threat")
  t.eq(sigs[1].weight, 20)
end

function T.cf_threat_high_threshold(t)
  local sigs = fp.analyze(req({ threat_score = fp.CF_THREAT_HIGH }, "Mozilla/5.0"))
  t.eq(#sigs, 1)
  t.eq(sigs[1].name, "cf_threat")
  t.eq(sigs[1].weight, 40)
end

function T.cf_threat_below_threshold(t)
  local sigs = fp.analyze(req({ threat_score = fp.CF_THREAT_LOW - 1 }, "Mozilla/5.0"))
  t.eq(#sigs, 0)
end

function T.empty_ua_signal(t)
  local sigs = fp.analyze(req({ threat_score = 0 }, ""))
  t.eq(#sigs, 1)
  t.eq(sigs[1].name, "empty_ua")
  t.eq(sigs[1].weight, fp.EMPTY_UA_W)
end

function T.nil_ua_signal(t)
  local sigs = fp.analyze(req({ threat_score = 0 }, nil))
  t.eq(#sigs, 1)
  t.eq(sigs[1].name, "empty_ua")
end

function T.both_signals(t)
  local sigs = fp.analyze(req({ threat_score = fp.CF_THREAT_HIGH }, ""))
  t.eq(#sigs, 2)
end

function T.no_cf_table(t)
  -- When cf is absent, should not error and should still detect empty UA.
  local sigs = fp.analyze({ headers = { ["user-agent"] = "" } })
  t.eq(#sigs, 1)
  t.eq(sigs[1].name, "empty_ua")
end

function T.string_threat_score_coerced(t)
  -- tonumber() must convert a string score (e.g. from ngx header parsing).
  local sigs = fp.analyze(req({ threat_score = tostring(fp.CF_THREAT_HIGH) }, "Mozilla/5.0"))
  t.eq(#sigs, 1)
  t.eq(sigs[1].name, "cf_threat")
end

return T
