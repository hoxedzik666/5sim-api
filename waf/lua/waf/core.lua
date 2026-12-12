-- WAF engine entry point. Pure Lua: no ngx calls here, so it runs in unit tests under LuaJIT and in
-- OpenResty unchanged (waf.ngx_adapter supplies the request table and acts on the decision).
--
--   local core = require "waf.core"
--   local compiled = assert(core.load(ruleset_table))
--   local d = core.evaluate(request, compiled, { mode = "monitor", stores = { ... } })
--   -- d = { action, recommended, score, score_total, matches, skipped, mode, ruleset_version, ratelimited }
--
--   core.inspect(request, compiled, opts) -> matches, skipped, values
--     The matching step alone (used by core.evaluate and waf.pipeline). opts (optional):
--       app        app id; rules with an `apps` list run only for those apps (no app: every rule runs)
--       skip_body  true -> the `body` target is not inspected (under-attack switch)
--     matches[i] = { id, category, score, stage, target, name }  name = argument/header name or nil
--     values[i]  = the transformed value that matched (for waf.payload_cache only; never put it into
--                  an event, a log line or a decision returned to the adapter)
local detectors = require "waf.detectors"
local inspectors = require "waf.inspectors"
local normalize = require "waf.normalize"
local ratelimit = require "waf.ratelimit"
local rules = require "waf.rules"
local scoring = require "waf.scoring"

local M = {}

M.load = rules.compile

-- cache: target -> { values, names, memos } for this request. Rules sharing a target collect it once,
-- and memos[i] keeps the transformed forms of values[i] per transform-chain prefix, so a value is
-- url-decoded once per request instead of once per rule (waf.normalize.apply_memo).
local function match_rule(rule, request, cache, skip_body)
  local list = rule.transforms or {}
  local keys = rule.chain_keys
  if not keys then                       -- a compiled table not built by rules.compile
    keys = normalize.chain_keys(list)
    rule.chain_keys = keys
  end
  for _, target in ipairs(rule.targets) do
    if not (skip_body and target == "body") then
      local c = cache[target]
      if not c then
        local values, names = inspectors.collect_named(request, target)
        c = { values, names, {} }
        cache[target] = c
      end
      local values, names, memos = c[1], c[2], c[3]
      for i = 1, #values do
        local memo = memos[i]
        if not memo then memo = {}; memos[i] = memo end
        local value = normalize.apply_memo(memo, values[i], list, keys)
        local hit, skipped = detectors.match(rule, value)
        if skipped then return nil, true end
        if hit then return target, false, names[i], value end
      end
    end
  end
  return nil, false
end

local function applies(rule, app)
  local list = rule.apps
  if app == nil or type(list) ~= "table" then return true end
  for i = 1, #list do if list[i] == app then return true end end
  return false
end

function M.inspect(request, compiled, opts)
  opts = opts or {}
  local matches, skipped, values, cache = {}, {}, {}, {}
  for _, rule in ipairs(compiled.rules) do
    if applies(rule, opts.app) then
      local target, was_skipped, name, value = match_rule(rule, request, cache, opts.skip_body)
      if was_skipped then
        skipped[#skipped + 1] = rule.id
      elseif target then
        matches[#matches + 1] = { id = rule.id, category = rule.category, score = rule.score,
                                  stage = rule.stage, target = target, name = name }
        values[#matches] = value
      end
    end
  end
  return matches, skipped, values
end

-- opts: mode ("monitor" default), stores = { ratelimit = dict, behavior = dict }, ratelimit = { limit, window }
function M.evaluate(request, compiled, opts)
  opts = opts or {}
  local mode = opts.mode or "monitor"
  if not scoring.MODES[mode] then error("unknown mode: " .. tostring(mode)) end
  local matches, skipped = M.inspect(request, compiled)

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
