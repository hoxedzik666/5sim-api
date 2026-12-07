local s = require "waf.scoring"
local T = {}
local rs = { category_caps = { scanner = 10 }, thresholds = { challenge = 10, block = 20 } }
function T.experimental_never_counts(t)
  local score, total = s.aggregate({ { score = 50, stage = "experimental", category = "sqli" } }, rs)
  t.eq(score, 0); t.eq(total, 50)
end
function T.caps_per_category(t)
  local m = { { score = 8, stage = "validated", category = "scanner" }, { score = 8, stage = "validated", category = "scanner" },
              { score = 5, stage = "validated", category = "xss" } }
  t.eq(s.aggregate(m, rs), 15)
end
function T.behavior_bonus(t) t.eq(s.aggregate({}, rs, 10), 10) end
function T.recommend(t)
  t.eq(s.recommend(9, rs.thresholds), "allow"); t.eq(s.recommend(10, rs.thresholds), "challenge")
  t.eq(s.recommend(20, rs.thresholds), "block")
end
function T.modes(t)
  t.eq(s.action("monitor", "block"), "log"); t.eq(s.action("monitor", "allow"), "allow")
  t.eq(s.action("challenge", "block"), "challenge"); t.eq(s.action("challenge", "allow"), "allow")
  t.eq(s.action("enforce", "block"), "block"); t.eq(s.action("enforce", "challenge"), "challenge")
  t.raises(function() s.action("panic", "block") end, "unknown mode")
end
return T
