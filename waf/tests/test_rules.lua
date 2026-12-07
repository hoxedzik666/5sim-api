local rules = require "waf.rules"
local T = {}
local function base()
  return { schema = 1, version = "t1", thresholds = { challenge = 10, block = 20 },
    rules = { { id = "WAF-0001", version = 1, stage = "validated", category = "sqli", description = "test rule here",
      targets = { "args" }, operator = "contains", value = "xyz", score = 10 } } }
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
function T.rejects_values_that_match_everything_or_crash(t)
  for _, bad in ipairs({ { "" }, { "a" }, { { x = 1 } }, { 42 } }) do
    local rs = base(); rs.rules[1].operator = "contains_any"; rs.rules[1].value = nil; rs.rules[1].values = bad
    t.ok(#rules.validate(rs) > 0, "values must be strings of at least 2 characters")
  end
  local rs = base(); rs.rules[1].value = ""; t.ok(#rules.validate(rs) > 0)
end
function T.rejects_incomplete_behavior_and_caps(t)
  local rs = base(); rs.behavior = { window = 60, score = 10 }; t.ok(#rules.validate(rs) > 0, "flagged missing")
  rs = base(); rs.category_caps = { sqli = 0 }; t.ok(#rules.validate(rs) > 0)
  rs = base(); rs.category_caps = { nope = 5 }; t.ok(#rules.validate(rs) > 0)
  rs = base(); rs.behavior = { window = 60, flagged = 5, score = 10 }; rs.category_caps = { scanner = 10 }
  t.eq(#rules.validate(rs), 0)
end
function T.rejects_backtracking_and_malformed_patterns(t)
  t.ok(rules.pattern_problem("(.-)(.-)(.-)x"), "three lazy wildcards")
  t.ok(rules.pattern_problem("a.*b.+c"), "two wildcards")
  t.ok(rules.pattern_problem("union%"), "malformed (trailing %)")
  t.ok(rules.pattern_problem("[a-z"), "unclosed set")
  t.eq(rules.pattern_problem("%.%./"), nil)
  t.eq(rules.pattern_problem("^/wp%-admin.*"), nil)
end
function T.rule_apps_field_is_validated(t)
  local function rs(apps)
    return { schema = 1, version = "v", thresholds = { challenge = 10, block = 20 }, rules = {
      { id = "WAF-0001", version = 1, stage = "experimental", category = "sqli", description = "apps field test",
        targets = { "args" }, operator = "contains", value = "union", score = 5, apps = apps } } }
  end
  t.eq(#rules.validate(rs({ "hub", "default" })), 0)
  t.eq(#rules.validate(rs(nil)), 0)
  for _, bad in ipairs({ {}, "hub", { "Hub" }, { 1 }, { "x" }, { string.rep("a", 40) } }) do
    t.ok(#rules.validate(rs(bad)) > 0, "apps " .. tostring(bad) .. " must be rejected")
  end
end
return T
