-- Inspectors turn a request table into named targets that rules can match.
--
-- Request table (built by waf.ngx_adapter in OpenResty, or read from fixtures in tests):
--   { method = "GET", uri = "/path", args = { q = "x", ids = { "1", "2" } },
--     headers = { ["user-agent"] = "..." }, client_ip = "203.0.113.7", host = "example.org",
--     body = nil }
--
-- Targets: method, uri, args (values), args_names, headers (values, except SENSITIVE), user_agent,
-- header:<name>, body. Values are returned as arrays of strings, bounded by MAX_VALUES.
local M = {}

M.MAX_VALUES = 200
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

local function collect(request, target, names)
  local out = {}
  if target == "method" then push(out, request.method)
  elseif target == "uri" then push(out, request.uri)
  elseif target == "args" then
    for _, k in ipairs(sorted_keys(request.args)) do push(out, request.args[k], names, tostring(k)) end
  elseif target == "args_names" then
    for _, k in ipairs(sorted_keys(request.args)) do push(out, k) end
  elseif target == "headers" then
    for _, k in ipairs(sorted_keys(request.headers)) do
      local lk = tostring(k):lower()
      if not M.SENSITIVE[lk] then push(out, request.headers[k], names, lk) end
    end
  elseif target == "user_agent" then push(out, (request.headers or {})["user-agent"], names, "user-agent")
  elseif target == "body" then push(out, request.body)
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
