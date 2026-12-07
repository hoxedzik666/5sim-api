-- The shipped ruleset against the shared fixtures: attacks hit exactly the expected rules, benign hits none.
local core = require "waf.core"
local json = require "waf.json"
local T = {}
local function load(rel)
  local f = assert(io.open(T.root .. "/" .. rel, "rb")); local s = f:read("*a"); f:close()
  return assert(json.decode(s))
end
local function ids(d) local o = {}; for _, m in ipairs(d.matches) do o[#o + 1] = m.id end; table.sort(o); return table.concat(o, ",") end
function T.attacks_match_expected(t)
  T.root = t.root
  local rs = assert(core.load(load("rules/core.json")))
  for _, c in ipairs(load("fixtures/attacks.json").cases) do
    local want = {}; for _, e in ipairs(c.expect) do want[#want + 1] = e end; table.sort(want)
    t.eq(ids(core.evaluate(c.request, rs)), table.concat(want, ","), c.name)
  end
end
function T.benign_no_matches(t)
  T.root = t.root
  local rs = assert(core.load(load("rules/core.json")))
  for _, c in ipairs(load("fixtures/benign.json").cases) do t.eq(ids(core.evaluate(c.request, rs)), "", c.name) end
end
function T.shipped_rules_are_monitor_safe(t)
  T.root = t.root
  for _, r in ipairs(load("rules/core.json").rules) do t.ok(r.stage ~= "validated" or r.reviewed_by, r.id .. " validated without review") end
end
return T
