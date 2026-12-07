-- Risk scoring and the mode -> action decision.
--
-- score_total: every matched rule (experimental included) - for analysis and false-positive work.
-- score:       validated rules only, category caps applied, plus the behaviour bonus - the only score
--              that can lead to challenge or block. Experimental rules can never block (policy §4).
local M = {}

M.MODES = { monitor = true, challenge = true, enforce = true }
local RANK = { allow = 0, challenge = 1, block = 2 }

function M.aggregate(matches, ruleset, behavior_bonus)
  local total, per_category = 0, {}
  for _, m in ipairs(matches) do
    total = total + m.score
    if m.stage == "validated" then
      per_category[m.category] = (per_category[m.category] or 0) + m.score
    end
  end
  local score = 0
  for cat, s in pairs(per_category) do
    local cap = ruleset.category_caps[cat]
    score = score + ((cap and s > cap) and cap or s)
  end
  return score + (behavior_bonus or 0), total
end

function M.recommend(score, thresholds)
  if score >= thresholds.block then return "block" end
  if score >= thresholds.challenge then return "challenge" end
  return "allow"
end

-- monitor: never interferes, flags with "log"; challenge: block is downgraded to challenge;
-- enforce: the recommendation is applied.
function M.action(mode, recommended)
  if not M.MODES[mode] then error("unknown mode: " .. tostring(mode)) end
  if mode == "monitor" then return recommended == "allow" and "allow" or "log" end
  if mode == "challenge" and RANK[recommended] > RANK.challenge then return "challenge" end
  return recommended
end

return M
