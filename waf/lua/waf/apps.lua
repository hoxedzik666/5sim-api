-- Per-app registry (INFRA_V2 sections 3 and 6.1): waf/apps/apps.json validated, compiled and matched
-- by Host. Pure Lua 5.1 / LuaJIT.
--
--   validate(registry)          -> ok, errs        errs is an array of strings (empty when ok)
--   compile(registry, plane?)   -> compiled | nil, errs
--                                                  validates the WHOLE registry (ids and hosts stay unique
--                                                  across planes), then keeps only the apps of `plane`
--                                                  ("public" or "management"; nil = every app). A gateway
--                                                  compiles its own plane, so a management host is never
--                                                  matched (= never proxied) by the public gateway (ADR-018)
--   match(compiled, host)       -> app | nil       case-insensitive, strips ":port" and one trailing dot;
--                                                  exact hosts first, then one leading "*." label;
--                                                  nil/non-string/oversized host -> nil (caller serves
--                                                  the `default` decoy)
--   path_denied(app, path)      -> bool            prefix match on deny_paths
--   never_deceive(app, path)    -> bool            prefix match on never_deceive (honest 429, no decoy)
--   path_public(app, path)      -> bool            public_paths allow-list: "/" = root only, entry ending
--                                                  in "/" = prefix, else exact; empty/absent list = true;
--                                                  non-string or over-long path = false (fail closed)
--   allowlist_errors(list, where) -> errs          allowlist syntax + floor checks for other lists
--
-- Registry: { schema = 1, version = "<string>", apps = [ app, ... ] }
-- App fields (unknown fields are rejected so a typo such as "deny_path" cannot silently drop a guard):
--   id                 ^[a-z][a-z0-9-]{1,30}$, unique
--   hosts              non-empty array; lowercase hostnames without port; only a single leading "*."
--                      (covering exactly one label, and not a bare "*.tld"); unique across apps
--   upstream           nginx upstream name [A-Za-z_][A-Za-z0-9_.-]{0,63}
--   plane              public | management | absent (= public). Management apps are served only by the
--                      management gateway (mgmt-gateway, behind mTLS), which proxies to the target fixed
--                      in its own server block; their `upstream` is a label there, not an nginx upstream
--   mode               monitor | deceive | enforce | absent (global WAF_MODE applies)
--   public_paths, deny_paths, never_deceive   arrays of paths starting with "/"
--                      public_paths, when non-empty, is an allow-list enforced by waf.pipeline: any
--                      other path gets the deny route (404 decoy, never proxied) in every mode
--   deception_profile  a name in waf.deception.PROFILES
--   ratelimit_profile  cheap-429 | soft-200 (decoy over the rate limit; default cheap-429)
--   llm, fake_passwd   booleans (fake_passwd: owner opt-in for the fake /etc/passwd decoy)
--   limits             { rps <= 10000, burst <= 100000, conn <= 10000, body_kb <= 10240 } positive integers
--   allowlist          IPv4/IPv6 addresses or CIDRs, syntactically valid, at least /24 (IPv4) or /48
--                      (IPv6) and never overlapping private, loopback, link-local, CGNAT, IPv4-mapped
--                      or WireGuard ranges (threat model C3: a broken real-IP setup must not turn an
--                      allowlist entry into "allow everyone")
-- Path checks lowercase the path, drop ?query/#fragment, decode %XX (1..3 rounds, every reading), map "\\" to "/", remove
-- dot segments and collapse repeated slashes, so they err towards matching. A non-string path, or one
-- whose path part exceeds MAX_NORM_PATH bytes, counts as matching when the list is not empty (deny: fail
-- closed; never_deceive: an honest answer instead of a decoy) and as NOT public for public_paths.
local deception = require "waf.deception"
local reputation = require "waf.reputation"

local M = {}

local find, sub, lower, match, gsub, char = string.find, string.sub, string.lower, string.match,
  string.gsub, string.char

M.SCHEMA = 1
M.MODES = { monitor = true, deceive = true, enforce = true }
M.PLANES = { public = true, management = true }
M.DEFAULT_PLANE = "public"
M.RATELIMIT_PROFILES = { ["cheap-429"] = true, ["soft-200"] = true }
M.LIMITS = { rps = 10000, burst = 100000, conn = 10000, body_kb = 10240 }
M.FIELDS = { id = true, hosts = true, upstream = true, plane = true, mode = true, public_paths = true,
             deny_paths = true, never_deceive = true, deception_profile = true, ratelimit_profile = true,
             llm = true, fake_passwd = true, limits = true, allowlist = true }
M.MAX_APPS = 256
M.MAX_HOSTS = 64
M.MAX_PATHS = 100
M.MAX_PATH_LEN = 256
M.MAX_HOST_LEN = 253
M.MAX_NORM_PATH = 4096
M.MAX_ALLOWLIST = 256
M.ALLOWLIST_MIN_PREFIX = { [4] = 24, [6] = 48 }
-- Networks a public allowlist must never overlap. 10.66.0.0/24 (WireGuard) is inside 10.0.0.0/8 and
-- listed for clarity.
M.ALLOWLIST_FORBIDDEN = { "10.0.0.0/8", "10.66.0.0/24", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
                          "169.254.0.0/16", "100.64.0.0/10", "0.0.0.0/8", "fc00::/7", "fe80::/10",
                          "::1/128", "::/128" }
-- IPv4-mapped entries (::ffff:a.b.c.d) are parsed as IPv4 by waf.reputation and checked as IPv4.
local FORBIDDEN = {}
for i, s in ipairs(M.ALLOWLIST_FORBIDDEN) do FORBIDDEN[i] = assert(reputation.parse_cidr(s)) end

local function add(errs, msg) errs[#errs + 1] = msg end
local function show(v)                 -- error messages never echo long or odd values
  if type(v) ~= "string" then return type(v) end
  v = gsub(sub(v, 1, 64), "[%c]", "?")
  return v
end

local function valid_id(id)
  return type(id) == "string" and #id >= 2 and #id <= 31 and match(id, "^[a-z][a-z0-9%-]+$") ~= nil
end

local function valid_label(l)
  return #l >= 1 and #l <= 63 and (match(l, "^[a-z0-9]$") ~= nil or match(l, "^[a-z0-9][a-z0-9%-]*[a-z0-9]$") ~= nil)
end

local function valid_host(h)
  if type(h) ~= "string" or #h == 0 or #h > M.MAX_HOST_LEN then return false end
  local rest, wildcard = h, false
  if sub(h, 1, 2) == "*." then rest, wildcard = sub(h, 3), true end
  local labels = 0
  for label in (rest .. "."):gmatch("([^.]*)%.") do
    if not valid_label(label) then return false end
    labels = labels + 1
  end
  if wildcard and labels < 2 then return false end
  return labels >= 1
end

local function check_paths(errs, w, name, list)
  if list == nil then return end
  if type(list) ~= "table" then add(errs, w .. ": " .. name .. " must be an array of paths"); return end
  if #list > M.MAX_PATHS then add(errs, w .. ": " .. name .. " has more than " .. M.MAX_PATHS .. " entries") end
  for i = 1, math.min(#list, M.MAX_PATHS) do
    local p = list[i]
    local item = w .. ": " .. name .. "[" .. i .. "]"
    if type(p) ~= "string" or sub(p, 1, 1) ~= "/" then add(errs, item .. " must start with /")
    elseif #p > M.MAX_PATH_LEN then add(errs, item .. " is longer than " .. M.MAX_PATH_LEN .. " bytes")
    elseif find(p, "[%s%c]") then add(errs, item .. " must not contain whitespace or control characters") end
  end
end

local function check_limits(errs, w, limits)
  if limits == nil then return end
  if type(limits) ~= "table" then add(errs, w .. ": limits must be an object"); return end
  for k, v in pairs(limits) do
    local max = M.LIMITS[k]
    if not max then add(errs, w .. ": unknown limit " .. show(k))
    elseif type(v) ~= "number" or v % 1 ~= 0 or v < 1 or v > max then
      add(errs, w .. ": limits." .. k .. " must be an integer in 1.." .. max)
    end
  end
end

local function overlaps(a, b) return reputation.contains(a, b) or reputation.contains(b, a) end

local function check_allowlist(errs, w, list)
  if list == nil then return end
  if type(list) ~= "table" then add(errs, w .. ": allowlist must be an array"); return end
  if #list > M.MAX_ALLOWLIST then add(errs, w .. ": allowlist has more than " .. M.MAX_ALLOWLIST .. " entries") end
  for i = 1, math.min(#list, M.MAX_ALLOWLIST) do
    local item = w .. ": allowlist[" .. i .. "]"
    local c = reputation.parse_cidr(list[i])
    if not c then add(errs, item .. " is not an IPv4/IPv6 address or CIDR")
    elseif c.prefix < M.ALLOWLIST_MIN_PREFIX[c.v] then
      add(errs, item .. " is wider than /" .. M.ALLOWLIST_MIN_PREFIX[c.v])
    else
      for _, f in ipairs(FORBIDDEN) do
        if overlaps(f, c) then
          add(errs, item .. " overlaps a private, loopback, link-local or WireGuard range"); break
        end
      end
    end
  end
end

-- allowlist_errors(list, where) -> errs (array, empty when valid): the app allowlist checks (syntax,
-- /24 and /48 floors, forbidden ranges) for other lists such as the snapshot's settings.ip_allow.
-- A nil list is valid (no entries).
function M.allowlist_errors(list, where)
  local errs = {}
  check_allowlist(errs, type(where) == "string" and where or "allowlist", list)
  return errs
end

local function check_app(errs, a, i, seen_ids, seen_hosts)
  local w = "apps[" .. i .. "]"
  if type(a) ~= "table" then add(errs, w .. " must be an object"); return end
  if not valid_id(a.id) then add(errs, w .. ": id must match ^[a-z][a-z0-9-]{1,30}$")
  elseif seen_ids[a.id] then add(errs, w .. ": duplicate id " .. a.id)
  else seen_ids[a.id] = true; w = w .. " (" .. a.id .. ")" end
  for k in pairs(a) do
    if not M.FIELDS[k] then add(errs, w .. ": unknown field " .. show(k)) end
  end
  if type(a.hosts) ~= "table" or #a.hosts == 0 then add(errs, w .. ": hosts must be a non-empty array")
  else
    if #a.hosts > M.MAX_HOSTS then add(errs, w .. ": more than " .. M.MAX_HOSTS .. " hosts") end
    for j = 1, math.min(#a.hosts, M.MAX_HOSTS) do
      local h = a.hosts[j]
      if not valid_host(h) then
        add(errs, w .. ": host[" .. j .. "] " .. show(h) .. " is not a lowercase hostname (no port, only a leading *.)")
      elseif seen_hosts[h] then add(errs, w .. ": duplicate host " .. h)
      else seen_hosts[h] = true end
    end
  end
  if type(a.upstream) ~= "string" or #a.upstream > 64 or not match(a.upstream, "^[%a_][%w_%.%-]*$") then
    add(errs, w .. ": upstream must be an nginx upstream name ([A-Za-z_][A-Za-z0-9_.-]*)")
  end
  if a.plane ~= nil and (type(a.plane) ~= "string" or not M.PLANES[a.plane]) then
    add(errs, w .. ": plane must be public or management")
  end
  if a.mode ~= nil and not M.MODES[a.mode] then add(errs, w .. ": mode must be monitor, deceive or enforce") end
  check_paths(errs, w, "public_paths", a.public_paths)
  check_paths(errs, w, "deny_paths", a.deny_paths)
  check_paths(errs, w, "never_deceive", a.never_deceive)
  if a.deception_profile ~= nil and (type(a.deception_profile) ~= "string" or not deception.PROFILES[a.deception_profile]) then
    add(errs, w .. ": unknown deception_profile " .. show(a.deception_profile))
  end
  if a.ratelimit_profile ~= nil and not M.RATELIMIT_PROFILES[a.ratelimit_profile] then
    add(errs, w .. ": ratelimit_profile must be cheap-429 or soft-200")
  end
  for _, k in ipairs({ "llm", "fake_passwd" }) do
    if a[k] ~= nil and type(a[k]) ~= "boolean" then add(errs, w .. ": " .. k .. " must be a boolean") end
  end
  check_limits(errs, w, a.limits)
  check_allowlist(errs, w, a.allowlist)
end

function M.validate(reg)
  if type(reg) ~= "table" then return false, { "registry must be an object" } end
  local errs = {}
  if reg.schema ~= M.SCHEMA then add(errs, "schema must be " .. M.SCHEMA) end
  if type(reg.version) ~= "string" or reg.version == "" or #reg.version > 64 then
    add(errs, "version must be a non-empty string (at most 64 bytes)")
  end
  if type(reg.apps) ~= "table" or #reg.apps == 0 then
    add(errs, "apps must be a non-empty array"); return false, errs
  end
  if #reg.apps > M.MAX_APPS then add(errs, "more than " .. M.MAX_APPS .. " apps") end
  local seen_ids, seen_hosts = {}, {}
  for i = 1, math.min(#reg.apps, M.MAX_APPS) do check_app(errs, reg.apps[i], i, seen_ids, seen_hosts) end
  return #errs == 0, errs
end

local function lower_list(list)
  local out = {}
  if type(list) == "table" then
    for i = 1, #list do if type(list[i]) == "string" then out[#out + 1] = lower(list[i]) end end
  end
  return out
end

function M.compile(reg, plane)
  if plane ~= nil and not M.PLANES[plane] then return nil, { "plane must be public or management" } end
  local ok, errs = M.validate(reg)
  if not ok then return nil, errs end
  local out = { schema = reg.schema, version = reg.version, plane = plane, apps = {}, by_id = {}, exact = {},
                wildcard = {} }
  for _, a in ipairs(reg.apps) do
    if plane == nil or (a.plane or M.DEFAULT_PLANE) == plane then
      out.apps[#out.apps + 1] = M.compile_app(a)
    end
  end
  for _, c in ipairs(out.apps) do
    out.by_id[c.id] = c
    for _, h in ipairs(c.hosts) do
      if sub(h, 1, 2) == "*." then out.wildcard[sub(h, 3)] = c else out.exact[h] = c end
    end
  end
  return out
end

-- One validated app -> its compiled copy (lowercased path lists, compiled allowlist).
function M.compile_app(a)
  local c = {}
  for k, v in pairs(a) do c[k] = v end
  c.plane = a.plane or M.DEFAULT_PLANE
  c.deny_lc = lower_list(a.deny_paths)
  c.public_lc = lower_list(a.public_paths)
  c.never_deceive_lc = lower_list(a.never_deceive)
  c.allowlist_compiled = reputation.compile_allowlist(a.allowlist or {})
  return c
end

function M.match(compiled, host)
  if type(compiled) ~= "table" or type(compiled.exact) ~= "table" or type(host) ~= "string" then return nil end
  if #host == 0 or #host > M.MAX_HOST_LEN + 8 then return nil end
  local h = lower(host)
  local port_less = match(h, "^([^:]*):%d*$")           -- one colon: host:port (IPv6 literals stay as is)
  if port_less then h = port_less end
  if sub(h, -1) == "." then h = sub(h, 1, -2) end
  if h == "" then return nil end
  local app = compiled.exact[h]
  if app then return app end
  local dot = find(h, ".", 1, true)
  if dot and dot > 1 and compiled.wildcard then return compiled.wildcard[sub(h, dot + 1)] end
  return nil
end

-- Path readings. The backend gets the raw path and may decode it once (Werkzeug, nginx), twice, or
-- treat ";params" as path parameters (Tomcat, Jetty). Every plausible reading is computed and the
-- caller is conservative in both directions: denied / never_deceive if ANY reading matches, public only
-- if ALL readings are public. A single over-decoded reading would let "/admin/%252e%252e/static/x"
-- (once decoded: under /admin) pass as public.
-- Each reading: lowercase, drop ?query/#fragment, decode %XX 1..3 rounds (stop when stable, like
-- normalize.urldecode_multi), "\\" as "/", optionally drop ";params" per segment, then remove dot
-- segments (RFC 3986 5.2.4: "." dropped, ".." pops; never above the root) and empty segments.
-- Returns nil when the path (without query) is longer than MAX_NORM_PATH: truncating it could cut off
-- dot segments ("/static/<4 KB>/../../admin") and change what the path resolves to, so callers fail
-- closed instead (deny/never_deceive: matching; public_paths: not public).
local function resolve(path, strip_params)
  local segs, n, last = {}, 0, nil
  for raw in path:gmatch("[^/]+") do
    local seg = strip_params and match(raw, "^[^;]*") or raw
    last = seg
    if seg == "" then
      -- "/;x/" is an empty segment once its params are dropped
    elseif seg == ".." then
      if n > 0 then segs[n] = nil; n = n - 1 end
    elseif seg ~= "." then
      n = n + 1; segs[n] = seg
    end
  end
  local out = "/" .. table.concat(segs, "/")
  -- A directory-like ending keeps its slash: "x/", or a last segment that is ".", ".." or empty
  -- ("/secret/x/..;" and "/secret/;x" both mean "/secret/" to a Tomcat-style backend).
  if n > 0 and (sub(path, -1) == "/" or last == "" or last == "." or last == "..") then out = out .. "/" end
  return out
end

local function norm_paths(path)
  path = match(path, "^[^?#]*")
  if #path > M.MAX_NORM_PATH then return nil end
  local out, seen = {}, {}
  local function add(p)
    if not seen[p] then seen[p] = true; out[#out + 1] = p end
  end
  local cur = path
  for _ = 1, 3 do
    local decoded = gsub(cur, "%%(%x%x)", function(hex) return char(tonumber(hex, 16)) end)
    local stage = lower(gsub(decoded, "\\", "/"))
    add(resolve(stage, false))
    add(resolve(stage, true))
    if decoded == cur then break end
    cur = decoded
  end
  return out
end
M._norm_paths = norm_paths  -- tests

local function prefix_match(list, path)
  if #list == 0 then return false end
  if type(path) ~= "string" then return true end
  local ps = norm_paths(path)
  if not ps then return true end
  for j = 1, #ps do
    local p = ps[j]
    for i = 1, #list do
      local pre = list[i]
      if sub(p, 1, #pre) == pre then return true end
    end
  end
  return false
end

function M.path_denied(app, path)
  if type(app) ~= "table" then return false end
  return prefix_match(app.deny_lc or lower_list(app.deny_paths), path)
end

function M.never_deceive(app, path)
  if type(app) ~= "table" then return false end
  return prefix_match(app.never_deceive_lc or lower_list(app.never_deceive), path)
end

local function public_one(list, p)
  for i = 1, #list do
    local entry = list[i]
    if entry == "/" then
      if p == "/" then return true end
    elseif sub(entry, -1) == "/" then
      if sub(p, 1, #entry) == entry then return true end
    elseif p == entry then
      return true
    end
  end
  return false
end

-- public_paths: entry "/" = the root only, entry ending in "/" = prefix, anything else = exact match,
-- on every reading of the path (all must be public). An empty or absent list means "no restriction"
-- (every path not in deny_paths is proxied, the behaviour before public_paths was enforced).
function M.path_public(app, path)
  if type(app) ~= "table" then return false end
  local list = app.public_lc or lower_list(app.public_paths)
  if #list == 0 then return true end
  if type(path) ~= "string" then return false end
  local ps = norm_paths(path)
  if not ps then return false end
  for j = 1, #ps do
    if not public_one(list, ps[j]) then return false end
  end
  return true
end

return M
