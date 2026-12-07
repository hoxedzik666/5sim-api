local rules = require "waf.rules"
local T = {}
local function base()
  return { schema = 1, version = "t1", thresholds = { challenge = 10, block = 20 },
    rules = { { id = "WAF-0001", version = 1, stage = "validated", category = "sqli", description = "test rule here",
      targets = { "args" }, operator = "contains", value = "x", score = 10 } } }
end
function T.valid(t) t.eq(#rules.validate(base()), 0) end
function T.compile_defaults_transforms(t)
  local c = assert(rules.compile(base())); t.eq(c.rules[1].transforms[1], "urldecode_multi")
end
function T.rejects_bad_fields(t)
  local rs = base(); local r = rs.rules[1]
  r.id = "X"; r.stage = "live"; r.category = "misc"; r.score = 0; r.targets = { "cookies" }; r.operator = "eval"
  local errs = rules.validate(rs)
  t.ok(#errs >= 6, "expected >= 6 errors, got " .. #errs)
end
function T.duplicate_ids(t)
  local rs = base(); rs.rules[2] = rs.rules[1]
  t.ok(table.concat(rules.validate(rs), "|"):find("duplicate", 1, true))
end
function T.thresholds_order(t)
  local rs = base(); rs.thresholds = { challenge = 30, block = 20 }
  t.eq(#rules.validate(rs), 1)
end
function T.bad_pattern(t)
  local rs = base(); rs.rules[1].operator = "pattern"; rs.rules[1].value = "[unclosed"
  t.ok(table.concat(rules.validate(rs), "|"):find("invalid Lua pattern", 1, true))
end
function T.disabled_dropped(t)
  local rs = base(); rs.rules[1].stage = "disabled"; t.eq(#assert(rules.compile(rs)).rules, 0)
end
function T.not_a_table(t) t.eq(#rules.validate("x"), 1) end
return T
