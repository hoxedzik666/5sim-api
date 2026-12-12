-- Ruleset loading and validation. A ruleset is JSON (waf/rules/*.json):
-- { "schema": 1, "version": "2026.12.07-1", "thresholds": { "challenge": 10, "block": 20 },
--   "category_caps": { "scanner": 10 }, "behavior": { "window": 60, "flagged": 5, "score": 10 },
--   "rules": [ { "id": "WAF-1001", "version": 1, "stage": "validated", "category": "sqli",
--                "description": "...", "targets": ["args"], "transforms": ["urldecode_multi","lowercase"],
--                "operator": "contains_any", "values": ["union select"], "score": 10,
--                "apps": ["hub"] } ] }          (apps optional: the rule runs only for these app ids)
-- `aie waf rules-validate` applies the same rules from Python; keep the two in step (tested).
local detectors = require "waf.detectors"
local inspectors = require "waf.inspectors"
local normalize = require "waf.normalize"

local M = {}

M.SCHEMA = 1
M.STAGES = { experimental = true, validated = true, disabled = true }
M.CATEGORIES = { sqli = true, xss = true, traversal = true, rce = true, lfi = true, rfi = true,
                 scanner = true, protocol = true, honeypot = true, bot = true, policy = true,
                 ["prompt-injection"] = true, ["open-redirect"] = true, expansion = true, fuzzing = true,
                 ssti = true, xxe = true }
M.DEFAULT_TRANSFORMS = { "urldecode_multi", "lowercase" }
M.MIN_VALUE_LEN = 2
M.MAX_RULE_APPS = 64

local function add(errs, msg) errs[#errs + 1] = msg end

-- Lua patterns backtrack without a time bound: (.-)(.-)(.-)x takes seconds on a few hundred bytes.
-- Allow at most one unbounded wildcard and require the pattern to compile (Lua checks lazily, so it is
-- tried against several subjects).
M.PATTERN_PROBES = { "", "a", "union select 1", "%", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "/x/../y?z=1" }
function M.pattern_problem(p)
  for _, probe in ipairs(M.PATTERN_PROBES) do
    local ok, err = pcall(string.find, probe, p)
    if not ok then return "invalid Lua pattern (" .. tostring(err):gsub("^.-: ", "") .. ")" end
  end
  local stripped = p:gsub("%%.", "")                   -- drop escapes such as %. %- %%
  local wild = 0
  for _ in stripped:gmatch("%.[%-%*%+]") do wild = wild + 1 end
  for _ in stripped:gmatch("%[[^%]]*%][%-%*%+]") do wild = wild + 1 end
  if wild > 1 then
    return "pattern has " .. wild .. " unbounded wildcards (at most 1: backtracking can stall a worker)"
  end
  return nil
end

-- validate(ruleset) -> errors (array of strings; empty when valid)
function M.validate(rs)
  local errs = {}
  if type(rs) ~= "table" then return { "ruleset must be an object" } end
  if rs.schema ~= M.SCHEMA then add(errs, "schema must be " .. M.SCHEMA) end
  if type(rs.version) ~= "string" or rs.version == "" then add(errs, "version must be a non-empty string") end
  local th = rs.thresholds
  if type(th) ~= "table" or type(th.challenge) ~= "number" or type(th.block) ~= "number"
      or th.challenge <= 0 or th.block < th.challenge then
    add(errs, "thresholds need numbers 0 < challenge <= block")
  end
  local beh = rs.behavior
  if beh ~= nil then
    if type(beh) ~= "table" then add(errs, "behavior must be an object")
    else
      for _, k in ipairs({ "window", "flagged", "score" }) do
        if type(beh[k]) ~= "number" or beh[k] <= 0 then add(errs, "behavior." .. k .. " must be a positive number") end
      end
    end
  end
  if rs.category_caps ~= nil then
    if type(rs.category_caps) ~= "table" then add(errs, "category_caps must be an object")
    else
      for cat, cap in pairs(rs.category_caps) do
        if not M.CATEGORIES[cat] then add(errs, "category_caps: unknown category " .. tostring(cat)) end
        if type(cap) ~= "number" or cap <= 0 then add(errs, "category_caps." .. tostring(cat) .. " must be a positive number") end
      end
    end
  end
  if type(rs.rules) ~= "table" or #rs.rules == 0 then
    add(errs, "rules must be a non-empty array"); return errs
  end
  local seen = {}
  for i, r in ipairs(rs.rules) do
    local w = "rule[" .. i .. "]"
    if type(r) ~= "table" then add(errs, w .. " must be an object")
    else
      if type(r.id) ~= "string" or not r.id:match("^WAF%-%d%d%d%d$") then add(errs, w .. ": id must look like WAF-1234")
      elseif seen[r.id] then add(errs, w .. ": duplicate id " .. r.id)
      else seen[r.id] = true; w = r.id end
      if type(r.version) ~= "number" or r.version < 1 or r.version % 1 ~= 0 then add(errs, w .. ": version must be an integer >= 1") end
      if not M.STAGES[r.stage] then add(errs, w .. ": stage must be experimental, validated or disabled") end
      if not M.CATEGORIES[r.category] then add(errs, w .. ": unknown category " .. tostring(r.category)) end
      if type(r.description) ~= "string" or #r.description < 10 then add(errs, w .. ": description too short") end
      if type(r.score) ~= "number" or r.score < 1 or r.score > 100 then add(errs, w .. ": score must be 1..100") end
      if type(r.targets) ~= "table" or #r.targets == 0 then add(errs, w .. ": targets must be a non-empty array")
      else
        for _, t in ipairs(r.targets) do
          if not inspectors.valid_target(t) then add(errs, w .. ": unknown target " .. tostring(t)) end
        end
      end
      if r.apps ~= nil then                       -- optional per-rule app filter (INFRA_V2 6.2)
        if type(r.apps) ~= "table" or #r.apps == 0 or #r.apps > M.MAX_RULE_APPS then
          add(errs, w .. ": apps must be a non-empty array of at most " .. M.MAX_RULE_APPS .. " app ids")
        else
          for j, a in ipairs(r.apps) do
            if type(a) ~= "string" or #a > 31 or not a:match("^[a-z][a-z0-9%-]+$") then
              add(errs, w .. ": apps[" .. j .. "] must be an app id")
            end
          end
        end
      end
      for _, t in ipairs(r.transforms or {}) do
        if not normalize.names[t] then add(errs, w .. ": unknown transform " .. tostring(t)) end
      end
      if not detectors.OPERATORS[r.operator] then add(errs, w .. ": unknown operator " .. tostring(r.operator))
      elseif r.operator == "contains_any" then
        if type(r.values) ~= "table" or #r.values == 0 then add(errs, w .. ": contains_any needs a non-empty values array")
        else
          for j, v in ipairs(r.values) do
            -- an empty string matches every request; anything but a string errors on every request
            if type(v) ~= "string" or #v < M.MIN_VALUE_LEN then
              add(errs, w .. ": values[" .. j .. "] must be a string of at least " .. M.MIN_VALUE_LEN .. " characters")
            end
          end
        end
      elseif type(r.value) ~= "string" or #r.value < M.MIN_VALUE_LEN then
        add(errs, w .. ": " .. r.operator .. " needs a value of at least " .. M.MIN_VALUE_LEN .. " characters")
      elseif r.operator == "pattern" then
        local perr = M.pattern_problem(r.value)
        if perr then add(errs, w .. ": " .. perr) end
      end
    end
  end
  return errs
end

-- compile(ruleset) -> compiled | nil, errors. Disabled rules are dropped; transforms defaulted.
function M.compile(rs)
  local errs = M.validate(rs)
  if #errs > 0 then return nil, errs end
  local out = { version = rs.version, thresholds = rs.thresholds, category_caps = rs.category_caps or {},
                behavior = rs.behavior, rules = {} }
  for _, r in ipairs(rs.rules) do
    if r.stage ~= "disabled" then
      local c = {}
      for k, v in pairs(r) do c[k] = v end
      c.transforms = (r.transforms and #r.transforms > 0) and r.transforms or M.DEFAULT_TRANSFORMS
      c.chain_keys = normalize.chain_keys(c.transforms)   -- per-request transform memo (waf.core)
      out.rules[#out.rules + 1] = c
    end
  end
  return out
end

return M
