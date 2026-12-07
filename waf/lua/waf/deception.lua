-- Deception responses (INFRA_V2 section 6.4, ADR-015). Pure Lua 5.1 / LuaJIT: builds a decoy response
-- table; the adapter writes it and sleeps delay_ms with ngx.sleep. Nothing here talks to the network.
--
--   PROFILES                         name -> { status, content_type, body (template), headers?, tarpit? }
--   validate_profile(p)              -> ok, errs
--   choose(category, signals, app, path) -> profile name (table in section 6.4, precedence below)
--   respond(ctx)                     -> { status, headers, body, delay_ms, canaries, canary_hashes,
--                                         profile, err }
--       ctx = { profile?, category?, signals?, app?, path?, seed (number), input?, never_deceive?,
--               tarpit_active (global count), tarpit_cap (default 50), tarpit_ip_active (this IP),
--               profiles? (validated custom profiles, looked up before PROFILES) }
--   seed(app_id, path, client_ip, day) -> number      FNV-1a over the parts (section 6.4 principle 2)
--   canary_candidates(s)             -> { fingerprint, ... }  hashes of FAKE-... tokens in s (bounded),
--                                       to compare with recorded canary_hashes
--
-- Guarantees: templates are static with placeholders filled from a Park-Miller PRNG seeded by
-- ctx.seed (same seed -> identical response); echoed input/path is truncated to MAX_ECHO bytes on a
-- UTF-8 boundary and HTML-escaped (& < > " ' / \ and control characters); content types only
-- text/html, text/plain, application/json; headers only from ALLOWED_HEADERS (never Location, Refresh,
-- Server, Set-Cookie); body <= MAX_BODY; delay_ms in [0, MAX_DELAY], 0 when a tarpit counter is
-- missing or at its cap (global tarpit_cap, PER_IP_TARPITS per IP). Canaries start with "FAKE-" (never
-- a real provider token format); decoys name only .invalid hosts and 192.0.2.0/24 addresses.
-- ctx.never_deceive = true -> an honest 429 with Retry-After, no decoy, no tarpit (section 3, H4).
-- Custom profiles from ctx.profiles are re-validated with validate_profile on every respond.
-- Status codes are limited to ALLOWED_STATUS (200, 403, 404, 410, 429, 503).
-- Failure policy: unknown profile or a template error -> generic-200 with `err` set (section 6.11).
local payload_cache = require "waf.payload_cache"

local M = {}

local floor, find, gsub, lower, sub, match, concat = math.floor, string.find, string.gsub, string.lower,
  string.sub, string.match, table.concat

M.MAX_BODY = 16384
M.MAX_TEMPLATE = 8192
M.MAX_ECHO = 200
M.MAX_DELAY = 3000
M.DEFAULT_TARPIT_CAP = 50
M.PER_IP_TARPITS = 2
M.MAX_SIGNALS = 32
M.MAX_CANARY_CANDIDATES = 16
M.CANARY_PREFIX = "FAKE-"

M.ALLOWED_STATUS = { [200] = true, [403] = true, [404] = true, [410] = true, [429] = true, [503] = true }
M.CONTENT_TYPES = { ["text/html"] = "text/html; charset=utf-8", ["text/plain"] = "text/plain; charset=utf-8",
                    ["application/json"] = "application/json" }
-- lowercase name -> canonical name
M.ALLOWED_HEADERS = { ["cache-control"] = "Cache-Control", ["retry-after"] = "Retry-After",
                      ["x-content-type-options"] = "X-Content-Type-Options",
                      ["x-frame-options"] = "X-Frame-Options", ["content-language"] = "Content-Language" }

local HTML_HEAD = '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>'

M.PROFILES = {
  ["sql-stable"] = { status = 200, content_type = "text/html", tarpit = { 0, 300 },
    body = HTML_HEAD .. 'Search</title></head><body><main><h1>Search</h1><p>No results found.</p>'
      .. '<p class="meta">Request {{hex8}}</p></main></body></html>' },
  ["echo-escaped"] = { status = 200, content_type = "text/html", tarpit = { 0, 300 },
    body = HTML_HEAD .. 'Search</title></head><body><main><h1>Search</h1><p>Results for &quot;{{input}}&quot;</p>'
      .. '<p>No results found.</p><p class="meta">Request {{hex8}}</p></main></body></html>' },
  ["file-not-found"] = { status = 404, content_type = "text/html", tarpit = { 0, 300 },
    body = HTML_HEAD .. '404 Not Found</title></head><body><h1>Not Found</h1>'
      .. '<p>The requested URL {{path}} was not found on this server.</p></body></html>' },
  ["fake-passwd"] = { status = 200, content_type = "text/plain", tarpit = { 200, 1500 },
    body = "root:x:0:0:root:/root:/bin/bash\ndaemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin\n"
      .. "bin:x:2:2:bin:/bin:/usr/sbin/nologin\nsys:x:3:3:sys:/dev:/usr/sbin/nologin\n"
      .. "www-data:x:33:33:www-data:/var/www:/usr/sbin/nologin\n"
      .. "nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n"
      .. "{{canary_user}}:x:1000:1000::/home/{{canary_user}}:/bin/bash\n" },
  ["generic-200"] = { status = 200, content_type = "text/html", tarpit = { 0, 800 },
    body = HTML_HEAD .. 'OK</title></head><body><p>OK</p><!-- {{hex8}} --></body></html>' },
  ["honeypot-env"] = { status = 200, content_type = "text/plain", tarpit = { 500, 3000 },
    body = "APP_ENV=production\nAPP_DEBUG=false\nAPP_KEY=base64:{{canary_secret}}\n"
      .. "DB_CONNECTION=pgsql\nDB_HOST=192.0.2.10\nDB_PORT=5432\nDB_DATABASE=app\nDB_USERNAME=app\n"
      .. "DB_PASSWORD={{canary_pw}}\nREDIS_HOST=192.0.2.11\nMAIL_HOST=smtp.mail.invalid\n"
      .. "AWS_ACCESS_KEY_ID={{canary_key}}\nAWS_SECRET_ACCESS_KEY={{canary_secret_2}}\n"
      .. "AWS_DEFAULT_REGION=eu-central-1\n" },
  ["honeypot-git"] = { status = 200, content_type = "text/plain", tarpit = { 500, 3000 },
    body = "[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n\tlogallrefupdates = true\n"
      .. '[remote "origin"]\n\turl = git@git.app.invalid:{{canary_user}}/site.git\n'
      .. "\tfetch = +refs/heads/*:refs/remotes/origin/*\n"
      .. '[branch "main"]\n\tremote = origin\n\tmerge = refs/heads/main\n' },
  -- Generic login page (also used for phpMyAdmin probes). The adapter must never store submitted
  -- bodies: they may hold a third party's real credentials (threat model M5).
  ["honeypot-wp-login"] = { status = 200, content_type = "text/html", tarpit = { 500, 3000 },
    body = HTML_HEAD .. 'Log In</title></head><body class="login"><div id="login"><h1>Log In</h1>'
      .. '<form name="loginform" id="loginform" method="post">'
      .. '<p><label for="user_login">Username or Email Address</label>'
      .. '<input type="text" name="log" id="user_login" size="20"></p>'
      .. '<p><label for="user_pass">Password</label><input type="password" name="pwd" id="user_pass" size="20"></p>'
      .. '<input type="hidden" name="_wpnonce" value="{{canary_secret}}">'
      .. '<p><input type="submit" name="wp-submit" value="Log In"></p></form></div></body></html>' },
  ["soft-200"] = { status = 200, content_type = "text/html", tarpit = { 0, 600 },
    body = HTML_HEAD .. '{{word}} {{word_2}}</title></head><body><main><h1>{{word}} {{word_2}}</h1>'
      .. '<p>{{word_3}} {{word_4}} {{word_5}}, page {{num}}.</p><p>Updated {{num_2}} days ago.</p>'
      .. '<p class="meta">{{hex8}}</p></main></body></html>' },
  ["no-redirect"] = { status = 200, content_type = "text/html", tarpit = { 0, 300 },
    body = HTML_HEAD .. 'Page not available</title></head><body><h1>Page not available</h1>'
      .. '<p>The page you requested is not available.</p></body></html>' },
  ["llm-canned"] = { status = 200, content_type = "application/json", tarpit = { 200, 1200 },
    body = '{"id":"msg_{{hex8}}","object":"chat.completion","role":"assistant",'
      .. '"content":"I\'m sorry, but I can\'t help with that request."}' },
  ["cheap-429"] = { status = 429, content_type = "text/plain", tarpit = { 0, 0 },
    headers = { ["Retry-After"] = "60" }, body = "Too Many Requests\n" },
  ["default"] = { status = 404, content_type = "text/html", tarpit = { 0, 0 },
    body = "<html><head><title>404 Not Found</title></head><body><center><h1>404 Not Found</h1></center>"
      .. "</body></html>" },
}

local WORDS = { "Products", "Overview", "Archive", "Support", "Resources", "Updates", "Account", "Services",
                "Catalog", "Notes", "Reports", "Library", "Settings", "Gallery", "Documents", "Events" }
local ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
local UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
local LOWER = "abcdefghijklmnopqrstuvwxyz0123456789"
local HEX = "0123456789abcdef"

-- PRNG: Park-Miller minimal standard. s < 2^31 and 48271 < 2^16, so s * 48271 < 2^47 stays exact in
-- doubles under Lua 5.1 and LuaJIT; no bit library needed.
local MOD = 2147483647
local function new_rng(seed)
  local s = 1
  if type(seed) == "number" and seed == seed and seed ~= math.huge and seed ~= -math.huge then
    s = floor(math.abs(seed)) % (MOD - 1) + 1
  end
  for _ = 1, 3 do s = (s * 48271) % MOD end
  return function(n)
    s = (s * 48271) % MOD
    return s % n
  end
end

local function rand_string(rng, alphabet, len)
  local out, n = {}, #alphabet
  for i = 1, len do
    local k = rng(n) + 1
    out[i] = sub(alphabet, k, k)
  end
  return concat(out)
end

-- { and } are escaped too, so echoed "{{" can never look like a placeholder (review: forced fallback).
local ESC = { ["&"] = "&amp;", ["<"] = "&lt;", [">"] = "&gt;", ['"'] = "&quot;", ["'"] = "&#x27;",
              ["/"] = "&#x2F;", ["\\"] = "&#x5C;", ["{"] = "&#x7B;", ["}"] = "&#x7D;" }
local function escape(s)
  return (gsub(s, "[%c&<>\"'/\\{}]", function(c) return ESC[c] or "?" end))
end
local function echo(v)
  if type(v) == "number" then v = tostring(v) end
  if type(v) ~= "string" then return "" end
  if #v > M.MAX_ECHO then v = payload_cache.utf8_truncate(v, M.MAX_ECHO) end
  return escape(v)
end

-- Placeholder kinds; canary kinds produce values recorded in `canaries`.
local CANARY = { canary_secret = true, canary_pw = true, canary_user = true, canary_key = true }
local GEN = {
  hex8 = function(rng) return rand_string(rng, HEX, 8) end,
  num = function(rng) return tostring(1000 + rng(9000)) end,
  word = function(rng) return WORDS[rng(#WORDS) + 1] end,
  canary_secret = function(rng) return M.CANARY_PREFIX .. rand_string(rng, ALNUM, 24) end,
  canary_pw = function(rng) return M.CANARY_PREFIX .. rand_string(rng, ALNUM, 16) end,
  canary_user = function(rng) return M.CANARY_PREFIX .. rand_string(rng, LOWER, 8) end,
  canary_key = function(rng) return M.CANARY_PREFIX .. "KEY-" .. rand_string(rng, UPPER, 16) end,
}
local ECHO_KINDS = { input = true, path = true }
local function kind_of(name) return (gsub(name, "_%d+$", "")) end
local function known_kind(name)
  local k = kind_of(name)
  return GEN[k] ~= nil or ECHO_KINDS[k] ~= nil
end

-- Validation ------------------------------------------------------------------------------------
local FORBIDDEN = {
  { "<script", "script tags are not allowed" }, { "javascript:", "javascript: URLs are not allowed" },
  { "vbscript:", "vbscript: URLs are not allowed" }, { "://", "absolute URLs are not allowed" },
  { "http-equiv", "meta http-equiv (refresh) is not allowed" }, { "<iframe", "iframe is not allowed" },
  { "<object", "object is not allowed" }, { "<embed", "embed is not allowed" }, { "<link", "link is not allowed" },
  { "<base", "base is not allowed" }, { "srcdoc", "srcdoc is not allowed" }, { "@import", "@import is not allowed" },
}

-- Decode HTML character references before the checks, so &#x6A;avascript:, java&#115;cript:,
-- javascript&colon; and java&Tab;script: are seen as javascript:. Numeric references outside ASCII are
-- dropped (they cannot spell an ASCII keyword).
local NAMED = { colon = ":", sol = "/", bsol = "\\", tab = "\t", newline = "\n", lpar = "(", rpar = ")",
                period = ".", quot = '"', apos = "'", lt = "<", gt = ">", amp = "&", equals = "=" }
local function decode_entities(s)
  s = gsub(s, "&#[xX](%x+);?", function(h)
    local n = tonumber(sub(h, 1, 8), 16)
    return (n and n < 128) and string.char(n) or ""
  end)
  s = gsub(s, "&#(%d+);?", function(d)
    local n = tonumber(sub(d, 1, 8))
    return (n and n < 128) and string.char(n) or ""
  end)
  s = gsub(s, "&(%a+);", function(name) return NAMED[lower(name)] end)
  return s
end

local function body_problems(body, errs)
  local low = lower(decode_entities(body))
  local squashed = gsub(low, "[%s%c]", "")           -- browsers ignore tabs/newlines inside URL schemes
  for _, f in ipairs(FORBIDDEN) do
    if find(low, f[1], 1, true) or find(squashed, f[1], 1, true) then errs[#errs + 1] = "body: " .. f[2] end
  end
  if find(low, "[%s\"'/]on%a+%s*=") then errs[#errs + 1] = "body: event handler attributes are not allowed" end
  if find(low, "=%s*[\"']?[/\\][/\\]") then
    errs[#errs + 1] = "body: protocol-relative URLs (// or \\\\) are not allowed"
  end
  for a, b, c in low:gmatch("(%d+)%.(%d+)%.(%d+)%.%d+") do
    if not (a == "192" and b == "0" and c == "2") then
      errs[#errs + 1] = "body: addresses must be in 192.0.2.0/24"; break
    end
  end
  for host in low:gmatch("@([%w%.%-]+)") do
    if sub(host, -8) ~= ".invalid" then errs[#errs + 1] = "body: host after @ must end in .invalid"; break end
  end
  for host in low:gmatch("host%s*=%s*([%w%.%-]+)") do
    if sub(host, -8) ~= ".invalid" and not match(host, "^192%.0%.2%.%d+$") then
      errs[#errs + 1] = "body: host values must end in .invalid or be in 192.0.2.0/24"; break
    end
  end
  for name in body:gmatch("{{([^{}]*)}}") do
    if not match(name, "^[%w_]+$") or not known_kind(name) then
      errs[#errs + 1] = "body: unknown placeholder {{" .. sub(name, 1, 32) .. "}}"
    end
  end
end

function M.validate_profile(p)
  local errs = {}
  if type(p) ~= "table" then return false, { "profile must be an object" } end
  if not M.ALLOWED_STATUS[p.status] then
    errs[#errs + 1] = "status must be one of 200, 403, 404, 410, 429, 503 (no redirects)"
  end
  if not M.CONTENT_TYPES[p.content_type] then
    errs[#errs + 1] = "content_type must be text/html, text/plain or application/json"
  end
  if type(p.body) ~= "string" then errs[#errs + 1] = "body must be a string"
  elseif #p.body > M.MAX_TEMPLATE then errs[#errs + 1] = "body template larger than " .. M.MAX_TEMPLATE .. " bytes"
  else body_problems(p.body, errs) end
  if p.headers ~= nil then
    if type(p.headers) ~= "table" then errs[#errs + 1] = "headers must be an object"
    else
      for k, v in pairs(p.headers) do
        local name = type(k) == "string" and sub(k, 1, 64) or "?"
        if not M.ALLOWED_HEADERS[lower(name)] then errs[#errs + 1] = "header " .. name .. " is not allowed"
        elseif type(v) ~= "string" or #v > 128 or find(v, "[%c]") then
          errs[#errs + 1] = "header " .. name .. " has an invalid value"
        end
      end
    end
  end
  if p.tarpit ~= nil then
    local tp = p.tarpit
    if type(tp) ~= "table" or type(tp[1]) ~= "number" or type(tp[2]) ~= "number" or tp[1] % 1 ~= 0
        or tp[2] % 1 ~= 0 or tp[1] < 0 or tp[1] > tp[2] or tp[2] > M.MAX_DELAY then
      errs[#errs + 1] = "tarpit must be {min, max} integers with 0 <= min <= max <= " .. M.MAX_DELAY
    end
  end
  return #errs == 0, errs
end

-- Choice ----------------------------------------------------------------------------------------
local function has_signal(signals, name)
  if type(signals) ~= "table" then return false end
  for i = 1, math.min(#signals, M.MAX_SIGNALS) do
    local s = signals[i]
    if s == name or (type(s) == "table" and s.name == name) then return true end
  end
  return false
end

local function honeypot_profile(path)
  local p = type(path) == "string" and lower(sub(path, 1, 1024)) or ""
  if find(p, "/.env", 1, true) then return "honeypot-env" end
  if find(p, "/.git", 1, true) then return "honeypot-git" end
  if find(p, "wp-login", 1, true) or find(p, "/wp-admin", 1, true) or find(p, "phpmyadmin", 1, true) then
    return "honeypot-wp-login"
  end
  return "file-not-found"
end

local function generic(app, fallback)
  local p = app.deception_profile
  if type(p) == "string" and M.PROFILES[p] then return p end
  return fallback
end

-- Precedence: rate limit (cheapest answer first) > honeypot > sqli/xss/lfi/open-redirect/prompt
-- injection (llm apps) > scanner/fuzzing > rce/expansion (generic-200) > anything else (default).
-- The app's deception_profile replaces only the generic answers (generic-200 and default).
function M.choose(category, signals, app, path)
  if type(app) ~= "table" then app = {} end
  if category == "ratelimit" or has_signal(signals, "ratelimit") then
    return app.ratelimit_profile == "soft-200" and "soft-200" or "cheap-429"
  end
  if category == "honeypot" or has_signal(signals, "honeypot") then return honeypot_profile(path) end
  if category == "sqli" then return "sql-stable" end
  if category == "xss" then return "echo-escaped" end
  if category == "lfi" or category == "traversal" then
    if app.fake_passwd == true or app.deception_profile == "fake-passwd" then return "fake-passwd" end
    return "file-not-found"
  end
  if category == "open-redirect" then return "no-redirect" end
  if category == "prompt-injection" and app.llm == true then return "llm-canned" end
  if category == "scanner" or category == "fuzzing" or has_signal(signals, "scanner")
      or has_signal(signals, "404-burst") then
    return "soft-200"
  end
  if category == "rce" or category == "expansion" then return generic(app, "generic-200") end
  return generic(app, "default")
end

-- Rendering -------------------------------------------------------------------------------------
local function render(p, ctx, rng)
  local cache, canaries, hashes = {}, {}, {}
  local bad
  local body = gsub(p.body, "{{([%w_]+)}}", function(name)
    local v = cache[name]
    if v then return v end
    local kind = kind_of(name)
    if kind == "input" then v = echo(ctx.input)
    elseif kind == "path" then v = echo(ctx.path)
    elseif GEN[kind] then
      v = GEN[kind](rng)
      if CANARY[kind] then canaries[#canaries + 1] = v; hashes[#hashes + 1] = payload_cache.fingerprint(v) end
    else bad = name; v = "" end
    cache[name] = v
    return v
  end)
  if bad then return nil, "deception: unknown placeholder in profile" end
  if find(body, "{{", 1, true) then return nil, "deception: malformed placeholder in profile" end
  if #body > M.MAX_BODY then body = sub(body, 1, M.MAX_BODY) end
  return body, canaries, hashes
end

local function headers_for(p)
  local h = { ["Content-Type"] = M.CONTENT_TYPES[p.content_type], ["Cache-Control"] = "no-store",
              ["X-Content-Type-Options"] = "nosniff" }
  if type(p.headers) == "table" then
    for k, v in pairs(p.headers) do
      local canon = type(k) == "string" and M.ALLOWED_HEADERS[lower(k)]
      if canon and type(v) == "string" and #v <= 128 and not find(v, "[%c]") then h[canon] = v end
    end
  end
  return h
end

local function delay(p, ctx, rng)
  local tp = p.tarpit
  if type(tp) ~= "table" or type(tp[1]) ~= "number" or type(tp[2]) ~= "number" or tp[2] <= 0 then return 0 end
  local active, per_ip = ctx.tarpit_active, ctx.tarpit_ip_active
  if type(active) ~= "number" or type(per_ip) ~= "number" then return 0 end   -- unknown load: no tarpit
  local cap = (type(ctx.tarpit_cap) == "number" and ctx.tarpit_cap > 0) and ctx.tarpit_cap or M.DEFAULT_TARPIT_CAP
  if active >= cap or per_ip >= M.PER_IP_TARPITS then return 0 end
  local lo, hi = floor(tp[1]), floor(tp[2])
  if lo < 0 then lo = 0 end
  if hi > M.MAX_DELAY then hi = M.MAX_DELAY end
  if lo > hi then return 0 end
  return lo + rng(hi - lo + 1)
end

local function honest()
  return { status = 429, profile = "never-deceive", delay_ms = 0, canaries = {}, canary_hashes = {},
           headers = { ["Content-Type"] = M.CONTENT_TYPES["text/plain"], ["Retry-After"] = "30",
                       ["Cache-Control"] = "no-store", ["X-Content-Type-Options"] = "nosniff" },
           body = "Too Many Requests. Please try again later.\n" }
end

local function build(name, p, ctx)
  if type(p) ~= "table" or type(p.body) ~= "string" or not M.CONTENT_TYPES[p.content_type]
      or not M.ALLOWED_STATUS[p.status] then
    return nil, "deception: invalid profile " .. sub(tostring(name), 1, 40)
  end
  local rng = new_rng(ctx.seed)
  local body, canaries, hashes = render(p, ctx, rng)
  if not body then return nil, canaries end
  return { status = p.status, headers = headers_for(p), body = body, delay_ms = delay(p, ctx, rng),
           canaries = canaries, canary_hashes = hashes, profile = name }
end

function M.respond(ctx)
  if type(ctx) ~= "table" then ctx = {} end
  if ctx.never_deceive == true then return honest() end
  local name = ctx.profile
  if type(name) ~= "string" then name = M.choose(ctx.category, ctx.signals, ctx.app, ctx.path) end
  local custom = type(ctx.profiles) == "table" and ctx.profiles[name] or nil
  local p = custom or M.PROFILES[name]
  local resp, err
  if p == nil then err = "deception: unknown profile " .. sub(name, 1, 40)
  elseif custom ~= nil and not M.validate_profile(custom) then
    -- custom (panel) profiles are re-checked on every use: a config path that skipped validation
    -- must not be able to serve scripts, redirects or real hosts
    err = "deception: custom profile " .. sub(name, 1, 40) .. " failed validation"
  else resp, err = build(name, p, ctx) end
  if resp then return resp end
  resp = assert(build("generic-200", M.PROFILES["generic-200"], ctx))
  resp.err = err
  return resp
end

-- Helpers for the adapter -----------------------------------------------------------------------
function M.seed(app_id, path, client_ip, day)
  local function part(v)
    if v == nil then return "" end
    v = tostring(v)
    if #v > 1024 then v = sub(v, 1, 1024) end
    return v
  end
  return payload_cache.fnv1a(part(app_id) .. "\0" .. part(path) .. "\0" .. part(client_ip) .. "\0" .. part(day))
end

function M.canary_candidates(s)
  local out = {}
  if type(s) ~= "string" then return out end
  if #s > payload_cache.MAX_INPUT then s = sub(s, 1, payload_cache.MAX_INPUT) end
  for token in s:gmatch("FAKE%-[%w%-]+") do
    if #out >= M.MAX_CANARY_CANDIDATES then break end
    if #token >= 12 then out[#out + 1] = payload_cache.fingerprint(token) end
  end
  return out
end

return M
