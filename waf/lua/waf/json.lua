-- Minimal JSON encode/decode for environments without lua-cjson (unit tests under plain LuaJIT).
-- In OpenResty the engine prefers cjson.safe; this module is the fallback and must stay small.
local M = {}

local escapes = { ['"'] = '\\"', ['\\'] = '\\\\', ['\b'] = '\\b', ['\f'] = '\\f',
                  ['\n'] = '\\n', ['\r'] = '\\r', ['\t'] = '\\t' }

local function is_array(t)
  local n = 0
  for k in pairs(t) do
    if type(k) ~= "number" or k < 1 or k % 1 ~= 0 then return false end
    n = n + 1
  end
  for i = 1, n do if t[i] == nil then return false end end
  return true, n
end

local encode_value

local function encode_string(s)
  return '"' .. s:gsub('[%c"\\]', function(c)
    return escapes[c] or string.format("\\u%04x", c:byte())
  end) .. '"'
end

encode_value = function(v, depth)
  depth = depth or 0
  if depth > 32 then error("json: nesting too deep") end
  local t = type(v)
  if v == nil or v == M.null then return "null"
  elseif t == "boolean" then return tostring(v)
  elseif t == "number" then
    if v ~= v or v == math.huge or v == -math.huge then error("json: cannot encode non-finite number") end
    if v % 1 == 0 and v > -1e15 and v < 1e15 then return string.format("%d", v) end
    return string.format("%.14g", v)
  elseif t == "string" then return encode_string(v)
  elseif t == "table" then
    local arr, n = is_array(v)
    local out = {}
    if arr and (n > 0 or getmetatable(v) == M.array_mt) then
      for i = 1, n do out[i] = encode_value(v[i], depth + 1) end
      return "[" .. table.concat(out, ",") .. "]"
    end
    local keys = {}
    for k in pairs(v) do
      if type(k) ~= "string" then error("json: object keys must be strings") end
      keys[#keys + 1] = k
    end
    table.sort(keys)
    for i, k in ipairs(keys) do out[i] = encode_string(k) .. ":" .. encode_value(v[k], depth + 1) end
    return "{" .. table.concat(out, ",") .. "}"
  end
  error("json: cannot encode " .. t)
end

M.null = setmetatable({}, { __tostring = function() return "null" end })
M.array_mt = {}

function M.encode(v) return encode_value(v, 0) end

-- Decoder -------------------------------------------------------------------
local function decode_error(str, pos, msg)
  error(string.format("json: %s at position %d", msg, pos), 0)
end

local function skip_ws(str, pos)
  local _, e = str:find("^[ \n\r\t]*", pos)
  return e + 1
end

local parse

local function parse_string(str, pos)
  local out, i = {}, pos + 1
  while true do
    local c = str:sub(i, i)
    if c == "" then decode_error(str, i, "unterminated string") end
    if c == '"' then return table.concat(out), i + 1 end
    if c == "\\" then
      local n = str:sub(i + 1, i + 1)
      local map = { b = "\b", f = "\f", n = "\n", r = "\r", t = "\t", ['"'] = '"', ["\\"] = "\\", ["/"] = "/" }
      if map[n] then out[#out + 1] = map[n]; i = i + 2
      elseif n == "u" then
        local hex = str:sub(i + 2, i + 5)
        if not hex:match("^%x%x%x%x$") then decode_error(str, i, "bad unicode escape") end
        local code = tonumber(hex, 16)
        if code < 0x80 then out[#out + 1] = string.char(code)
        elseif code < 0x800 then
          out[#out + 1] = string.char(0xC0 + math.floor(code / 64), 0x80 + code % 64)
        else
          out[#out + 1] = string.char(0xE0 + math.floor(code / 4096), 0x80 + math.floor(code / 64) % 64, 0x80 + code % 64)
        end
        i = i + 6
      else decode_error(str, i, "bad escape") end
    elseif c:byte() < 32 then decode_error(str, i, "control character in string")
    else out[#out + 1] = c; i = i + 1 end
  end
end

parse = function(str, pos, depth)
  if depth > 64 then decode_error(str, pos, "nesting too deep") end
  pos = skip_ws(str, pos)
  local c = str:sub(pos, pos)
  if c == "{" then
    local obj = {}
    pos = skip_ws(str, pos + 1)
    if str:sub(pos, pos) == "}" then return obj, pos + 1 end
    while true do
      pos = skip_ws(str, pos)
      if str:sub(pos, pos) ~= '"' then decode_error(str, pos, "expected string key") end
      local key
      key, pos = parse_string(str, pos)
      pos = skip_ws(str, pos)
      if str:sub(pos, pos) ~= ":" then decode_error(str, pos, "expected ':'") end
      obj[key], pos = parse(str, pos + 1, depth + 1)
      pos = skip_ws(str, pos)
      local d = str:sub(pos, pos)
      if d == "}" then return obj, pos + 1 end
      if d ~= "," then decode_error(str, pos, "expected ',' or '}'") end
      pos = pos + 1
    end
  elseif c == "[" then
    local arr = setmetatable({}, M.array_mt)
    pos = skip_ws(str, pos + 1)
    if str:sub(pos, pos) == "]" then return arr, pos + 1 end
    while true do
      arr[#arr + 1], pos = parse(str, pos, depth + 1)
      pos = skip_ws(str, pos)
      local d = str:sub(pos, pos)
      if d == "]" then return arr, pos + 1 end
      if d ~= "," then decode_error(str, pos, "expected ',' or ']'") end
      pos = pos + 1
    end
  elseif c == '"' then return parse_string(str, pos)
  elseif str:sub(pos, pos + 3) == "true" then return true, pos + 4
  elseif str:sub(pos, pos + 4) == "false" then return false, pos + 5
  elseif str:sub(pos, pos + 3) == "null" then return M.null, pos + 4
  else
    local num = str:match("^-?%d+%.?%d*[eE]?[-+]?%d*", pos)
    if num and num ~= "" and num ~= "-" then return tonumber(num), pos + #num end
    decode_error(str, pos, "unexpected character '" .. c .. "'")
  end
end

-- decode(str) -> value | nil, err   (never throws)
function M.decode(str)
  if type(str) ~= "string" then return nil, "json: input must be a string" end
  local ok, value, pos = pcall(parse, str, 1, 0)
  if not ok then return nil, value end
  pos = skip_ws(str, pos)
  if pos <= #str then return nil, "json: trailing data at position " .. pos end
  return value
end

return M
