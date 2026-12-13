-- WAF events (ai-engineering/canonical/standards/waf-event-schema.md, validated by `aie waf events`).
-- Events never carry header values, cookies, query strings, bodies, payload excerpts or tokens: only
-- rule ids, scores, the request line's path (with /d/<token> and /o/<token> masked, see path_only) and
-- fixed-vocabulary fields.
--
--   build(request, decision, ctx) -> event table
--     schema 2 when the decision comes from waf.pipeline (it has `app`); schema 1 for a plain
--     waf.core.evaluate decision (legacy adapter), unchanged.
--     ctx = { ts, request_id, array_mt (cjson.empty_array_mt or waf.json.array_mt), status? }
--   Schema 2 adds (contract section 8, INFRA_V2 6.10):
--     app                app id or "default"
--     would              monitor mode only: allow | deceive | challenge
--     deception_profile  only when action == "deceive"
--     reputation         { score, state } before this request
--     payload_ids        payload-cache fingerprints (8 hex), at most MAX_PAYLOAD_IDS
--     country            CF-IPCountry: two uppercase letters, "T1" (Tor) or "XX" for anything else
--     cf_ray             CF-Ray when it is 1..64 characters of [A-Za-z0-9-]; omitted otherwise
--     signals            subset of SIGNALS, unique
--   host is cut to 255 bytes and method to 32 bytes (both attacker-controlled).
local M = {}

local sub, match, gsub, lower, char = string.sub, string.match, string.gsub, string.lower, string.char
local floor = math.floor

M.SCHEMA = 2
M.PREFIX = "waf_event "
M.MAX_PAYLOAD_IDS = 16
-- The consumer's limits (panels/waf_panel/eventschema.py): an event over them is rejected whole, so the
-- producer keeps the strongest matches instead of losing the event.
M.MAX_MATCHES = 64
M.MAX_SKIPPED = 32
M.SIGNALS = { honeypot = true, canary = true, scanner = true, ["404-burst"] = true, ratelimit = true }
M.REP_STATES = { clean = true, watch = true, suspicious = true, confirmed = true }
M.WOULD = { allow = true, deceive = true, challenge = true }

-- Bearer-token routes of the Delivery Hub: /d/<token> (delivery links) and /o/<token> (XMR order pages).
-- Per prefix, the only route suffixes an event may keep; any other text after the token is dropped.
M.TOKEN_ROUTES = {
  d = { ["/claim"] = true, ["/status"] = true, ["/start-handoff"] = true, ["/session"] = true,
        ["/key.asc"] = true },
  o = { ["/refund-address"] = true, ["/cancel"] = true },
}
M.MAX_PATH = 512
M.DECODE_PASSES = 3   -- the WAF's maximum URL decode depth (normalize.urldecode_multi)

local function hex_byte(h) return char(tonumber(h, 16)) end

-- path_only(uri) -> string: the path of a request-target (query and fragment dropped), cut to MAX_PATH
-- bytes. The module receives the RAW request-target (ngx.var.request_uri: percent-encoded, not
-- normalised). Werkzeug matches routes after the WSGI server percent-decoded PATH_INFO once and merges
-- repeated slashes (Map.merge_slashes, redirecting to the merged URL), so masking looks at the raw path
-- and up to DECODE_PASSES percent-decoded readings, each with runs of '/' merged. When any reading starts
-- with /d/<segment> or /o/<segment> (first segment case-insensitive: /D/, /O/, %64, %44, %6F, %4F) the
-- event path becomes "/<d|o>/[REDACTED]" plus the suffix only if that reading's suffix is on the prefix's
-- allow-list (TOKEN_ROUTES); otherwise the suffix is dropped too, so attacker-controlled suffixes cannot
-- reintroduce the token in another representation. Redaction only: routing and inspection use the
-- original URI. Paths that need more than DECODE_PASSES decodes are not masked (Werkzeug decodes once,
-- so they do not reach a token route); `/o`, `/o/`, `/ox/...` and `/x/o/...` are not token routes.
local function path_only(uri)
  uri = tostring(uri or "/")
  local p = match(uri, "^[^?#]*") or "/"
  local candidate = p
  for _ = 0, M.DECODE_PASSES do
    local merged = gsub(candidate, "//+", "/")
    local prefix, suffix = match(merged, "^/([dDoO])/[^/]+(.*)$")
    if prefix then
      prefix = lower(prefix)
      if M.TOKEN_ROUTES[prefix][suffix] then
        p = "/" .. prefix .. "/[REDACTED]" .. suffix
      else
        p = "/" .. prefix .. "/[REDACTED]"
      end
      break
    end
    local decoded = gsub(candidate, "%%(%x%x)", hex_byte)
    if decoded == candidate then break end
    candidate = decoded
  end
  if #p > M.MAX_PATH then p = sub(p, 1, M.MAX_PATH) end
  return p
end
M.path_only = path_only

local function matches_of(decision, array_mt)
  local list = decision.matches or {}
  local order = {}
  for i = 1, #list do order[i] = i end
  if #order > M.MAX_MATCHES then  -- highest score first, rule order on ties
    local function sc(i) local v = list[i].score; return type(v) == "number" and v == v and v or 0 end
    table.sort(order, function(a, b)
      local sa, sb = sc(a), sc(b)
      if sa ~= sb then return sa > sb end
      return a < b
    end)
    for i = #order, M.MAX_MATCHES + 1, -1 do order[i] = nil end
    table.sort(order)
  end
  local matches = {}
  for i, k in ipairs(order) do
    local m = list[k]
    matches[i] = { id = m.id, category = m.category, score = m.score, stage = m.stage, target = m.target }
  end
  return setmetatable(matches, array_mt)
end

local function skipped_of(decision, array_mt)
  local list, out = decision.skipped or {}, {}
  for i = 1, math.min(#list, M.MAX_SKIPPED) do out[i] = list[i] end
  return setmetatable(out, array_mt)
end

local function build_v1(request, decision, ctx)
  return {
    schema = 1,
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
    skipped = skipped_of(decision, ctx.array_mt),
    matches = matches_of(decision, ctx.array_mt),
  }
end

local function bounded(v, max)
  if type(v) ~= "string" then return "" end
  if #v > max then v = sub(v, 1, max) end
  return v
end

function M.country(v)
  if type(v) == "string" and #v == 2 and (match(v, "^[A-Z][A-Z]$") or v == "T1") then return v end
  return "XX"
end

function M.cf_ray(v)
  if type(v) == "string" and #v >= 1 and #v <= 64 and match(v, "^[%w%-]+$") then return v end
  return nil
end

local function app_id(v)
  if type(v) == "string" and #v <= 31 and match(v, "^[a-z][a-z0-9%-]+$") then return v end
  return "default"
end

local function signals_of(list, array_mt)
  local out, seen = {}, {}
  if type(list) == "table" then
    for i = 1, math.min(#list, 16) do
      local s = list[i]
      if M.SIGNALS[s] and not seen[s] then seen[s] = true; out[#out + 1] = s end
    end
  end
  return setmetatable(out, array_mt)
end

local function payload_ids_of(list, array_mt)
  local out = {}
  if type(list) == "table" then
    for i = 1, #list do
      if #out >= M.MAX_PAYLOAD_IDS then break end
      local id = list[i]
      if type(id) == "string" and match(id, "^%x%x%x%x%x%x%x%x$") then out[#out + 1] = id end
    end
  end
  return setmetatable(out, array_mt)
end

local function reputation_of(r)
  local score, state = 0, "clean"
  if type(r) == "table" then
    if type(r.score) == "number" and r.score == r.score and r.score >= 0 and r.score < math.huge then
      score = floor(r.score * 100 + 0.5) / 100
    end
    if M.REP_STATES[r.state] then state = r.state end
  end
  return { score = score, state = state }
end

function M.build(request, decision, ctx)
  ctx = ctx or {}
  request = request or {}
  if decision.app == nil then return build_v1(request, decision, ctx) end
  local cf = type(request.cf) == "table" and request.cf or {}
  local e = {
    schema = M.SCHEMA,
    ts = ctx.ts or 0,
    request_id = bounded(ctx.request_id, 64),
    client_ip = bounded(request.client_ip, 64),
    host = bounded(request.host, 255),
    method = bounded(request.method, 32),
    path = path_only(request.uri),
    mode = decision.mode,
    action = decision.action,
    recommended = decision.recommended,
    score = decision.score,
    score_total = decision.score_total,
    ruleset_version = decision.ruleset_version or "",
    ratelimited = decision.ratelimited and true or false,
    skipped = skipped_of(decision, ctx.array_mt),
    matches = matches_of(decision, ctx.array_mt),
    app = app_id(decision.app),
    reputation = reputation_of(decision.reputation),
    payload_ids = payload_ids_of(decision.payload_ids, ctx.array_mt),
    country = M.country(cf.country),
    signals = signals_of(decision.signals, ctx.array_mt),
  }
  if decision.mode == "monitor" and M.WOULD[decision.would] then e.would = decision.would end
  if decision.action == "deceive" and type(decision.deception_profile) == "string"
      and match(decision.deception_profile, "^[a-z0-9][a-z0-9%-]*$") and #decision.deception_profile <= 40 then
    e.deception_profile = decision.deception_profile
  end
  local ray = M.cf_ray(cf.ray)
  if ray then e.cf_ray = ray end
  if type(ctx.status) == "number" and ctx.status % 1 == 0 and ctx.status >= 100 and ctx.status <= 599 then
    e.status = ctx.status
  end
  return e
end

return M
