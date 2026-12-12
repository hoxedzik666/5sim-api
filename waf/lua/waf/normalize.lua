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

-- Full-width ASCII (U+FF01-U+FF5E, EF BC 81..EF BD 9E) -> ASCII (0x21..0x7E).
-- Attackers encode SQL/JS keywords as fullwidth Unicode to bypass substring checks:
--   ｕｎｉｏｎ ｓｅｌｅｃｔ  ->  union select
-- Only the fullwidth block is changed; other multibyte sequences are passed through unchanged.
-- EF BC [81-BF]: subtract 0x60 to get ASCII 0x21-0x5F.
-- EF BD [80-9E]: subtract 0x20 to get ASCII 0x60-0x7E.
function transforms.unicode_normalize(s)
  local out, i, n = {}, 1, #s
  while i <= n do
    local b1 = s:byte(i)
    if b1 == 0xEF and i + 2 <= n then
      local b2, b3 = s:byte(i + 1), s:byte(i + 2)
      if b2 == 0xBC and b3 >= 0x81 and b3 <= 0xBF then
        out[#out + 1] = string.char(b3 - 0x60)
        i = i + 3
      elseif b2 == 0xBD and b3 >= 0x80 and b3 <= 0x9E then
        out[#out + 1] = string.char(b3 - 0x20)
        i = i + 3
      else
        out[#out + 1] = string.char(b1); i = i + 1
      end
    else
      out[#out + 1] = string.char(b1); i = i + 1
    end
  end
  return table.concat(out)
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
