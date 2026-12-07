-- WAF engine entry point. Pure Lua: no ngx calls here, so it runs in unit tests under LuaJIT and in
-- OpenResty unchanged (waf.ngx_adapter supplies the request table and acts on the decision).
--
--   local core = require "waf.core"
--   local compiled = assert(core.load(ruleset_table))
--   local d = core.evaluate(request, compiled, { mode = "monitor", stores = { ... } })
--   -- d = { action, recommended, score, score_total, matches, skipped, mode, ruleset_version, ratelimited }
local detectors = require "waf.detectors"
local inspectors = require "waf.inspectors"
local normalize = require "waf.normalize"
local ratelimit = require "waf.ratelimit"
local rules = require "waf.rules"
local scoring = require "waf.scoring"

local M = {}

M.load = rules.compile

local function match_rule(rule, request)
  for _, target in ipairs(rule.targets) do
    for _, raw in ipairs(inspectors.collect(request, target)) do
      local value = normalize.apply(raw, rule.transforms)
      local hit, skipped = detectors.match(rule, value)
      if skipped then return nil, true end
      if hit then return target end
    end
  end
  return nil, false
end

-- opts: mode ("monitor" default), stores = { ratelimit = dict, behavior = dict }, ratelimit = { limit, window }
function M.evaluate(request, compiled, opts)
  opts = opts or {}
  local mode = opts.mode or "monitor"
  if not scoring.MODES[mode] then error("unknown mode: " .. tostring(mode)) end
  local matches, skipped = {}, {}
  for _, rule in ipairs(compiled.rules) do
    local target, was_skipped = match_rule(rule, request)
    if was_skipped then
      skipped[#skipped + 1] = rule.id
    elseif target then
      matches[#matches + 1] = { id = rule.id, category = rule.category, score = rule.score,
                                stage = rule.stage, target = target }
    end
  end

  local stores = opts.stores or {}
  local client = request.client_ip or "unknown"
  local bonus = ratelimit.behavior_bonus(stores.behavior, client, compiled.behavior)
  local score, total = scoring.aggregate(matches, compiled, bonus)
  local recommended = scoring.recommend(score, compiled.thresholds)

  local limited, store_error = false, nil
  if stores.ratelimit and opts.ratelimit then
    local allowed, _, err = ratelimit.check(stores.ratelimit, "rl:" .. client, opts.ratelimit.limit, opts.ratelimit.window)
    store_error = err
    if not allowed then
      limited = true
      if recommended == "allow" then recommended = "challenge" end
    end
  end
  -- Only validated matches flag a client: experimental rules must never lead to challenge or block,
  -- not even indirectly through the behaviour bonus (policy section 4).
  for _, m in ipairs(matches) do
    if m.stage == "validated" then
      ratelimit.mark_flagged(stores.behavior, client, compiled.behavior)
      break
    end
  end

  return {
    mode = mode, recommended = recommended, action = scoring.action(mode, recommended), score = score,
    score_total = total, matches = matches, skipped = skipped, ratelimited = limited,
    ruleset_version = compiled.version, store_error = store_error,
  }
end

return M
