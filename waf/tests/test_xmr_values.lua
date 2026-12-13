-- Legitimate XMR checkout values against the shipped ruleset (waf/rules/core.json): a deterministic
-- generator (Park-Miller LCG, fixed seed, no math.random, no clock) builds >= 10 000 Monero-like values
-- - standard/subaddresses (95 chars, mainnet 4/8, stagenet 5/7), integrated addresses (106 chars),
-- 64-hex tx hashes, 12-decimal amounts, pasted `monero:` URIs, order tokens (token_urlsafe(32) shape),
-- Flask-WTF shaped CSRF tokens and pasted addresses with CRLF / spaces - and puts each one in the query
-- (`args` + `uri`) and in a form body (`body`) shaped like waf.ngx_adapter builds them. Expected: zero
-- rule matches (spec 06 F-3, section 6.2; spec 05 R-2). Rules 2601-2610 must keep this green.
-- Regex rules are skipped outside OpenResty (waf.detectors); the OpenResty fixture runner covers them.
local core = require "waf.core"
local json = require "waf.json"
local T = {}

local SEED = 20261213
local floor, format, sub, concat = math.floor, string.format, string.sub, table.concat

-- Generator ------------------------------------------------------------------------------------------
-- Park-Miller minimal standard LCG: s * 48271 < 2^47, exact in doubles under LuaJIT and Lua 5.1.
local function lcg(seed)
  local s = seed % 2147483647
  if s <= 0 then s = s + 2147483646 end
  return function()
    s = (s * 48271) % 2147483647
    return s
  end
end

local function new_gen(seed)
  local nxt = lcg(seed)
  local g = {}
  function g.byte() return floor(nxt() / 8388608) % 256 end      -- top 8 of 31 bits
  function g.int(n) return nxt() % n end
  function g.bytes(n) local b = {} for i = 1, n do b[i] = g.byte() end return b end
  return g
end

-- Monero base58: 8-byte blocks -> 11 chars, last partial block per ENC_SIZE, big-endian, '1'-padded.
local B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
local ENC_SIZE = { 2, 3, 5, 6, 7, 9, 10, 11 }
local function b58_block(bytes, first, n, out)
  local num = {}
  for k = 1, n do num[k] = bytes[first + k - 1] end
  local digits = {}
  for d = ENC_SIZE[n], 1, -1 do                 -- long division of the block by 58
    local rem = 0
    for k = 1, n do
      local cur = rem * 256 + num[k]
      num[k] = floor(cur / 58)
      rem = cur % 58
    end
    digits[d] = sub(B58, rem + 1, rem + 1)
  end
  out[#out + 1] = concat(digits)
end
local function b58(bytes)
  local out, full = {}, floor(#bytes / 8)
  for b = 0, full - 1 do b58_block(bytes, b * 8 + 1, 8, out) end
  if #bytes % 8 > 0 then b58_block(bytes, full * 8 + 1, #bytes % 8, out) end
  return concat(out)
end

local B64U = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
local function b64url(bytes)                    -- no padding, like secrets.token_urlsafe / itsdangerous
  local out, i = {}, 1
  while i <= #bytes do
    local a, b, c = bytes[i], bytes[i + 1], bytes[i + 2]
    local n = a * 65536 + (b or 0) * 256 + (c or 0)
    local chars = 2 + (b and 1 or 0) + (c and 1 or 0)
    for k = 1, chars do
      local v = floor(n / 2 ^ (18 - 6 * (k - 1))) % 64
      out[#out + 1] = sub(B64U, v + 1, v + 1)
    end
    i = i + 3
  end
  return concat(out)
end
local function str_bytes(s) local b = {} for i = 1, #s do b[i] = s:byte(i) end return b end
local function hex(bytes) local o = {} for i = 1, #bytes do o[i] = format("%02x", bytes[i]) end return concat(o) end

-- net byte, extra payment-id bytes, expected length and first char (spec 06 section 8).
local ADDRESS_TYPES = {
  { kind = "addr-main-std", net = 18, extra = 0, len = 95, first = "4" },
  { kind = "addr-main-int", net = 19, extra = 8, len = 106, first = "4" },
  { kind = "addr-main-sub", net = 42, extra = 0, len = 95, first = "8" },
  { kind = "addr-stage-std", net = 24, extra = 0, len = 95, first = "5" },
  { kind = "addr-stage-int", net = 25, extra = 8, len = 106, first = "5" },
  { kind = "addr-stage-sub", net = 36, extra = 0, len = 95, first = "7" },
}

local function address(g, ty)
  local bytes = { ty.net }
  for _, v in ipairs(g.bytes(64 + ty.extra + 4)) do bytes[#bytes + 1] = v end  -- keys (+ id) + checksum
  return b58(bytes)
end
local function amount(g)
  return format("%d.%06d%06d", g.int(3), g.int(1000000), g.int(1000000))
end
local function token(g) return b64url(g.bytes(32)) end           -- 43 chars
local function csrf(g)                                            -- Flask-WTF / itsdangerous shape
  return b64url(str_bytes('"' .. hex(g.bytes(20)) .. '"')) .. "." .. b64url(g.bytes(4)) .. "." .. b64url(g.bytes(20))
end
local ORDER_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
local function order_ref(g)
  local o = {}
  for i = 1, 6 do local v = g.int(#ORDER_ALPHABET) o[i] = sub(ORDER_ALPHABET, v + 1, v + 1) end
  return "HB-" .. concat(o)
end

-- corpus(seed) -> array of { kind, field, value }, deterministic for a seed.
local PER_ADDRESS_TYPE = 1000
local function corpus(seed)
  local g, out = new_gen(seed), {}
  local function add(kind, field, value) out[#out + 1] = { kind = kind, field = field, value = value } end
  for _, ty in ipairs(ADDRESS_TYPES) do
    for _ = 1, PER_ADDRESS_TYPE do add(ty.kind, "address", address(g, ty)) end
  end
  for _ = 1, 1000 do add("tx-hash", "tx_hash", hex(g.bytes(32))) end
  for _ = 1, 1000 do add("amount", "amount", amount(g)) end
  for _ = 1, 1000 do add("order-token", "t", token(g)) end
  for _ = 1, 500 do add("csrf-token", "csrf_token", csrf(g)) end
  for _ = 1, 1000 do
    local ty = ADDRESS_TYPES[g.int(#ADDRESS_TYPES) + 1]
    add("monero-uri", "address", "monero:" .. address(g, ty) .. "?tx_amount=" .. amount(g)
      .. "&tx_description=Order " .. order_ref(g))
  end
  for _ = 1, 250 do add("addr-pasted-crlf", "address", address(g, ADDRESS_TYPES[1]) .. "\r\n") end
  for _ = 1, 250 do add("addr-pasted-spaces", "address", "  " .. address(g, ADDRESS_TYPES[3]) .. " ") end
  return out
end

-- Request shapes (waf.ngx_adapter: query decoded into args, raw form body, lowercase headers) --------
local function form_encode(s)                   -- application/x-www-form-urlencoded (quote_plus)
  return (s:gsub("[^%w%-%._~ ]", function(c) return format("%%%02X", c:byte()) end):gsub(" ", "+"))
end
local HOST = "shop.example.com"
local UA = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
-- Field names in one request are unique: the second "address" becomes "address_2" and so on.
local function fields(items)
  local out, used = {}, {}
  for slot, item in ipairs(items) do
    local name = used[item.field] and (item.field .. "_" .. slot) or item.field
    used[name] = true
    out[slot] = { name = name, value = item.value }
  end
  return out
end
-- GET /o/<t>?f1=v1&f2=v2...: query decoded into args, raw query kept in uri.
local function args_request(items, tok)
  local args, query = {}, {}
  for i, f in ipairs(fields(items)) do
    args[f.name] = f.value
    query[i] = f.name .. "=" .. form_encode(f.value)
  end
  return { method = "GET", host = HOST, client_ip = "203.0.113.7", uri = "/o/" .. tok .. "?" .. concat(query, "&"),
           args = args,
           headers = { ["user-agent"] = UA, ["accept"] = "text/html,application/xhtml+xml",
                       ["referer"] = "https://" .. HOST .. "/o/" .. tok } }
end
-- POST /o/<t>/refund-address with a raw application/x-www-form-urlencoded body (not in args).
local function body_request(items, tok, csrf_value)
  local body = { "csrf_token=" .. form_encode(csrf_value) }
  for _, f in ipairs(fields(items)) do body[#body + 1] = f.name .. "=" .. form_encode(f.value) end
  return { method = "POST", host = HOST, client_ip = "203.0.113.7", uri = "/o/" .. tok .. "/refund-address",
           args = {}, body = concat(body, "&"),
           headers = { ["user-agent"] = UA, ["content-type"] = "application/x-www-form-urlencoded",
                       ["origin"] = "https://" .. HOST, ["sec-fetch-site"] = "same-origin",
                       ["referer"] = "https://" .. HOST .. "/o/" .. tok } }
end

local CORPUS
local function shared_corpus()
  if not CORPUS then CORPUS = corpus(SEED) end
  return CORPUS
end

-- Requests: PER_REQUEST corpus values each, every value once in a GET query and once in a POST form
-- body. Tokens and CSRF values come from their own LCG stream, so every run builds the same requests.
local PER_REQUEST = 4
local REQUESTS
local function shared_requests()
  if REQUESTS then return REQUESTS end
  local items, g = shared_corpus(), new_gen(SEED + 1)
  REQUESTS = {}
  for first = 1, #items, PER_REQUEST do
    local chunk = {}
    for i = first, math.min(first + PER_REQUEST - 1, #items) do chunk[#chunk + 1] = items[i] end
    local tok, cs = token(g), csrf(g)
    REQUESTS[#REQUESTS + 1] = { first = first, items = chunk, tok = tok, csrf = cs, place = "args",
                                req = args_request(chunk, tok) }
    REQUESTS[#REQUESTS + 1] = { first = first, items = chunk, tok = tok, csrf = cs, place = "body",
                                req = body_request(chunk, tok, cs) }
  end
  return REQUESTS
end

-- run(rs) -> hits (array of "<kind>#<index> <place> <target>(<name>) -> <rule id>"), request count,
-- skipped rule ids (set). A request with a match is re-checked value by value, so a hit names the value
-- (kind and corpus index) that caused it; a hit that only the shared parts cause (token, CSRF) is
-- reported as "shared#<index>".
local function run(rs)
  local hits, skipped, reqs = {}, {}, shared_requests()
  local function note(label, place, matches)
    for _, m in ipairs(matches) do
      hits[#hits + 1] = format("%s %s %s(%s) -> %s", label, place, m.target, tostring(m.name), m.id)
    end
  end
  for _, r in ipairs(reqs) do
    local matches, sk = core.inspect(r.req, rs)
    for _, id in ipairs(sk) do skipped[id] = true end
    if #matches > 0 then
      local attributed = false
      for k, item in ipairs(r.items) do
        local one = r.place == "args" and args_request({ item }, r.tok) or body_request({ item }, r.tok, r.csrf)
        local m1 = core.inspect(one, rs)
        if #m1 > 0 then attributed = true; note(item.kind .. "#" .. (r.first + k - 1), r.place, m1) end
      end
      if not attributed then note("shared#" .. r.first, r.place, matches) end
    end
  end
  return hits, #reqs, skipped
end

local function load_rules(t)
  local f = assert(io.open(t.root .. "/rules/core.json", "rb"))
  local s = f:read("*a"); f:close()
  return assert(core.load(assert(json.decode(s))))
end

-- Tests ----------------------------------------------------------------------------------------------
function T.generator_is_deterministic_for_a_seed(t)
  local a, b = shared_corpus(), corpus(SEED)
  t.eq(#a, #b, "same corpus size")
  for i = 1, #a do
    if a[i].value ~= b[i].value then error("value " .. i .. " (" .. a[i].kind .. ") differs between runs", 0) end
  end
  -- corpus() starts with an address of ADDRESS_TYPES[1] from a fresh generator
  t.eq(address(new_gen(SEED), ADDRESS_TYPES[1]), a[1].value, "first value comes from the seed")
  t.ok(address(new_gen(SEED + 1), ADDRESS_TYPES[1]) ~= a[1].value, "another seed gives other values")
end

function T.generator_values_have_monero_shapes(t)
  local items = shared_corpus()
  t.ok(#items >= 10000, "at least 10 000 values, got " .. #items)
  local shape = {}
  for _, ty in ipairs(ADDRESS_TYPES) do shape[ty.kind] = ty end
  local seen = {}
  for i, it in ipairs(items) do
    seen[it.kind] = (seen[it.kind] or 0) + 1
    local ty, v = shape[it.kind], it.value
    local where = it.kind .. "#" .. i
    if ty then
      t.eq(#v, ty.len, where .. " length")
      t.eq(sub(v, 1, 1), ty.first, where .. " prefix")
      t.ok(v:find("^[1-9A-HJ-NP-Za-km-z]+$") ~= nil, where .. " base58 alphabet")
    elseif it.kind == "tx-hash" then t.ok(v:find("^%x+$") and #v == 64, where .. " 64 hex")
    elseif it.kind == "amount" then t.ok(v:find("^%d%.%d%d%d%d%d%d%d%d%d%d%d%d$") ~= nil, where .. " 12 decimals")
    elseif it.kind == "order-token" then t.ok(#v == 43 and v:find("^[%w_%-]+$") ~= nil, where .. " token_urlsafe(32)")
    elseif it.kind == "csrf-token" then t.ok(v:find("^[%w_%-]+%.[%w_%-]+%.[%w_%-]+$") ~= nil, where .. " a.b.c")
    elseif it.kind == "monero-uri" then t.ok(v:find("^monero:[4578]%w+%?tx_amount=%d%.%d+&tx_description=Order HB%-%w+$") ~= nil, where)
    end
  end
  for _, kind in ipairs({ "addr-main-std", "addr-main-int", "addr-main-sub", "addr-stage-std", "addr-stage-int",
                          "addr-stage-sub", "tx-hash", "amount", "order-token", "csrf-token", "monero-uri",
                          "addr-pasted-crlf", "addr-pasted-spaces" }) do
    t.ok((seen[kind] or 0) > 0, "kind " .. kind .. " generated")
  end
end

-- Without this the zero-hit test below could pass because the values never reach a rule.
function T.harness_places_values_where_args_and_body_rules_see_them(t)
  local rs = assert(core.load({ schema = 1, version = "xmr-harness-1", thresholds = { challenge = 10, block = 20 },
    category_caps = {},
    rules = {
      { id = "WAF-0991", version = 1, stage = "experimental", category = "policy", description = "harness args probe",
        targets = { "args" }, operator = "contains", value = "monero:", score = 1 },
      { id = "WAF-0992", version = 1, stage = "experimental", category = "policy", description = "harness body probe",
        targets = { "body" }, operator = "contains", value = "monero:", score = 1 },
    } }))
  local hits = run(rs)
  local by_rule = {}
  for _, h in ipairs(hits) do
    t.ok(h:find("^monero%-uri#") ~= nil, "only monero-uri values contain the probe: " .. h)
    local id = h:match("(WAF%-%d+)$")
    by_rule[id] = (by_rule[id] or 0) + 1
  end
  t.eq(by_rule["WAF-0991"], 1000, "every monero-uri value reached the args target")
  t.eq(by_rule["WAF-0992"], 1000, "every monero-uri value reached the body target")
end

function T.xmr_values_never_match_shipped_rules(t)
  local rs = load_rules(t)
  local hits, n, skipped = run(rs)
  t.eq(n, 2 * math.ceil(#shared_corpus() / PER_REQUEST), "every value in one args and one body request")
  local evaluated = 0
  for _, r in ipairs(rs.rules) do if not skipped[r.id] then evaluated = evaluated + 1 end end
  t.ok(evaluated > 0, "no rule evaluated offline")
  if #hits > 0 then
    local show = {}
    for i = 1, math.min(#hits, 10) do show[i] = hits[i] end
    error(format("%d rule hits in %d requests (first %d): %s", #hits, n, #show, concat(show, "; ")), 0)
  end
end

return T
