-- Payload cache (INFRA_V2 section 6.7): redacted excerpts of matched values, kept apart from events
-- (the event schema forbids payloads). Pure Lua 5.1 / LuaJIT; the store is injected.
--
--   fnv1a(s)        -> number            FNV-1a 32-bit over the first MAX_FP_INPUT bytes (nil for non-strings)
--   fingerprint(s)  -> "8 hex chars"     hex of fnv1a; identical under LuaJIT and Lua 5.1
--   excerpt(s)      -> string            REDACT FIRST (credential shapes as in aie, /d/<token> and
--                                        /o/<token> also percent-encoded, alphanumeric runs of
--                                        XMR_MIN_RUN+ chars = Monero addresses), then truncate to
--                                        EXCERPT_LEN bytes on a UTF-8 boundary
--   display(s)      -> string            printable form: C0/C1 controls, DEL, bidi controls, zero-width
--                                        characters and invalid UTF-8 escaped as \u{XXXX} / \x{HH}
--   base64(s)       -> string            standard base64 with padding
--   record(store, match, value, ctx, now) -> id | nil, err
--       match = { id, category, target, stage }
--       ctx   = { app, client_ip, name, sensitive_header, allowlisted, ttl }
--         name: the argument or header name the value came from. Values whose name looks like a
--         credential (secret_key) are never recorded; targets "args" and "headers" require a name
--         (no name -> not recorded), and a header name must not be in SENSITIVE_HEADERS.
--     * a fingerprint hit whose check hash (h2) differs is a collision: nil, "...collision..." (not merged)
--       store = ngx.shared.DICT-like: get(key) -> value | nil[, err] ; set(key, value, ttl) -> ok[, err]
--     * never records sensitive targets (Authorization, Cookie, Proxy-Authorization, X-Api-Key), requests
--       with ctx.sensitive_header, or allowlisted clients: returns nil, nil (a skip, not an error)
--     * validated matches store excerpt_b64 + display + up to MAX_IPS recent unique client IPs;
--       experimental (or stage-less) matches keep the fingerprint, rule metadata and count only (L1)
--     * entry = JSON { id, rule, category, target, app, stage, first, last, count[, excerpt_b64, display, ips] }
--       under "p:" .. id with ttl ctx.ttl or DEFAULT_TTL (30 days)
--     * the stored entry also carries `h2` (check hash, collision detection); it is internal and never
--       leaves the gateway: use export(entry) before pushing an entry anywhere
--     * store errors (nil/false + err, or a raised error) -> nil, "payload_cache: ..." (fail open)
--     * a store that is not a table or a non-number `now` is a programmer error -> error()
--   export(entry)   -> table | nil       copy with only EXPORT_FIELDS (contract INFRA_V2_CONTRACTS
--                                        section 4: id, rule, category, target, app, stage, first, last,
--                                        count[, excerpt_b64, display, ips]); drops h2 and anything else;
--                                        nil for a non-table or an entry without id/count/first
--                                        (decode the stored JSON first; ips keeps json.array_mt)
local json = require "waf.json"

local M = {}

local byte, sub, find, gsub, lower, format = string.byte, string.sub, string.find,
  string.gsub, string.lower, string.format
local smatch = string.match
local floor, concat = math.floor, table.concat

M.EXCERPT_LEN = 256
M.MAX_INPUT = 8192          -- values are already capped at normalize.MAX_LEN; redaction never sees more
M.MAX_FP_INPUT = 8192
M.MAX_IPS = 10
-- Monero addresses are 95 (standard/subaddress) or 106 (integrated) base58 characters; any alphanumeric
-- run this long is masked as [REDACTED_XMR] (refund addresses are never cached, spec 05 section 2.3).
M.XMR_MIN_RUN = 90
M.MAX_IP_LEN = 64
M.DEFAULT_TTL = 30 * 86400
M.KEY_PREFIX = "p:"
M.EXPORT_FIELDS = { "id", "rule", "category", "target", "app", "stage", "first", "last", "count",
                    "excerpt_b64", "display", "ips" }
M.SENSITIVE_TARGETS = { ["header:authorization"] = true, ["header:cookie"] = true, ["header:set-cookie"] = true,
                        ["header:api-key"] = true, ["header:x-auth-token"] = true,
                        ["header:proxy-authorization"] = true, ["header:x-api-key"] = true }

-- FNV-1a ----------------------------------------------------------------------------------------
-- XOR of two bytes without the bit library: two 4-bit lookups in a 16x16 table built once.
local XOR4 = {}
for a = 0, 15 do
  for b = 0, 15 do
    local r, p, x, y = 0, 1, a, b
    for _ = 1, 4 do
      if x % 2 ~= y % 2 then r = r + p end
      x, y, p = floor(x / 2), floor(y / 2), p * 2
    end
    XOR4[a * 16 + b] = r
  end
end
local function xor8(a, b)
  local ah, al, bh, bl = floor(a / 16), a % 16, floor(b / 16), b % 16
  return XOR4[ah * 16 + bh] * 16 + XOR4[al * 16 + bl]
end

local OFFSET, TWO32 = 2166136261, 4294967296
-- h * 16777619 mod 2^32 with 16777619 = 2^24 + 403; every intermediate stays below 2^53 (exact in doubles).
function M.fnv1a(s)
  if type(s) ~= "string" then return nil end
  local h = OFFSET
  local n = #s
  if n > M.MAX_FP_INPUT then n = M.MAX_FP_INPUT end
  for i = 1, n do
    local low = h % 256
    h = h - low + xor8(low, byte(s, i))
    h = (h * 403 + (h % 256) * 16777216) % TWO32
  end
  return h
end

function M.fingerprint(s)
  local h = M.fnv1a(s)
  if not h then return nil end
  return format("%04x%04x", floor(h / 65536), h % 65536)   -- avoids %x on values >= 2^31
end

-- Second, independent check hash (FNV-1a of the reversed excerpt) stored with each entry so a
-- fingerprint collision between different excerpts is detected instead of merged.
function M.check_hash(s)
  if type(s) ~= "string" then return nil end
  return M.fingerprint(string.reverse(sub(s, 1, M.MAX_FP_INPUT)))
end

-- base64 ----------------------------------------------------------------------------------------
local B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
local B64C = {}
for i = 1, 64 do B64C[i - 1] = sub(B64, i, i) end
function M.base64(s)
  if type(s) ~= "string" then return "" end
  local out, n = {}, #s
  for i = 1, n, 3 do
    local a, b, c = byte(s, i, i + 2)
    local v = a * 65536 + (b or 0) * 256 + (c or 0)
    out[#out + 1] = B64C[floor(v / 262144)] .. B64C[floor(v / 4096) % 64]
      .. (b and B64C[floor(v / 64) % 64] or "=") .. (c and B64C[v % 64] or "=")
  end
  return concat(out)
end

-- UTF-8 -----------------------------------------------------------------------------------------
-- Length of a valid UTF-8 sequence starting at i (strict: no overlongs, surrogates or > U+10FFFF),
-- or nil. Returns the code point as the second value.
local function utf8_seq(s, i, n)
  local c = byte(s, i)
  if c < 0x80 then return 1, c end
  local len, cp, lo, hi
  if c >= 0xC2 and c <= 0xDF then len, cp = 2, c - 0xC0
  elseif c >= 0xE0 and c <= 0xEF then len, cp = 3, c - 0xE0
  elseif c >= 0xF0 and c <= 0xF4 then len, cp = 4, c - 0xF0
  else return nil end
  if i + len - 1 > n then return nil end
  for k = 1, len - 1 do
    local cc = byte(s, i + k)
    lo, hi = 0x80, 0xBF
    if k == 1 then
      if c == 0xE0 then lo = 0xA0 elseif c == 0xED then hi = 0x9F
      elseif c == 0xF0 then lo = 0x90 elseif c == 0xF4 then hi = 0x8F end
    end
    if cc < lo or cc > hi then return nil end
    cp = cp * 64 + (cc - 0x80)
  end
  return len, cp
end

-- Cut s to at most max bytes without splitting a multi-byte sequence: if the first dropped byte is a
-- continuation byte (10xxxxxx), back off to the lead byte of that sequence (at most 3 steps).
local function utf8_truncate(s, max)
  if #s <= max then return s end
  local p = max + 1
  for _ = 1, 3 do
    local c = byte(s, p)
    if c < 0x80 or c >= 0xC0 then break end
    p = p - 1
  end
  local c = byte(s, p)
  if c >= 0x80 and c < 0xC0 then return sub(s, 1, max) end   -- not UTF-8 anyway: plain cut
  return sub(s, 1, p - 1)
end
M.utf8_truncate = utf8_truncate

local function escape_cp(cp)
  return (cp < 0x20) or cp == 0x7F or (cp >= 0x80 and cp <= 0x9F)                 -- C0, DEL, C1
    or (cp >= 0x202A and cp <= 0x202E) or (cp >= 0x2066 and cp <= 0x2069)         -- bidi embeddings/isolates
    or cp == 0x200E or cp == 0x200F or cp == 0x061C                               -- bidi marks
    or (cp >= 0x200B and cp <= 0x200D) or cp == 0xFEFF                            -- zero width
    or cp == 0x2028 or cp == 0x2029                                               -- line/paragraph separators
end

function M.display(s)
  if type(s) ~= "string" then return "" end
  local out, i, n = {}, 1, #s
  if n > M.MAX_INPUT then n = M.MAX_INPUT end
  while i <= n do
    local len, cp = utf8_seq(s, i, n)
    if not len then
      out[#out + 1] = format("\\x{%02X}", byte(s, i)); i = i + 1
    else
      if cp == 0x5C then out[#out + 1] = "\\\\"
      elseif escape_cp(cp) then out[#out + 1] = format("\\u{%04X}", cp)
      else out[#out + 1] = sub(s, i, i + len - 1) end
      i = i + len
    end
  end
  return concat(out)
end

-- Redaction (mirrors ai-engineering/aie/common.py SECRET_PATTERNS) --------------------------------
local function ci(word)           -- "bearer" -> "[Bb][Ee][Aa][Rr][Ee][Rr]"; '-' escaped
  return (gsub(word, "%a", function(c) return "[" .. c:upper() .. c:lower() .. "]" end):gsub("%-", "%%-"))
end
local HEADER_LINES = {}
for _, h in ipairs({ "proxy-authorization", "authorization", "set-cookie", "cookie", "x-api-key", "api-key",
                     "x-auth-token" }) do
  HEADER_LINES[#HEADER_LINES + 1] = "%f[%w%-](" .. ci(h) .. ")%s*:%s*[^\r\n]+"
end
local SECRET_WORDS = { "password", "passwd", "passphrase", "pwd", "secret", "token", "api_key", "apikey",
                       "access_key", "private_key", "session", "credential", "fernet" }
local SECRET_WHOLE = { pass = true }                 -- too short to match as a substring (compass, passport)
local REDACTED = "[REDACTED]"
-- Header names whose values are credentials (target "headers" carries values without their names).
M.SENSITIVE_HEADERS = { authorization = true, cookie = true, ["set-cookie"] = true, ["proxy-authorization"] = true,
                        ["x-api-key"] = true, ["api-key"] = true, ["x-auth-token"] = true }

-- True when a parameter / JSON key / header name looks like it holds a credential. Bracketed keys
-- (user[password], data[user][pass]) are checked as a whole and by their last segment.
local function secret_key(key)
  if type(key) ~= "string" then return false end
  local k = gsub(lower(sub(key, 1, 128)), "%-", "_")
  if k == "server_tokens" then return false end
  for i = 1, #SECRET_WORDS do
    if find(k, SECRET_WORDS[i], 1, true) then return true end
  end
  local last = smatch(k, "%[([^%[%]]*)%]$") or k
  return SECRET_WHOLE[last] == true
end
M.secret_key = secret_key

-- key=value / key: value / "key": "value". A manual scan instead of one gsub: gsub would consume the
-- text of a non-secret match and miss a secret key inside it (q=x:password=abc). Linear: every step
-- advances past a key or a masked value. A value opened by a quote is masked up to the closing quote
-- (so "password":"a b c" is masked whole).
local KEY = "%f[%w_%.%-%[%]]([%w_%.%-%[%]]+)"
local function redact_kv(s)
  local out, pos, last, n = {}, 1, 1, #s
  while pos <= n do
    local _, ke, key = find(s, KEY, pos)
    if not ke then break end
    local _, se, sep = find(s, "^([\"']?%s*[:=]%s*[\"']?)", ke + 1)
    pos = ke + 1
    if se and secret_key(key) then
      local q = sub(sep, -1)
      local ve
      if q == '"' or q == "'" then
        local close = find(s, q, se + 1, true)
        ve = close and close - 1 or n
        if ve < se + 1 then ve = nil end
      else
        local _, e = find(s, "^[^%s&\"',;]+", se + 1)
        ve = e
      end
      if ve then
        out[#out + 1] = sub(s, last, se); out[#out + 1] = REDACTED
        last, pos = ve + 1, ve + 1
      end
    end
  end
  if last == 1 then return s end
  out[#out + 1] = sub(s, last)
  return concat(out)
end

-- Every pattern is case-insensitive: excerpts are usually taken after the rule's lowercase transform.
local BEARER = "(" .. ci("bearer") .. "%s+)[%w%._~%+/=%-]+"
local BASIC = "(" .. ci("basic") .. "%s+)[%w%+/=]+"
local PEM = "%-%-%-%-%-" .. ci("begin") .. " [%a ]*" .. ci("private key") .. ".*"
local BOT = ci("bot") .. "%d%d%d%d%d+:[%w_%-]+"
local JWT = ci("eyj") .. "[%w_%-]+[%w_%-%.]*"

local function long_token(min_digits_tail)
  return function(m)
    local _, e = find(m, ":", 1, true)
    if #m - e >= min_digits_tail then return nil end
    return m
  end
end

-- Bearer-token routes /d/<token> and /o/<token> anywhere in the value, also percent-encoded: '/' as %2F,
-- the letter as %64 %44 %6F %4F, each '%' optionally followed by "25" repeats (multi-encoding). A rule
-- whose transforms do not URL-decode passes the raw form here. Every match becomes "/<d|o>/[REDACTED]";
-- the token run ([^/?#, whitespace, quotes, <>]+) may swallow an encoded suffix (more masking, never less).
-- Linear: candidates are '/' and '%' only, and a "25" run belongs to exactly one '%'.
local ROUTE_LETTER = { d = "d", D = "d", o = "o", O = "o" }
local ENC_LETTER = { ["64"] = "d", ["44"] = "d", ["6f"] = "o", ["4f"] = "o" }
local TOKEN_RUN = "^[^/%?#%s\"'<>]+"

local function pct_at(s, i)          -- s[i] == '%': index after the escape and its lowercased hex, or nil
  local j = i + 1
  while sub(s, j, j + 1) == "25" do j = j + 2 end
  local hex = sub(s, j, j + 1)
  if not smatch(hex, "^%x%x$") then return nil end
  return j + 2, lower(hex)
end

local function sep_at(s, i)
  local c = byte(s, i)
  if c == 47 then return i + 1 end                                   -- '/'
  if c == 37 then
    local e, hex = pct_at(s, i)
    if e and hex == "2f" then return e end
  end
  return nil
end

local function letter_at(s, i)
  local c = sub(s, i, i)
  local l = ROUTE_LETTER[c]
  if l then return i + 1, l end
  if c == "%" then
    local e, hex = pct_at(s, i)
    if e and ENC_LETTER[hex] then return e, ENC_LETTER[hex] end
  end
  return nil
end

local function redact_token_routes(s)
  local out, last, pos, n = nil, 1, 1, #s
  while pos <= n do
    local i = find(s, "[/%%]", pos)
    if not i then break end
    local te, letter
    local a = sep_at(s, i)
    local b
    if a then b, letter = letter_at(s, a) end
    local c = b and sep_at(s, b)
    if c then te = select(2, find(s, TOKEN_RUN, c)) end
    if te then
      out = out or {}
      out[#out + 1] = sub(s, last, i - 1); out[#out + 1] = "/" .. letter .. "/" .. REDACTED
      last, pos = te + 1, te + 1
    else
      pos = i + 1
    end
  end
  if not out then return s end
  out[#out + 1] = sub(s, last)
  return concat(out)
end
M.redact_token_routes = redact_token_routes

-- Frontier + XMR_MIN_RUN classes: a match is tried only at the start of an alphanumeric run (linear).
local XMR_RUN = "%f[%w]" .. string.rep("%w", M.XMR_MIN_RUN) .. "%w*"

local function redact(s)
  for i = 1, #HEADER_LINES do s = gsub(s, HEADER_LINES[i], "%1: " .. REDACTED) end
  s = redact_kv(s)
  s = gsub(s, PEM, "[REDACTED_PRIVATE_KEY]")
  s = gsub(s, BEARER, "Bearer " .. REDACTED)
  s = gsub(s, BASIC, "Basic " .. REDACTED)
  s = gsub(s, BOT, function(m)
    if long_token(20)(m) == nil then return "bot" .. REDACTED end
    return m
  end)
  -- bare Telegram bot token: 6+ digits ':' 30+ token characters
  s = gsub(s, "%f[%d]%d%d%d%d%d%d+:[%w_%-]+", function(m)
    if long_token(30)(m) == nil then return REDACTED end
    return m
  end)
  s = gsub(s, "(://[^:/@%s]+:)[^@%s/]+@", "%1" .. REDACTED .. "@")
  s = redact_token_routes(s)
  s = gsub(s, JWT, "[REDACTED_JWT]")
  s = gsub(s, XMR_RUN, "[REDACTED_XMR]")
  return s
end

function M.excerpt(s)
  if type(s) == "number" then s = tostring(s) end
  if type(s) ~= "string" then return "" end
  if #s > M.MAX_INPUT then s = sub(s, 1, M.MAX_INPUT) end
  return utf8_truncate(redact(s), M.EXCERPT_LEN)
end

-- record ----------------------------------------------------------------------------------------
local function call(store, method, ...)
  local fn = store[method]
  if type(fn) ~= "function" then return nil, "payload_cache: store has no " .. method end
  local ok, v, err = pcall(fn, store, ...)
  if not ok then return nil, "payload_cache: store " .. method .. " failed (" .. sub(tostring(v), 1, 120) .. ")" end
  return v, err
end

local function valid_entry(e)
  return type(e) == "table" and type(e.count) == "number" and type(e.first) == "number"
    and (e.ips == nil or type(e.ips) == "table")
end

local function push_ip(ips, ip)
  local out = setmetatable({}, json.array_mt)
  for i = 1, #ips do
    if ips[i] ~= ip and type(ips[i]) == "string" then out[#out + 1] = ips[i] end
  end
  if ip then out[#out + 1] = ip end
  while #out > M.MAX_IPS do table.remove(out, 1) end
  return out
end

function M.record(store, match, value, ctx, now)
  if type(store) ~= "table" then error("payload_cache: store must be a table") end
  if type(now) ~= "number" then error("payload_cache: now must be a number") end
  if type(match) ~= "table" or type(match.id) ~= "string" or #match.id > 64
      or type(match.target) ~= "string" or #match.target > 128 then
    return nil, "payload_cache: match needs string id and target"
  end
  ctx = type(ctx) == "table" and ctx or {}
  if ctx.sensitive_header or ctx.allowlisted then return nil, nil end
  local target = lower(match.target)
  if M.SENSITIVE_TARGETS[target] then return nil, nil end
  -- args/headers values arrive without their key: the name decides (review M1)
  local name = ctx.name
  if name ~= nil and (type(name) ~= "string" or secret_key(name)) then return nil, nil end
  -- fail safe: an args/headers value without its name could be a credential
  if (target == "args" or target == "headers") and type(name) ~= "string" then return nil, nil end
  if target == "headers" and M.SENSITIVE_HEADERS[lower(name)] then return nil, nil end

  local ex = M.excerpt(value)
  if ex == "" then return nil, nil end
  local id = M.fingerprint(ex)
  local key = M.KEY_PREFIX .. id
  local validated = match.stage == "validated"

  local raw, err = call(store, "get", key)
  if raw == nil and err then return nil, err end
  local h2 = M.check_hash(ex)
  local e = type(raw) == "string" and json.decode(raw) or nil
  if valid_entry(e) and type(e.h2) == "string" and e.h2 ~= h2 then
    return nil, "payload_cache: fingerprint collision for " .. id .. " (not merged)"
  end
  if not valid_entry(e) then
    e = { id = id, rule = match.id, category = tostring(match.category or ""), target = target,
          app = type(ctx.app) == "string" and sub(ctx.app, 1, 64) or "default",
          stage = "experimental", first = now, count = 0 }
  end
  e.id, e.h2, e.last, e.count = id, h2, now, e.count + 1
  if validated then
    e.stage = "validated"
    e.excerpt_b64 = M.base64(ex)
    e.display = M.display(ex)
    local ip = ctx.client_ip
    if type(ip) ~= "string" or ip == "" or #ip > M.MAX_IP_LEN then ip = nil end
    e.ips = push_ip(e.ips or {}, ip)
  end

  local ok_enc, encoded = pcall(json.encode, e)
  if not ok_enc then return nil, "payload_cache: encode failed" end
  local ttl = (type(ctx.ttl) == "number" and ctx.ttl > 0) and ctx.ttl or M.DEFAULT_TTL
  local ok, serr = call(store, "set", key, encoded, ttl)
  if not ok then return nil, serr or "payload_cache: store set failed" end
  return id
end

-- export ----------------------------------------------------------------------------------------
function M.export(e)
  if type(e) ~= "table" or type(e.id) ~= "string" or type(e.count) ~= "number" or type(e.first) ~= "number" then
    return nil
  end
  local out = {}
  for i = 1, #M.EXPORT_FIELDS do
    local k = M.EXPORT_FIELDS[i]
    local v = e[k]
    if k == "ips" then
      if type(v) == "table" then
        local ips = setmetatable({}, json.array_mt)
        for j = 1, math.min(#v, M.MAX_IPS) do
          if type(v[j]) == "string" then ips[#ips + 1] = v[j] end
        end
        out.ips = ips
      end
    elseif type(v) == "string" or type(v) == "number" then
      out[k] = v
    end
  end
  return out
end

return M
