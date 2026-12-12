-- Inspectors turn a request table into named targets that rules can match.
--
-- Request table (built by waf.ngx_adapter in OpenResty, or read from fixtures in tests):
--   { method = "GET", uri = "/path", args = { q = "x", ids = { "1", "2" } },
--     headers = { ["user-agent"] = "..." }, client_ip = "203.0.113.7", host = "example.org",
--     body = nil }
--
-- Targets: method, uri, args (values), args_names, headers (values, except SENSITIVE), user_agent,
-- header:<name>, body. Values are returned as arrays of strings, bounded by MAX_VALUES.
--
-- Inspection limits must not become a bypass (padding the request until the payload falls outside):
--   args_overflow  optional request field: the raw query string, set by the adapter when nginx
--                  returned only the first N arguments ("truncated"). The `args` target inspects it as
--                  one extra value (after the parsed ones, even past MAX_VALUES), so an argument beyond
--                  the parse limit is still seen; rules decode it with their urldecode transform.
--   body           longer than BODY_WINDOW bytes: inspected as overlapping windows of BODY_WINDOW bytes
--                  (BODY_OVERLAP shared between neighbours, so a needle up to BODY_OVERLAP bytes long,
--                  as sent, is never split), at most MAX_BODY_WINDOWS; waf.normalize would otherwise cut
--                  every value to MAX_LEN and nothing after the first 8 KB would be inspected.
local normalize = require "waf.normalize"

local M = {}

M.MAX_VALUES = 200
M.BODY_WINDOW = normalize.MAX_LEN
M.BODY_OVERLAP = 512
M.MAX_BODY_WINDOWS = 16          -- 16 x 7.5 KB of stride: ~120 KB, above the adapter's 64 KB max_body
-- Inspected for attacks only through explicit header:<name> targets; never logged.
M.SENSITIVE = { authorization = true, cookie = true, ["proxy-authorization"] = true }

M.TARGETS = { method = true, uri = true, args = true, args_names = true, headers = true,
              user_agent = true, body = true }

local function push(out, v, names, name)
  if #out >= M.MAX_VALUES then return end
  if type(v) == "table" then
    for _, item in ipairs(v) do push(out, item, names, name) end
  elseif v ~= nil and v ~= true then
    out[#out + 1] = tostring(v)
    if names then names[#out] = name end
  end
end

local function sorted_keys(t)
  local keys = {}
  for k in pairs(t or {}) do keys[#keys + 1] = k end
  table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
  return keys
end

function M.valid_target(name)
  return M.TARGETS[name] or (type(name) == "string" and name:match("^header:[%w%-]+$") ~= nil)
end

-- body_windows(s) -> array of overlapping slices covering s (just { s } when it fits in one window).
function M.body_windows(s)
  local win, step = M.BODY_WINDOW, M.BODY_WINDOW - M.BODY_OVERLAP
  if #s <= win then return { s } end
  local out, start = {}, 1
  while start <= #s and #out < M.MAX_BODY_WINDOWS do
    out[#out + 1] = s:sub(start, start + win - 1)
    if start + win - 1 >= #s then break end
    start = start + step
  end
  return out
end

local function collect(request, target, names)
  local out = {}
  if target == "method" then push(out, request.method)
  elseif target == "uri" then push(out, request.uri)
  elseif target == "args" then
    for _, k in ipairs(sorted_keys(request.args)) do push(out, request.args[k], names, tostring(k)) end
    if type(request.args_overflow) == "string" and request.args_overflow ~= "" then
      out[#out + 1] = request.args_overflow    -- past MAX_VALUES on purpose; no name (raw query string)
    end
  elseif target == "args_names" then
    for _, k in ipairs(sorted_keys(request.args)) do push(out, k) end
  elseif target == "headers" then
    for _, k in ipairs(sorted_keys(request.headers)) do
      local lk = tostring(k):lower()
      if not M.SENSITIVE[lk] then push(out, request.headers[k], names, lk) end
    end
  elseif target == "user_agent" then push(out, (request.headers or {})["user-agent"], names, "user-agent")
  elseif target == "body" then
    if type(request.body) == "string" then
      for _, w in ipairs(M.body_windows(request.body)) do out[#out + 1] = w end
    else
      push(out, request.body)
    end
  else
    local name = target:match("^header:([%w%-]+)$")
    if name then push(out, (request.headers or {})[name:lower()], names, name:lower()) end
  end
  return out
end

-- Returns an array of string values for one target name.
function M.collect(request, target) return collect(request, target, nil) end

-- collect_named(request, target) -> values, names
-- names[i] is the argument or header name values[i] came from (lowercased for headers), nil for
-- method, uri, args_names and body. Names are attacker-controlled data: callers use them only to
-- decide what may be recorded (payload_cache), never in events or logs.
function M.collect_named(request, target)
  local names = {}
  local values = collect(request, target, names)
  return values, names
end

return M
