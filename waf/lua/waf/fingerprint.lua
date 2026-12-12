-- Cloudflare and HTTP behavioral fingerprinting signals. Pure Lua 5.1 / LuaJIT.
--
--   analyze(req) -> signals   array of {name, weight} tables
--
-- Signals feed into reputation.observe() as amplifiers; they never trigger a route change on their
-- own. Weights are intentionally lower than "honeypot" (150) or "scanner" (40): these signals
-- amplify confirmed attackers, they are not stand-alone identifiers.
--
-- req must be the sanitized request table from pipeline.sanitize():
--   req.cf.threat_score   number or nil  (from CF-Threat-Score header, 0-100 scale)
--   req.headers["user-agent"]  string or nil
--
-- Signals produced:
--   "cf_threat"  CF-Threat-Score >= 20 (weight 20) or >= 50 (weight 40)
--   "empty_ua"   User-Agent absent or blank (weight 15)
local M = {}

M.CF_THREAT_LOW  = 20   -- threshold: weight 20
M.CF_THREAT_HIGH = 50   -- threshold: weight 40
M.EMPTY_UA_W     = 15

function M.analyze(req)
  local signals = {}
  local cf = type(req.cf) == "table" and req.cf or {}

  -- Cloudflare Threat Score (IP reputation, available on all Cloudflare plans).
  local ts = tonumber(cf.threat_score)
  if ts and ts >= M.CF_THREAT_LOW then
    signals[#signals + 1] = { name = "cf_threat", weight = ts >= M.CF_THREAT_HIGH and 40 or 20 }
  end

  -- Empty User-Agent: uncommon in real browsers; combined with other signals it raises risk.
  local ua = type(req.headers) == "table" and req.headers["user-agent"]
  if ua == nil or ua == "" then
    signals[#signals + 1] = { name = "empty_ua", weight = M.EMPTY_UA_W }
  end

  return signals
end

return M
