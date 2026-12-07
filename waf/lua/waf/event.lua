-- WAF event, schema 1 (documented in ai-engineering/canonical/standards/waf-event-schema.md and
-- validated by `aie waf events`). Events never carry header values, cookies, query strings or bodies:
-- only rule ids, scores and the request line's path (with /d/<token> masked).
local M = {}

M.SCHEMA = 1
M.PREFIX = "waf_event "

local function path_only(uri)
  uri = tostring(uri or "/")
  local p = uri:match("^[^?#]*") or "/"
  -- Delivery Hub one-time links: the token is a credential (the app's access log masks it too).
  p = p:gsub("^/d/[^/]+", "/d/[REDACTED]")
  if #p > 512 then p = p:sub(1, 512) end
  return p
end

-- ctx.array_mt marks arrays so empty ones encode as [] (cjson.empty_array_mt or waf.json.array_mt).
function M.build(request, decision, ctx)
  ctx = ctx or {}
  local matches = {}
  for i, m in ipairs(decision.matches) do
    matches[i] = { id = m.id, category = m.category, score = m.score, stage = m.stage, target = m.target }
  end
  return {
    schema = M.SCHEMA,
    ts = ctx.ts or 0,
    request_id = ctx.request_id or "",
    client_ip = request.client_ip or "",
    host = request.host or "",
    method = request.method or "",
    path = path_only(request.uri),
    mode = decision.mode,
    action = decision.action,
    recommended = decision.recommended,
    score = decision.score,
    score_total = decision.score_total,
    ruleset_version = decision.ruleset_version,
    ratelimited = decision.ratelimited and true or false,
    skipped = setmetatable(decision.skipped or {}, ctx.array_mt),
    matches = setmetatable(matches, ctx.array_mt),
  }
end

return M
