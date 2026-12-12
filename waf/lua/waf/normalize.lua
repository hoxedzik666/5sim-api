-- Transformations applied to inspected values before detection (per rule, in order).
-- All functions are pure and bounded: inputs longer than MAX_LEN are truncated first so a huge
-- argument cannot make inspection expensive.
local M = {}

M.MAX_LEN = 8192

-- Lookup tables (built once) instead of a Lua callback per match: gsub with a table is several times
-- faster, and every transform returns its input unchanged when there is nothing to do (fast path).
local HEX = {}
do
  local digits = "0123456789abcdefABCDEF"
  for i = 1, #digits do
    for j = 1, #digits do
      local h = digits:sub(i, i) .. digits:sub(j, j)
      HEX[h] = string.char(tonumber(h, 16))
    end
  end
end

-- Full-width ASCII: EF BC 81..BF -> 0x21..0x5F, EF BD 80..9E -> 0x60..0x7E (see unicode_normalize).
local FULLWIDTH = {}
for b = 0x81, 0xBF do FULLWIDTH["\239\188" .. string.char(b)] = string.char(b - 0x60) end
for b = 0x80, 0x9E do FULLWIDTH["\239\189" .. string.char(b)] = string.char(b - 0x20) end

local ENTITIES = { lt = "<", gt = ">", quot = '"', apos = "'", amp = "&" }

local function urldecode_once(s)
  if not s:find("[%%+]") then return s end
  s = s:gsub("+", " ")
  return (s:gsub("%%(%x%x)", HEX))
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

function transforms.remove_nulls(s)
  if not s:find("\0", 1, true) then return s end
  return (s:gsub("%z", ""))
end

-- Fast path: no whitespace other than single spaces means the result would equal the input.
function transforms.compress_ws(s)
  if not s:find("[\t-\r]") and not s:find("  ", 1, true) then return s end
  return (s:gsub("%s+", " "))
end

function transforms.html_entity_decode(s)
  if not s:find("&", 1, true) then return s end
  local named = ENTITIES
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
-- A 3-byte EF BC/BD xx sequence outside the two ranges is not in FULLWIDTH and is kept as it is.
function transforms.unicode_normalize(s)
  if not s:find("\239", 1, true) then return s end
  return (s:gsub("\239[\188\189][\128-\191]", FULLWIDTH))
end

M.names = {}
for name in pairs(transforms) do M.names[name] = true end

local function bound(value)
  if type(value) ~= "string" then value = tostring(value) end
  if #value > M.MAX_LEN then value = value:sub(1, M.MAX_LEN) end
  return value
end

function M.apply(value, list)
  value = bound(value)
  for _, name in ipairs(list or {}) do
    local fn = transforms[name]
    if not fn then error("unknown transform: " .. tostring(name)) end
    value = fn(value)
  end
  return value
end

-- chain_keys(list) -> keys; keys[i] names the prefix list[1..i] ("urldecode_multi,lowercase").
function M.chain_keys(list)
  local keys, acc = {}, nil
  for i, name in ipairs(list) do
    acc = acc and (acc .. "," .. name) or name
    keys[i] = acc
  end
  return keys
end

-- apply_memo(memo, value, list, keys) -> the same result as apply(value, list).
-- memo is one table per inspected value for one request; it keeps every intermediate prefix result,
-- so rules whose transform chains share a prefix (most start with urldecode_multi) do not repeat it.
-- keys = M.chain_keys(list), precomputed by waf.rules.compile.
function M.apply_memo(memo, value, list, keys)
  local n = #list
  local start, cur = 0, nil
  for i = n, 1, -1 do
    local v = memo[keys[i]]
    if v ~= nil then
      if i == n then return v end
      start, cur = i, v
      break
    end
  end
  if cur == nil then
    cur = memo[""]
    if cur == nil then cur = bound(value); memo[""] = cur end
  end
  for i = start + 1, n do
    local fn = transforms[list[i]]
    if not fn then error("unknown transform: " .. tostring(list[i])) end
    cur = fn(cur)
    memo[keys[i]] = cur
  end
  return cur
end

return M
