-- Transformations applied to inspected values before detection (per rule, in order).
-- All functions are pure and bounded: inputs longer than MAX_LEN are truncated first so a huge
-- argument cannot make inspection expensive.
local M = {}

M.MAX_LEN = 8192

local function urldecode_once(s)
  s = s:gsub("+", " ")
  return (s:gsub("%%(%x%x)", function(h) return string.char(tonumber(h, 16)) end))
end

local transforms = {}

function transforms.lowercase(s) return s:lower() end

function transforms.urldecode(s) return urldecode_once(s) end

-- Repeated decoding catches double-encoded payloads (%2527 -> %27 -> '); capped at 3 rounds.
function transforms.urldecode_multi(s)
  for _ = 1, 3 do
    local d = urldecode_once(s)
    if d == s then break end
    s = d
  end
  return s
end

function transforms.remove_nulls(s) return (s:gsub("%z", "")) end

function transforms.compress_ws(s) return (s:gsub("%s+", " ")) end

function transforms.html_entity_decode(s)
  local named = { lt = "<", gt = ">", quot = '"', apos = "'", amp = "&" }
  s = s:gsub("&#[xX](%x+);?", function(h)
    local n = tonumber(h, 16); return (n and n < 256) and string.char(n) or ""
  end)
  s = s:gsub("&#(%d+);?", function(d)
    local n = tonumber(d); return (n and n < 256) and string.char(n) or ""
  end)
  return (s:gsub("&(%a+);", function(n) return named[n:lower()] or ("&" .. n .. ";") end))
end

-- Resolve ./, ../, duplicate and back slashes the way a backend might. Use it for path-based rules
-- (honeypot paths, admin areas); detect traversal itself on the decoded raw value (it removes ../).
function transforms.normalize_path(s)
  s = s:gsub("\\", "/")
  local parts = {}
  for seg in s:gmatch("[^/]+") do
    if seg == ".." then
      if #parts > 0 then parts[#parts] = nil end
    elseif seg ~= "." then
      parts[#parts + 1] = seg
    end
  end
  return "/" .. table.concat(parts, "/")
end

M.names = {}
for name in pairs(transforms) do M.names[name] = true end

function M.apply(value, list)
  if type(value) ~= "string" then value = tostring(value) end
  if #value > M.MAX_LEN then value = value:sub(1, M.MAX_LEN) end
  for _, name in ipairs(list or {}) do
    local fn = transforms[name]
    if not fn then error("unknown transform: " .. tostring(name)) end
    value = fn(value)
  end
  return value
end

return M
