-- Signed config snapshots (contract section 5, D4; INFRA_V2 6.9). Pure Lua 5.1 / LuaJIT: no IO, no
-- ngx. The adapter reads Redis and the key files and passes strings in.
--
--   parse(envelope_json, opts) -> cfg | nil, reason
--     opts = { keys = { [key_id] = raw 32-byte public key }, now = epoch seconds (number),
--              last_serial = serial of the snapshot in use (nil when running on image files),
--              min_serial = integer from waf/keys/min_serial (default 0),
--              image_rules = compiled ruleset used when the snapshot has "rules": null,
--              verify = function(pub, msg, sig) -> true|false   (default waf.ed25519.verify),
--              regex_check = function(pattern) -> true | nil, err (optional; the adapter passes an
--                            ngx.re compile check so a snapshot with a broken regex is rejected),
--              plane = "public" | "management" | nil (waf.apps.compile: the whole registry is
--                      validated, only this plane's apps are kept; nil = every app) }
--     Order (contract section 5): size -> envelope JSON -> envelope fields/version -> key lookup ->
--     strict base64 of snapshot and signature -> Ed25519 verify over the decoded snapshot BYTES ->
--     only then JSON-decode the snapshot -> fields -> key_id match -> serial (> last_serial,
--     >= min_serial) -> times (issued_at <= now + 300, expires_at > now, validity <= 72 h) -> apps
--     (waf.apps.compile) -> rules (waf.rules.compile, null = image_rules) -> settings.
--     reason is one of REASONS: a short fixed string, never snapshot content (log it as
--     "waf: config_rejected <reason>").
--   cfg = { source = "snapshot" | "image", serial, issued_at, expires_at, key_id,
--           apps = compiled registry (waf.apps), ruleset = compiled ruleset (waf.rules),
--           rules_from_image = bool, settings = normalized settings (below) }
--   from_image(registry, ruleset, settings?, plane?) -> cfg | nil, reason
--     bootstrap config from the image files (decoded apps.json, decoded or compiled ruleset, optional
--     settings table, optional plane as in parse); serial = nil.
--   validate_settings(s) -> settings | nil, errs
--     settings = { under_attack = bool (default false), tarpit = bool (default true),
--                  ip_allow = { cidr strings }, ip_allow_compiled = waf.reputation compiled list,
--                  ip_clear = { { ip, at } }, global_ratelimit = { limit, window } | nil,
--                  payload_ttl = seconds (PAYLOAD_TTL_MIN..PAYLOAD_TTL_MAX, default 604800 = D5) }
--     Unknown fields are rejected; ip_allow has the app allowlist floors (waf.apps.allowlist_errors).
--   base64_decode(s) -> bytes | nil, err      strict RFC 4648: alphabet A-Z a-z 0-9 + /, length a
--                                              multiple of 4, padding only at the end, zero pad bits
--   parse_key(text) -> raw32 | nil, reason     key file: one line of base64 of the raw 32-byte key
--   parse_min_serial(text) -> integer | nil, reason
--   load_keys(files) -> keys, errs             files = { ["<key_id>.pub"] = content, ... }
local apps = require "waf.apps"
local ed25519 = require "waf.ed25519"
local json = require "waf.json"
local reputation = require "waf.reputation"
local rules = require "waf.rules"

local M = {}

local byte, char, sub, match, concat = string.byte, string.char, string.sub, string.match, table.concat
local floor = math.floor

M.ENVELOPE_VERSION = 1
M.MAX_ENVELOPE = 1048576            -- bytes of the JSON envelope (Redis value)
M.MAX_SNAPSHOT = 720896             -- bytes of the decoded snapshot (base64 of it fits MAX_ENVELOPE)
M.MAX_FUTURE_SKEW = 300             -- issued_at may be at most this far in the future
M.MAX_VALIDITY = 72 * 3600          -- expires_at - issued_at
M.MAX_SERIAL = 9007199254740991     -- 2^53 - 1: exact in doubles
M.MAX_KEY_ID = 64
M.MAX_KEYS = 32
M.MAX_IP_CLEAR = 1000
M.MAX_IP_ALLOW = apps.MAX_ALLOWLIST
M.PAYLOAD_TTL_MIN, M.PAYLOAD_TTL_MAX, M.PAYLOAD_TTL_DEFAULT = 3600, 2592000, 604800
M.GLOBAL_RL_MAX_LIMIT, M.GLOBAL_RL_MAX_WINDOW = 1000000, 86400

M.ENVELOPE_FIELDS = { v = true, key_id = true, snapshot_b64 = true, sig_b64 = true }
M.SNAPSHOT_FIELDS = { serial = true, issued_at = true, expires_at = true, key_id = true, apps = true,
                      rules = true, settings = true }
M.SETTINGS_FIELDS = { under_attack = true, tarpit = true, ip_allow = true, ip_clear = true,
                      global_ratelimit = true, payload_ttl = true }
M.REASONS = { "opts_invalid", "envelope_missing", "envelope_too_large", "envelope_json", "envelope_fields",
              "envelope_version", "unknown_key", "snapshot_b64", "snapshot_too_large", "sig_b64",
              "verifier_unavailable", "bad_signature", "snapshot_json", "snapshot_fields", "key_id_mismatch",
              "serial_invalid", "serial_replayed", "serial_below_min", "times_invalid", "issued_in_future",
              "expired", "validity_invalid", "apps_invalid", "plane_empty", "rules_missing", "rules_invalid", "settings_invalid" }

local function is_null(v) return v == nil or v == json.null end
local function is_object(v) return type(v) == "table" and v ~= json.null and getmetatable(v) ~= json.array_mt end
local function int_in(v, lo, hi) return type(v) == "number" and v == v and v % 1 == 0 and v >= lo and v <= hi end
local function valid_key_id(k)
  return type(k) == "string" and #k >= 1 and #k <= M.MAX_KEY_ID and match(k, "^[%w][%w%._%-]*$") ~= nil
end

-- A JSON array decoded by waf.json (array_mt) or a plain Lua sequence; objects with keys are refused.
local function is_array(v)
  if type(v) ~= "table" or v == json.null then return false end
  local n = 0
  for k in pairs(v) do
    if type(k) ~= "number" or k < 1 or k % 1 ~= 0 then return false end
    n = n + 1
  end
  return n == #v
end

-- base64 ------------------------------------------------------------------------------------------
local DEC = {}
do
  local alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
  for i = 1, 64 do DEC[byte(alphabet, i)] = i - 1 end
end

function M.base64_decode(s)
  if type(s) ~= "string" then return nil, "base64: not a string" end
  local n = #s
  if n == 0 then return "" end
  if n % 4 ~= 0 then return nil, "base64: length is not a multiple of 4" end
  local pad = 0
  if sub(s, -2) == "==" then pad = 2 elseif sub(s, -1) == "=" then pad = 1 end
  local out, k = {}, 0
  local full_end = n - (pad > 0 and 4 or 0)
  for i = 1, full_end, 4 do
    local a, b, c, d = byte(s, i, i + 3)
    local va, vb, vc, vd = DEC[a], DEC[b], DEC[c], DEC[d]
    if not (va and vb and vc and vd) then return nil, "base64: invalid character" end
    local v = va * 262144 + vb * 4096 + vc * 64 + vd
    k = k + 1
    out[k] = char(floor(v / 65536), floor(v / 256) % 256, v % 256)
  end
  if pad > 0 then
    local a, b, c = byte(s, n - 3, n - 1)
    local va, vb = DEC[a], DEC[b]
    if not (va and vb) then return nil, "base64: invalid character" end
    if pad == 2 then
      if vb % 16 ~= 0 then return nil, "base64: non-zero padding bits" end
      k = k + 1
      out[k] = char(va * 4 + floor(vb / 16))
    else
      local vc = DEC[c]
      if not vc then return nil, "base64: invalid character" end
      if vc % 4 ~= 0 then return nil, "base64: non-zero padding bits" end
      local v = va * 4096 + vb * 64 + vc
      k = k + 1
      out[k] = char(floor(v / 1024), floor(v / 4) % 256)
    end
  end
  return concat(out)
end

-- Key files -----------------------------------------------------------------------------------------
local function trim(s) return (match(s, "^%s*(.-)%s*$")) end

function M.parse_key(text)
  if type(text) ~= "string" or #text > 256 then return nil, "key_format" end
  local t = trim(text)
  if #t ~= 44 or match(t, "%s") then return nil, "key_format" end
  local raw = M.base64_decode(t)
  if not raw or #raw ~= 32 then return nil, "key_format" end
  return raw
end

function M.parse_min_serial(text)
  if type(text) ~= "string" or #text > 64 then return nil, "min_serial_format" end
  local t = trim(text)
  if not match(t, "^%d+$") or #t > 15 then return nil, "min_serial_format" end
  return tonumber(t)
end

function M.load_keys(files)
  local keys, errs, count = {}, {}, 0
  if type(files) ~= "table" then return keys, { "files must be a table" } end
  local names = {}
  for name in pairs(files) do
    if type(name) == "string" then names[#names + 1] = name end
  end
  table.sort(names)
  for _, name in ipairs(names) do
    local id = match(name, "^(.+)%.pub$")
    if id then
      if not valid_key_id(id) then errs[#errs + 1] = "invalid key file name"
      elseif count >= M.MAX_KEYS then errs[#errs + 1] = "more than " .. M.MAX_KEYS .. " keys"
      else
        local raw = M.parse_key(files[name])
        if raw then keys[id] = raw; count = count + 1
        else errs[#errs + 1] = id .. ": key_format" end
      end
    end
  end
  return keys, errs
end

-- Settings ------------------------------------------------------------------------------------------
local function check_ip_clear(list, errs)
  local out = {}
  if not is_array(list) then errs[#errs + 1] = "ip_clear must be an array"; return out end
  if #list > M.MAX_IP_CLEAR then errs[#errs + 1] = "ip_clear has more than " .. M.MAX_IP_CLEAR .. " entries"; return out end
  for i = 1, #list do
    local e = list[i]
    local bad = not is_object(e)
    if not bad then
      for k in pairs(e) do if k ~= "ip" and k ~= "at" then bad = true end end
      bad = bad or not reputation.parse_addr(e.ip) or not int_in(e.at, 0, M.MAX_SERIAL)
    end
    if bad then errs[#errs + 1] = "ip_clear[" .. i .. "] must be {ip, at}"
    else out[#out + 1] = { ip = e.ip, at = e.at } end
  end
  return out
end

function M.validate_settings(s)
  local errs = {}
  if not is_object(s) then return nil, { "settings must be an object" } end
  for k in pairs(s) do
    if not M.SETTINGS_FIELDS[k] then errs[#errs + 1] = "unknown settings field" end
  end
  local out = { under_attack = false, tarpit = true, ip_allow = {}, ip_clear = {}, global_ratelimit = nil,
                payload_ttl = M.PAYLOAD_TTL_DEFAULT }
  for _, k in ipairs({ "under_attack", "tarpit" }) do
    local v = s[k]
    if not is_null(v) then
      if type(v) == "boolean" then out[k] = v else errs[#errs + 1] = k .. " must be a boolean" end
    end
  end
  if not is_null(s.ip_allow) then
    if not is_array(s.ip_allow) then errs[#errs + 1] = "ip_allow must be an array"
    else
      for _, e in ipairs(apps.allowlist_errors(s.ip_allow, "settings.ip_allow")) do errs[#errs + 1] = e end
      for i = 1, #s.ip_allow do out.ip_allow[i] = s.ip_allow[i] end
    end
  end
  if not is_null(s.ip_clear) then out.ip_clear = check_ip_clear(s.ip_clear, errs) end
  local g = s.global_ratelimit
  if not is_null(g) then
    local bad = not is_object(g)
    if not bad then
      for k in pairs(g) do if k ~= "limit" and k ~= "window" then bad = true end end
      bad = bad or not int_in(g.limit, 1, M.GLOBAL_RL_MAX_LIMIT) or not int_in(g.window, 1, M.GLOBAL_RL_MAX_WINDOW)
    end
    if bad then errs[#errs + 1] = "global_ratelimit must be null or {limit, window} positive integers"
    else out.global_ratelimit = { limit = g.limit, window = g.window } end
  end
  if not is_null(s.payload_ttl) then
    if int_in(s.payload_ttl, M.PAYLOAD_TTL_MIN, M.PAYLOAD_TTL_MAX) then out.payload_ttl = s.payload_ttl
    else errs[#errs + 1] = "payload_ttl must be an integer in " .. M.PAYLOAD_TTL_MIN .. ".." .. M.PAYLOAD_TTL_MAX end
  end
  if #errs > 0 then return nil, errs end
  out.ip_allow_compiled = reputation.compile_allowlist(out.ip_allow)
  return out
end

-- Rules ---------------------------------------------------------------------------------------------
local function is_compiled_ruleset(rs)
  return type(rs) == "table" and rs.schema == nil and type(rs.rules) == "table" and type(rs.thresholds) == "table"
    and type(rs.category_caps) == "table"
end

local function regexes_ok(compiled, regex_check)
  if regex_check == nil then return true end
  if type(regex_check) ~= "function" then return false end
  for _, r in ipairs(compiled.rules) do
    if r.operator == "regex" then
      local ok, good = pcall(regex_check, r.value)
      if not ok or not good then return false end
    end
  end
  return true
end

-- Snapshot ------------------------------------------------------------------------------------------
local function default_verify(pub, msg, sig) return ed25519.verify(pub, msg, sig) end

function M.parse(envelope, opts)
  if type(opts) ~= "table" or type(opts.now) ~= "number" or opts.now ~= opts.now or type(opts.keys) ~= "table"
      or (opts.last_serial ~= nil and type(opts.last_serial) ~= "number")
      or (opts.min_serial ~= nil and type(opts.min_serial) ~= "number")
      or (opts.verify ~= nil and type(opts.verify) ~= "function") then
    return nil, "opts_invalid"
  end
  if type(envelope) ~= "string" or envelope == "" then return nil, "envelope_missing" end
  if #envelope > M.MAX_ENVELOPE then return nil, "envelope_too_large" end
  local env = json.decode(envelope)
  if not is_object(env) then return nil, "envelope_json" end
  for k in pairs(env) do
    if not M.ENVELOPE_FIELDS[k] then return nil, "envelope_fields" end
  end
  if type(env.snapshot_b64) ~= "string" or type(env.sig_b64) ~= "string" or not valid_key_id(env.key_id) then
    return nil, "envelope_fields"
  end
  if env.v ~= M.ENVELOPE_VERSION then return nil, "envelope_version" end
  local pub = opts.keys[env.key_id]
  if type(pub) ~= "string" or #pub ~= 32 then return nil, "unknown_key" end

  local bytes = M.base64_decode(env.snapshot_b64)
  if not bytes or bytes == "" then return nil, "snapshot_b64" end
  if #bytes > M.MAX_SNAPSHOT then return nil, "snapshot_too_large" end
  local sig = M.base64_decode(env.sig_b64)
  if not sig or #sig ~= 64 then return nil, "sig_b64" end

  local verify = opts.verify
  if verify == nil then
    if not ed25519.available() then return nil, "verifier_unavailable" end
    verify = default_verify
  end
  local called, good = pcall(verify, pub, bytes, sig)
  if not called or good ~= true then return nil, "bad_signature" end

  -- Signed bytes only from here on.
  local snap = json.decode(bytes)
  if not is_object(snap) then return nil, "snapshot_json" end
  for k in pairs(snap) do
    if not M.SNAPSHOT_FIELDS[k] then return nil, "snapshot_fields" end
  end
  for k in pairs(M.SNAPSHOT_FIELDS) do
    if snap[k] == nil then return nil, "snapshot_fields" end    -- every field present; rules may be null
  end
  if snap.key_id ~= env.key_id then return nil, "key_id_mismatch" end
  local serial = snap.serial
  if not int_in(serial, 0, M.MAX_SERIAL) then return nil, "serial_invalid" end
  if opts.last_serial ~= nil and serial <= opts.last_serial then return nil, "serial_replayed" end
  if serial < (opts.min_serial or 0) then return nil, "serial_below_min" end
  local issued, expires, now = snap.issued_at, snap.expires_at, opts.now
  if not int_in(issued, 0, M.MAX_SERIAL) or not int_in(expires, 0, M.MAX_SERIAL) then return nil, "times_invalid" end
  if issued > now + M.MAX_FUTURE_SKEW then return nil, "issued_in_future" end
  if expires <= now then return nil, "expired" end
  if expires <= issued or expires - issued > M.MAX_VALIDITY then return nil, "validity_invalid" end

  if not is_object(snap.apps) then return nil, "apps_invalid" end
  local compiled_apps = apps.compile(snap.apps, opts.plane)
  if not compiled_apps then return nil, "apps_invalid" end
  -- ADR-018: a snapshot without a single management app would leave the management gateway with no
  -- route for the panel that publishes the fix; the gateway keeps its current config instead.
  if opts.plane == "management" and #compiled_apps.apps == 0 then return nil, "plane_empty" end

  local ruleset, from_image
  if is_null(snap.rules) then
    if not is_compiled_ruleset(opts.image_rules) then return nil, "rules_missing" end
    ruleset, from_image = opts.image_rules, true
  else
    if not is_object(snap.rules) then return nil, "rules_invalid" end
    ruleset = rules.compile(snap.rules)
    if not ruleset or not regexes_ok(ruleset, opts.regex_check) then return nil, "rules_invalid" end
    from_image = false
  end

  local settings = M.validate_settings(snap.settings)
  if not settings then return nil, "settings_invalid" end

  return { source = "snapshot", serial = serial, issued_at = issued, expires_at = expires, key_id = env.key_id,
           apps = compiled_apps, ruleset = ruleset, rules_from_image = from_image, settings = settings }
end

function M.from_image(registry, ruleset, settings, plane)
  local compiled_apps = apps.compile(registry, plane)
  if not compiled_apps then return nil, "apps_invalid" end
  local rs = ruleset
  if not is_compiled_ruleset(rs) then
    rs = rules.compile(ruleset)
    if not rs then return nil, "rules_invalid" end
  end
  local s = M.validate_settings(settings == nil and {} or settings)
  if not s then return nil, "settings_invalid" end
  return { source = "image", serial = nil, apps = compiled_apps, ruleset = rs, rules_from_image = true, settings = s }
end

return M
