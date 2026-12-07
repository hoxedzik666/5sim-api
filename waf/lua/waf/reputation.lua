-- IP reputation (INFRA_V2 section 6.6). Pure Lua 5.1 / LuaJIT over an injected store
-- (ngx.shared.DICT-like: get(key) -> value | nil[, err] ; set(key, value, ttl) -> ok[, err]).
--
--   key(ip)                          -> "rep:<ipv4>" | "rep:<first 4 hextets>::/64" | nil, err
--   observe(store, ip, signals, now, cfg) -> rep   adds signal weights, decays, caps, writes back
--   get(store, ip, now, cfg)         -> rep        read-only view (decay applied on read)
--   state(score, cfg)                -> "clean" | "watch" | "suspicious" | "confirmed"   (score only)
--   parse_cidr(s)                    -> { v = 4|6, prefix, n | g } | nil
--   compile_allowlist(list)          -> compiled, errs
--   allowlisted(ip, list_or_compiled)-> bool       IPv4 and IPv6 CIDR / literal matching; IPv4-mapped
--                                                  IPv6 (::ffff:a.b.c.d / ::ffff:XXXX:XXXX) is IPv4
--   exportable(rep)                  -> bool       confirmed via >= 2 classes or credential canary only
--   rep = { score, state, confirmed_until, classes, allowlisted, err }
--
-- signals: list (first MAX_SIGNALS entries) of names ("scanner") or tables
--   { name = "rule", weight = 10, stage = "validated", sec_fetch_site = "same-origin" }.
--   Weight: explicit `weight`, else cfg.weights[name], else DEFAULT_WEIGHTS[name], else 0.
--   * "experimental" names and stage = "experimental" always weigh 0 (policy section 4).
--   * Poisoning guard (threat model H3): a signal whose sec_fetch_site is present and not "none" or
--     "same-origin" adds no class and cannot force `confirmed`; a honeypot or canary signal like that
--     weighs CROSS_SITE_WEIGHT (10) instead of its normal weight.
--   * A canary counts as "canary" only with position "authorization" or "body" (credential positions);
--     anywhere else (uri/args, or no position) it is class "canary-url", weight 40, never forcing.
--   * cfg is never trusted: a non-table cfg or invalid numeric fields fall back to defaults and set err.
--   * key(): the unspecified address (:: / 0.0.0.0) has no key (clean with err).
-- confirmed: credential canary reuse (forcing, weight > 0, not cross-site) OR score >= confirmed threshold with
--   signals from >= 2 distinct classes; one class alone caps the state at `suspicious`. Once reached,
--   confirmed holds for cfg.confirmed_ttl (default 3600 s) after the last signal (confirmed_until).
-- Stored value: "score:ts:confirmed_until:class1,class2" (legacy "score:ts" accepted), parsed
--   defensively; anything malformed reads as clean.
-- Failure policy: store errors (nil/false + err or a raised error) -> clean with `err` (fail open).
--   An invalid client IP -> clean with `err`. A store that is not a table or a non-number `now` is a
--   programmer error -> error().
-- Concurrency: read-modify-write without CAS; two workers updating one IP at once can lose one delta
--   (bounded: a signal, never a score increase that did not happen).
local M = {}

local floor, find, match, sub, lower, format = math.floor, string.find, string.match, string.sub,
  string.lower, string.format

M.DEFAULT_WEIGHTS = { honeypot = 150, canary = 200, ["canary-url"] = 40, scanner = 40, ["404-burst"] = 60,
                      ratelimit = 10, experimental = 0 }
M.DEFAULT_THRESHOLDS = { watch = 20, suspicious = 60, confirmed = 150 }
M.FORCING = { canary = true }
M.GUARDED = { honeypot = true, canary = true, ["canary-url"] = true }
-- Only a canary replayed where a credential goes proves the client read our decoy (review M3); in a URL
-- it can be planted by a third party (link previews, embeds) and counts as "canary-url".
M.CREDENTIAL_POSITIONS = { authorization = true, body = true }      -- weight drops to CROSS_SITE_WEIGHT when cross-site
M.TRUSTED_FETCH_SITE = { none = true, ["same-origin"] = true }
M.CROSS_SITE_WEIGHT = 10
M.CAP = 1000
M.DEFAULT_HALF_LIFE = 1800
M.DEFAULT_CONFIRMED_TTL = 3600
M.MAX_SIGNALS = 32
M.MAX_CLASSES = 8
M.MAX_ALLOWLIST = 1024
M.KEY_PREFIX = "rep:"

-- Addresses -------------------------------------------------------------------------------------
local function parse_v4(s)
  local a, b, c, d = match(s, "^(%d%d?%d?)%.(%d%d?%d?)%.(%d%d?%d?)%.(%d%d?%d?)$")
  if not a then return nil end
  local parts = { a, b, c, d }
  local n = 0
  for i = 1, 4 do
    local p = parts[i]
    if #p > 1 and sub(p, 1, 1) == "0" then return nil end     -- leading zeros are ambiguous (octal)
    local v = tonumber(p)
    if v > 255 then return nil end
    n = n * 256 + v
  end
  return n
end

local function v6_groups(part, allow_v4)
  local res = {}
  if part == "" then return res end
  local raw, count = {}, 0
  for g in (part .. ":"):gmatch("([^:]*):") do
    count = count + 1
    if count > 8 then return nil end
    raw[count] = g
  end
  for i = 1, count do
    local g = raw[i]
    if find(g, ".", 1, true) then
      if not (allow_v4 and i == count) then return nil end
      local v4 = parse_v4(g)
      if not v4 then return nil end
      res[#res + 1] = floor(v4 / 65536); res[#res + 1] = v4 % 65536
    else
      if not match(g, "^%x%x?%x?%x?$") then return nil end
      res[#res + 1] = tonumber(g, 16)
    end
  end
  return res
end

-- Returns an array of 8 numbers (16-bit groups) or nil. Zone ids (%eth0) are rejected.
local function parse_v6(s)
  if #s < 2 or #s > 45 or find(s, "[^%x:%.]") then return nil end
  s = lower(s)
  local dc = find(s, "::", 1, true)
  local groups
  if dc then
    local head, tail = sub(s, 1, dc - 1), sub(s, dc + 2)
    if find(tail, "::", 1, true) then return nil end
    local h, t = v6_groups(head, false), v6_groups(tail, true)
    if not h or not t or #h + #t > 7 then return nil end
    groups = {}
    for i = 1, #h do groups[i] = h[i] end
    for _ = 1, 8 - #h - #t do groups[#groups + 1] = 0 end
    for i = 1, #t do groups[#groups + 1] = t[i] end
  else
    groups = v6_groups(s, true)
    if not groups or #groups ~= 8 then return nil end
  end
  return groups
end

-- IPv4-mapped IPv6 (::ffff:a.b.c.d or ::ffff:XXXX:XXXX) is returned as IPv4 with mapped = true, so
-- keys and allowlists see one address whichever form the client used.
local function parse_addr(s)
  if type(s) ~= "string" or #s > 45 then return nil end
  local n = parse_v4(s)
  if n then return { v = 4, n = n, prefix = 32 } end
  local g = parse_v6(s)
  if not g then return nil end
  if g[1] == 0 and g[2] == 0 and g[3] == 0 and g[4] == 0 and g[5] == 0 and g[6] == 65535 then
    return { v = 4, n = g[7] * 65536 + g[8], prefix = 32, mapped = true }
  end
  return { v = 6, g = g, prefix = 128 }
end
M.parse_addr = parse_addr

function M.parse_cidr(s)
  if type(s) ~= "string" or #s > 49 then return nil end
  local addr, bits = match(s, "^([^/]+)/(%d%d?%d?)$")
  if not addr then
    if find(s, "/", 1, true) then return nil end
    return parse_addr(s)
  end
  local a = parse_addr(addr)
  if not a then return nil end
  local p = tonumber(bits)
  if a.mapped then                                  -- ::ffff:0:0/96 + n  ==  IPv4 /n
    if p < 96 or p > 128 then return nil end
    p = p - 96
  elseif p > (a.v == 4 and 32 or 128) then return nil end
  a.prefix = p
  return a
end

-- Does network `net` (parsed CIDR) contain address `a` (parsed address)?
local function contains(net, a)
  if net.v ~= a.v then return false end
  local p = net.prefix
  if net.v == 4 then
    if p == 0 then return true end
    local div = 2 ^ (32 - p)
    return floor(net.n / div) == floor(a.n / div)
  end
  local full = floor(p / 16)
  for i = 1, full do
    if net.g[i] ~= a.g[i] then return false end
  end
  local rem = p % 16
  if rem == 0 then return true end
  local div = 2 ^ (16 - rem)
  return floor(net.g[full + 1] / div) == floor(a.g[full + 1] / div)
end
M.contains = contains

function M.compile_allowlist(list)
  local out, errs = { _compiled = true }, {}
  if type(list) ~= "table" then return out, errs end
  for i = 1, math.min(#list, M.MAX_ALLOWLIST) do
    local c = M.parse_cidr(list[i])
    if c then out[#out + 1] = c else errs[#errs + 1] = "allowlist[" .. i .. "] is not an IP or CIDR" end
  end
  return out, errs
end

function M.allowlisted(ip, list)
  if type(list) ~= "table" then return false end
  local a = parse_addr(ip)
  if not a then return false end
  if list._compiled then
    for i = 1, #list do if contains(list[i], a) then return true end end
    return false
  end
  for i = 1, math.min(#list, M.MAX_ALLOWLIST) do
    local c = M.parse_cidr(list[i])
    if c and contains(c, a) then return true end
  end
  return false
end

-- IPv6 clients are keyed by their /64 (threat model C3: one host owns a whole /64).
local function unspecified(a)
  if a.v == 4 then return a.n == 0 end
  for i = 1, 8 do if a.g[i] ~= 0 then return false end end
  return true
end

function M.key(ip)
  local a = parse_addr(ip)
  if not a or unspecified(a) then return nil, "reputation: invalid client ip" end
  if a.v == 4 then
    local n = a.n
    return format("%s%d.%d.%d.%d", M.KEY_PREFIX, floor(n / 16777216), floor(n / 65536) % 256,
                  floor(n / 256) % 256, n % 256)
  end
  local g = a.g
  return format("%s%x:%x:%x:%x::/64", M.KEY_PREFIX, g[1], g[2], g[3], g[4])
end

-- Scores ----------------------------------------------------------------------------------------
local function finite_pos(v) return type(v) == "number" and v == v and v > 0 and v < math.huge end

local function thresholds(cfg)
  local t = type(cfg) == "table" and cfg.thresholds
  local d = M.DEFAULT_THRESHOLDS
  if type(t) ~= "table" then return d end
  return { watch = finite_pos(t.watch) and t.watch or d.watch,
           suspicious = finite_pos(t.suspicious) and t.suspicious or d.suspicious,
           confirmed = finite_pos(t.confirmed) and t.confirmed or d.confirmed }
end

function M.state(score, cfg)
  if type(score) ~= "number" or score ~= score then return "clean" end
  local t = thresholds(cfg)
  if score >= t.confirmed then return "confirmed" end
  if score >= t.suspicious then return "suspicious" end
  if score >= t.watch then return "watch" end
  return "clean"
end

-- cfg -> normalized cfg, err. Bad cfg never raises: invalid fields fall back to defaults and the
-- returned err is reported in rep.err.
local DEFAULT_CFG = { thresholds = M.DEFAULT_THRESHOLDS, weights = {} }
local function normalize_cfg(cfg)
  if cfg == nil then return DEFAULT_CFG end
  if type(cfg) ~= "table" then return DEFAULT_CFG, "reputation: cfg must be a table (defaults used)" end
  local bad
  local out = { thresholds = thresholds(cfg), weights = {}, allowlist = nil }
  for _, k in ipairs({ "half_life", "confirmed_ttl", "ttl" }) do
    local v = cfg[k]
    if v ~= nil then
      if finite_pos(v) then out[k] = v else bad = k end
    end
  end
  if cfg.weights ~= nil then
    if type(cfg.weights) == "table" then out.weights = cfg.weights else bad = "weights" end
  end
  if cfg.allowlist ~= nil then
    if type(cfg.allowlist) == "table" then out.allowlist = cfg.allowlist else bad = "allowlist" end
  end
  local t = cfg.thresholds
  if t ~= nil then
    if type(t) ~= "table" then bad = "thresholds"
    else
      for _, k in ipairs({ "watch", "suspicious", "confirmed" }) do
        if t[k] ~= nil and not finite_pos(t[k]) then bad = "thresholds." .. k end
      end
    end
  end
  if bad then return out, "reputation: invalid cfg." .. bad .. " (default used)" end
  return out
end

local function with_err(r, err)
  if err and not r.err then r.err = err end
  return r
end

local function num_cfg(cfg, k, default)
  local v = cfg and cfg[k]
  if type(v) == "number" and v > 0 and v < math.huge then return v end
  return default
end

-- "score:ts[:confirmed_until[:classes]]" -> entry | nil
local function parse_entry(raw)
  if type(raw) ~= "string" or #raw > 256 then return nil end
  local s, ts, rest = match(raw, "^(%d+%.?%d*):(%d+%.?%d*)(.*)$")
  if not s then return nil end
  local cu, classes_s = 0, ""
  if rest ~= "" then
    local c, cl = match(rest, "^:(%d+%.?%d*)(.*)$")
    if not c then return nil end
    cu = tonumber(c)
    if cl ~= "" then
      classes_s = match(cl, "^:([^:]*)$")
      if not classes_s then return nil end
    end
  end
  local score, t = tonumber(s), tonumber(ts)
  if not score or not t or not cu or score ~= score or t ~= t or score == math.huge or t == math.huge
      or cu == math.huge then return nil end
  if score > M.CAP then score = M.CAP end
  local classes, list = {}, {}
  for name in classes_s:gmatch("[^,]+") do
    if #list >= M.MAX_CLASSES then break end
    if #name <= 32 and match(name, "^[a-z0-9][a-z0-9%-]*$") and not classes[name] then
      classes[name] = true; list[#list + 1] = name
    end
  end
  return { score = score, ts = t, cu = cu, classes = classes, list = list }
end

local function encode_entry(score, ts, cu, list)
  return format("%.3f:%d:%d:%s", score, floor(ts), floor(cu), table.concat(list, ","))
end

local function decayed(entry, now, cfg)
  local hl = num_cfg(cfg, "half_life", M.DEFAULT_HALF_LIFE)
  local age = now - entry.ts
  if age <= 0 then return entry.score end
  return entry.score * 0.5 ^ (age / hl)
end

local function view(score, cu, nclasses, now, cfg, forced)
  local st = M.state(score, cfg)
  if st == "confirmed" and nclasses < 2 and not forced then st = "suspicious" end
  if cu > now then st = "confirmed" end
  return st
end

local function clean(err, extra)
  local r = { score = 0, state = "clean", confirmed_until = 0, err = err }
  if extra then for k, v in pairs(extra) do r[k] = v end end
  return r
end

local function check_args(store, now)
  if type(store) ~= "table" then error("reputation: store must be a table") end
  if type(now) ~= "number" or now ~= now then error("reputation: now must be a number") end
end

local function read(store, key)
  if type(store.get) ~= "function" then return nil, "reputation: store has no get" end
  local ok, v, err = pcall(store.get, store, key)
  if not ok then return nil, "reputation: store get failed (" .. sub(tostring(v), 1, 120) .. ")" end
  if v == nil and err then return nil, "reputation: store get failed (" .. sub(tostring(err), 1, 120) .. ")" end
  if v == nil then return false end                   -- missing key: a normal miss, not an error
  return v
end

local function get(store, ip, now, cfg)
  local key, kerr = M.key(ip)
  if not key then return clean(kerr) end
  local raw, err = read(store, key)
  if raw == nil then return clean(err) end
  if raw == false then return clean() end
  local e = parse_entry(raw)
  if not e then return clean("reputation: corrupt entry ignored") end
  local score = decayed(e, now, cfg)
  return { score = score, state = view(score, e.cu, #e.list, now, cfg, false), confirmed_until = e.cu,
           classes = e.list }
end

function M.get(store, ip, now, cfg)
  check_args(store, now)
  local c, cerr = normalize_cfg(cfg)
  return with_err(get(store, ip, now, c), cerr)
end

-- Sum signal weights; returns delta, forced (canary), set of new classes.
local function weigh(signals, cfg)
  local delta, forced, classes = 0, false, {}
  if type(signals) ~= "table" then return delta, forced, classes end
  local weights = cfg.weights
  for i = 1, math.min(#signals, M.MAX_SIGNALS) do
    local s = signals[i]
    local name, w, site
    if type(s) == "string" then name = s
    elseif type(s) == "table" then
      name, w, site = s.name, s.weight, s.sec_fetch_site
      if s.stage == "experimental" then name = "experimental" end
      if name == "canary" and not M.CREDENTIAL_POSITIONS[s.position] then name = "canary-url" end
    end
    if name == "canary" and type(s) ~= "table" then name = "canary-url" end  -- no position: not a credential
    if type(name) == "string" and #name <= 32 then
      if name == "experimental" then w = 0
      elseif type(w) ~= "number" then
        w = weights[name]
        if type(w) ~= "number" then w = M.DEFAULT_WEIGHTS[name] or 0 end
      end
      if w ~= w or w < 0 then w = 0 elseif w > M.CAP then w = M.CAP end
      local trusted = site == nil or (type(site) == "string" and M.TRUSTED_FETCH_SITE[lower(site)])
      if not trusted and M.GUARDED[name] and w > 0 then w = M.CROSS_SITE_WEIGHT end
      if w > 0 then
        delta = delta + w
        if trusted then
          classes[name] = true
          if M.FORCING[name] then forced = true end
        end
      end
    end
  end
  return delta, forced, classes
end

local function observe(store, ip, signals, now, cfg)
  if M.allowlisted(ip, cfg.allowlist) then return clean(nil, { allowlisted = true }) end
  local key, kerr = M.key(ip)
  if not key then return clean(kerr) end
  local delta, forced, new_classes = weigh(signals, cfg)
  if delta <= 0 then return get(store, ip, now, cfg) end

  local raw, err = read(store, key)
  if raw == nil then return clean(err) end
  local e = raw ~= false and parse_entry(raw) or nil
  local base, cu, list, have = 0, 0, {}, {}
  if e then
    base, cu = decayed(e, now, cfg), e.cu
    for i = 1, #e.list do list[i] = e.list[i]; have[e.list[i]] = true end
  end
  local names = {}
  for name in pairs(new_classes) do names[#names + 1] = name end
  table.sort(names)                                  -- deterministic stored value
  for _, name in ipairs(names) do
    if not have[name] and #list < M.MAX_CLASSES and match(name, "^[a-z0-9][a-z0-9%-]*$") then
      have[name] = true; list[#list + 1] = name
    end
  end
  local score = base + delta
  if score > M.CAP then score = M.CAP end

  local ttl_conf = num_cfg(cfg, "confirmed_ttl", M.DEFAULT_CONFIRMED_TTL)
  local confirmed_threshold = cfg.thresholds.confirmed
  if forced or (score >= confirmed_threshold and #list >= 2) then
    if now + ttl_conf > cu then cu = now + ttl_conf end
  end
  local ttl = num_cfg(cfg, "ttl", num_cfg(cfg, "half_life", M.DEFAULT_HALF_LIFE) * 10)
  if ttl < ttl_conf + 60 then ttl = ttl_conf + 60 end

  if type(store.set) ~= "function" then return clean("reputation: store has no set") end
  local ok, res, serr = pcall(store.set, store, key, encode_entry(score, now, cu, list), ttl)
  if not ok then return clean("reputation: store set failed (" .. sub(tostring(res), 1, 120) .. ")") end
  if not res then return clean("reputation: store set failed (" .. sub(tostring(serr), 1, 120) .. ")") end
  return { score = score, state = view(score, cu, #list, now, cfg, forced), confirmed_until = cu, classes = list }
end

function M.observe(store, ip, signals, now, cfg)
  check_args(store, now)
  local c, cerr = normalize_cfg(cfg)
  return with_err(observe(store, ip, signals, now, c), cerr)
end

-- exportable(rep) -> bool: only `confirmed` reached through >= 2 signal classes or a canary replayed in
-- a credential position may ever leave the gateway (Cloudflare export, ADR-016). "canary-url" alone or
-- a single class with a high score never qualifies.
function M.exportable(r)
  if type(r) ~= "table" or r.state ~= "confirmed" or type(r.classes) ~= "table" then return false end
  local n, credential_canary = 0, false
  for i = 1, math.min(#r.classes, M.MAX_CLASSES) do
    local c = r.classes[i]
    if type(c) == "string" then
      n = n + 1
      if c == "canary" then credential_canary = true end
    end
  end
  return credential_canary or n >= 2
end

return M
