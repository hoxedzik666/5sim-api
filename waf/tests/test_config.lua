-- waf.config: signed snapshot parsing (contract section 5), settings, key files, strict base64.
-- Most cases use a deterministic fake verifier so they run under Lua 5.1 too; the real Ed25519 path is
-- covered by an envelope signed (offline, Python `cryptography`) with the public RFC 8032 TEST 1 key.
local config = require "waf.config"
local ed = require "waf.ed25519"
local json = require "waf.json"
local pc = require "waf.payload_cache"
local rules = require "waf.rules"
local T = {}

local NOW = 1765100000
local PUB = string.rep("K", 32)
local function fake_sig(msg) return string.sub(string.rep(pc.fingerprint(msg) .. pc.check_hash(msg), 4), 1, 64) end
local function fake_verify(pub, msg, sig) return pub == PUB and sig == fake_sig(msg) end

local IMAGE_RULES = assert(rules.compile({ schema = 1, version = "image-1", thresholds = { challenge = 10, block = 20 },
  rules = { { id = "WAF-0001", version = 1, stage = "validated", category = "sqli", description = "image rule test",
              targets = { "args" }, operator = "contains", value = "union select", score = 20 } } }))

local function registry()
  return { schema = 1, version = "t1", apps = { { id = "hub", hosts = { "shop.example.com" }, upstream = "hub_shop",
           mode = "deceive", never_deceive = { "/d/" }, deny_paths = { "/admin" }, limits = { rps = 20 } } } }
end
local function snapshot(over)
  local s = { serial = 5, issued_at = NOW - 60, expires_at = NOW - 60 + 72 * 3600, key_id = "k2026a",
              apps = registry(), rules = json.null, settings = {} }
  for k, v in pairs(over or {}) do
    if v == "__nil" then s[k] = nil else s[k] = v end
  end
  return s
end
local function envelope(snap_bytes, over)
  local e = { v = 1, key_id = "k2026a", snapshot_b64 = pc.base64(snap_bytes), sig_b64 = pc.base64(fake_sig(snap_bytes)) }
  for k, v in pairs(over or {}) do
    if v == "__nil" then e[k] = nil else e[k] = v end
  end
  return json.encode(e)
end
local function opts(over)
  local o = { keys = { k2026a = PUB }, verify = fake_verify, now = NOW, image_rules = IMAGE_RULES }
  for k, v in pairs(over or {}) do
    if v == "__nil" then o[k] = nil else o[k] = v end
  end
  return o
end
local function parse_snap(snap_over, opts_over, env_over)
  return config.parse(envelope(json.encode(snapshot(snap_over)), env_over), opts(opts_over))
end
local function rejects(t, reason, cfg, got)
  t.eq(cfg, nil, "expected rejection " .. reason)
  t.eq(got, reason)
end

-- happy path -------------------------------------------------------------------------------------------
function T.valid_snapshot_is_accepted_with_defaults(t)
  local cfg, reason = parse_snap()
  t.ok(cfg, "rejected: " .. tostring(reason))
  t.eq(cfg.source, "snapshot"); t.eq(cfg.serial, 5); t.eq(cfg.key_id, "k2026a")
  t.eq(cfg.rules_from_image, true); t.eq(cfg.ruleset, IMAGE_RULES)
  t.eq(cfg.apps.by_id.hub.upstream, "hub_shop")
  local s = cfg.settings
  t.eq(s.under_attack, false); t.eq(s.tarpit, true); t.eq(s.payload_ttl, 604800); t.eq(s.global_ratelimit, nil)
  t.eq(#s.ip_allow, 0); t.eq(#s.ip_clear, 0); t.ok(s.ip_allow_compiled._compiled)
end

function T.snapshot_rules_object_is_compiled(t)
  local rs = { schema = 1, version = "snap-7", thresholds = { challenge = 5, block = 10 },
               rules = { { id = "WAF-0002", version = 1, stage = "experimental", category = "xss",
                           description = "snapshot rule test", targets = { "args" }, operator = "contains",
                           value = "<script", score = 5 } } }
  local cfg = assert(parse_snap({ rules = rs }))
  t.eq(cfg.rules_from_image, false); t.eq(cfg.ruleset.version, "snap-7"); t.eq(cfg.ruleset.rules[1].id, "WAF-0002")
end

function T.real_ed25519_signature_is_verified(t)
  if not ed.available() then t.skip("ed25519 unavailable: " .. tostring(select(2, ed.available()))) end
  local pub = assert(config.parse_key("11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo=\n"))
  local env = '{"v":1,"key_id":"rfc8032-test1","snapshot_b64":"eyJhcHBzIjp7ImFwcHMiOlt7ImRlbnlfcGF0aHMiOlsiL2FkbWluIl0sImhvc3RzIjpbInNob3AuZXhhbXBsZS5jb20iXSwiaWQiOiJodWIiLCJsaW1pdHMiOnsicnBzIjoyMH0sIm1vZGUiOiJkZWNlaXZlIiwibmV2ZXJfZGVjZWl2ZSI6WyIvZC8iXSwidXBzdHJlYW0iOiJodWJfc2hvcCJ9XSwic2NoZW1hIjoxLCJ2ZXJzaW9uIjoidDEifSwiZXhwaXJlc19hdCI6MTc2NTM0OTIwMCwiaXNzdWVkX2F0IjoxNzY1MDkwMDAwLCJrZXlfaWQiOiJyZmM4MDMyLXRlc3QxIiwicnVsZXMiOm51bGwsInNlcmlhbCI6NSwic2V0dGluZ3MiOnsicGF5bG9hZF90dGwiOjg2NDAwLCJ1bmRlcl9hdHRhY2siOmZhbHNlfX0=","sig_b64":"Ygvz7aVGgMcxMPtEXofMacNNjCZmsCtIVghXf7flw09LCQ141pZJtGGDPFhBGIutZs8kyGu+/f8JmcTlOw1uDQ=="}'
  local o = { keys = { ["rfc8032-test1"] = pub }, now = 1765100000, image_rules = IMAGE_RULES }
  local cfg, reason = config.parse(env, o)
  t.ok(cfg, "real signature rejected: " .. tostring(reason))
  t.eq(cfg.serial, 5); t.eq(cfg.settings.payload_ttl, 86400)
  -- one flipped base64 character in the snapshot (still valid base64) -> bad_signature
  local tampered = env:gsub('"snapshot_b64":"eyJh', '"snapshot_b64":"eyJi', 1)
  rejects(t, "bad_signature", config.parse(tampered, o))
  local wrong_key = { keys = { ["rfc8032-test1"] = string.rep("\1", 32) }, now = 1765100000, image_rules = IMAGE_RULES }
  rejects(t, "bad_signature", config.parse(env, wrong_key))
end

function T.default_verifier_is_ed25519_or_reported_unavailable(t)
  -- without opts.verify the real verifier runs: a fake signature fails, or the verifier is missing
  local expected = ed.available() and "bad_signature" or "verifier_unavailable"
  rejects(t, expected, parse_snap(nil, { verify = "__nil" }))
end

-- envelope ---------------------------------------------------------------------------------------------
function T.envelope_hostile_inputs(t)
  rejects(t, "envelope_missing", config.parse(nil, opts()))
  rejects(t, "envelope_missing", config.parse("", opts()))
  rejects(t, "envelope_too_large", config.parse(string.rep(" ", config.MAX_ENVELOPE + 1), opts()))
  rejects(t, "envelope_json", config.parse("{", opts()))
  rejects(t, "envelope_json", config.parse("null", opts()))
  rejects(t, "envelope_json", config.parse("[1,2]", opts()))
  rejects(t, "envelope_json", config.parse('"x"', opts()))
  rejects(t, "envelope_fields", config.parse("{}", opts()))
  local bytes = json.encode(snapshot())
  rejects(t, "envelope_fields", config.parse(envelope(bytes, { extra = 1 }), opts()))
  rejects(t, "envelope_fields", config.parse(envelope(bytes, { sig_b64 = "__nil" }), opts()))
  rejects(t, "envelope_fields", config.parse(envelope(bytes, { key_id = "../etc/passwd" }), opts()))
  rejects(t, "envelope_fields", config.parse(envelope(bytes, { key_id = 7 }), opts()))
  rejects(t, "envelope_version", config.parse(envelope(bytes, { v = 2 }), opts()))
  rejects(t, "envelope_version", config.parse(envelope(bytes, { v = "1" }), opts()))
end

function T.wrong_key_id_is_unknown_key(t)
  rejects(t, "unknown_key", parse_snap(nil, nil, { key_id = "k2025z" }))
  rejects(t, "unknown_key", parse_snap(nil, { keys = { k2026a = "short" } }))
end

function T.bad_base64_is_rejected_before_verification(t)
  local called = false
  local spy = function() called = true; return true end
  local bytes = json.encode(snapshot())
  for _, bad in ipairs({ "@@@@", "abc", "ab=c", "a===", "YQ=", "YR==", "Y Q==", "YQ==YQ==" }) do
    rejects(t, "snapshot_b64", config.parse(envelope(bytes, { snapshot_b64 = bad }), opts({ verify = spy })))
  end
  rejects(t, "snapshot_b64", config.parse(envelope(bytes, { snapshot_b64 = "" }), opts({ verify = spy })))
  rejects(t, "sig_b64", config.parse(envelope(bytes, { sig_b64 = "!!!!" }), opts({ verify = spy })))
  rejects(t, "sig_b64", config.parse(envelope(bytes, { sig_b64 = pc.base64(string.rep("s", 63)) }), opts({ verify = spy })))
  t.eq(called, false, "verify must not run on undecodable input")
end

function T.oversized_snapshot_rejected(t)
  local big = string.rep("a", config.MAX_SNAPSHOT + 3)
  rejects(t, "snapshot_too_large", config.parse(envelope(big), opts()))
end

function T.tampered_byte_fails_signature_before_json(t)
  local bytes = json.encode(snapshot())
  local env = json.decode(envelope(bytes))
  local tampered = bytes:gsub('"serial":5', '"serial":9', 1)
  env.snapshot_b64 = pc.base64(tampered)
  rejects(t, "bad_signature", config.parse(json.encode(env), opts()))
  -- garbage bytes with a bad signature: reason is the signature, not the JSON (verify first)
  rejects(t, "bad_signature", config.parse(json.encode({ v = 1, key_id = "k2026a", snapshot_b64 = pc.base64("{not json"),
    sig_b64 = pc.base64(string.rep("x", 64)) }), opts()))
  -- a raising verifier is a bad signature, never an exception
  rejects(t, "bad_signature", parse_snap(nil, { verify = function() error("boom") end }))
  rejects(t, "bad_signature", parse_snap(nil, { verify = function() return 1 end }))
end

function T.signed_garbage_is_snapshot_json(t)
  rejects(t, "snapshot_json", config.parse(envelope("{not json"), opts()))
  rejects(t, "snapshot_json", config.parse(envelope("[1]"), opts()))
  rejects(t, "snapshot_json", config.parse(envelope("null"), opts()))
end

-- snapshot fields ----------------------------------------------------------------------------------------
function T.unknown_or_missing_top_level_fields(t)
  rejects(t, "snapshot_fields", parse_snap({ debug = true }))
  rejects(t, "snapshot_fields", parse_snap({ settings = "__nil" }))
  rejects(t, "snapshot_fields", parse_snap({ rules = "__nil" }))
  rejects(t, "key_id_mismatch", parse_snap({ key_id = "other" }))
end

function T.serial_rules(t)
  rejects(t, "serial_replayed", parse_snap(nil, { last_serial = 5 }))
  rejects(t, "serial_replayed", parse_snap(nil, { last_serial = 6 }))
  t.ok(parse_snap(nil, { last_serial = 4 }))
  rejects(t, "serial_below_min", parse_snap(nil, { min_serial = 6 }))
  t.ok(parse_snap(nil, { min_serial = 5 }))
  for _, bad in ipairs({ -1, 1.5, "5", 2 ^ 60, json.null }) do rejects(t, "serial_invalid", parse_snap({ serial = bad })) end
end

function T.time_rules(t)
  rejects(t, "issued_in_future", parse_snap({ issued_at = NOW + 301, expires_at = NOW + 3600 }))
  t.ok(parse_snap({ issued_at = NOW + 300, expires_at = NOW + 3600 }))
  rejects(t, "expired", parse_snap({ issued_at = NOW - 72 * 3600, expires_at = NOW }))
  t.ok(parse_snap({ issued_at = NOW - 3600, expires_at = NOW + 1 }))
  rejects(t, "validity_invalid", parse_snap({ issued_at = NOW - 10, expires_at = NOW - 10 + 72 * 3600 + 1 }))
  rejects(t, "validity_invalid", parse_snap({ issued_at = NOW + 100, expires_at = NOW + 50 }))
  rejects(t, "times_invalid", parse_snap({ issued_at = "now" }))
  rejects(t, "times_invalid", parse_snap({ expires_at = 1.5 }))
end

function T.apps_and_rules_are_validated(t)
  local reg = registry(); reg.apps[1].deny_path = { "/admin" }
  rejects(t, "apps_invalid", parse_snap({ apps = reg }))
  rejects(t, "apps_invalid", parse_snap({ apps = json.null }))
  rejects(t, "apps_invalid", parse_snap({ apps = { 1, 2 } }))
  rejects(t, "rules_invalid", parse_snap({ rules = { schema = 1, version = "x" } }))
  rejects(t, "rules_invalid", parse_snap({ rules = "none" }))
  rejects(t, "rules_missing", parse_snap(nil, { image_rules = "__nil" }))
  local rx = { schema = 1, version = "rx", thresholds = { challenge = 5, block = 10 },
               rules = { { id = "WAF-0003", version = 1, stage = "experimental", category = "xss",
                           description = "regex rule test", targets = { "args" }, operator = "regex", value = "(bad", score = 5 } } }
  rejects(t, "rules_invalid", parse_snap({ rules = rx }, { regex_check = function(p) return p ~= "(bad" end }))
  t.ok(parse_snap({ rules = rx }, { regex_check = function() return true end }))
end

function T.opts_are_checked(t)
  rejects(t, "opts_invalid", config.parse("{}", nil))
  rejects(t, "opts_invalid", config.parse("{}", { keys = {} }))
  rejects(t, "opts_invalid", config.parse("{}", { keys = {}, now = 0 / 0 }))
  rejects(t, "opts_invalid", config.parse("{}", { keys = {}, now = 1, last_serial = "3" }))
  rejects(t, "opts_invalid", config.parse("{}", { keys = {}, now = 1, verify = "yes" }))
end

function T.reasons_are_fixed_strings_never_content(t)
  local seen = {}
  for _, r in ipairs(config.REASONS) do seen[r] = true end
  local secret = "SECRET-CANARY-VALUE"
  local cases = {
    { config.parse(secret, opts()) },
    { config.parse(envelope(secret), opts()) },
    { parse_snap({ settings = { [secret] = 1 } }) },
    { parse_snap({ key_id = secret }) },
  }
  for i, c in ipairs(cases) do
    t.eq(c[1], nil); t.ok(seen[c[2]], "case " .. i .. " reason not in REASONS: " .. tostring(c[2]))
    t.ok(not tostring(c[2]):find("SECRET", 1, true))
  end
end

-- settings -------------------------------------------------------------------------------------------------
function T.settings_values_and_unknown_fields(t)
  local s = assert(config.validate_settings({ under_attack = true, tarpit = false, payload_ttl = 3600,
    global_ratelimit = { limit = 300, window = 60 }, ip_allow = { "203.0.113.0/24" },
    ip_clear = { { ip = "198.51.100.7", at = 1765000000 } } }))
  t.eq(s.under_attack, true); t.eq(s.tarpit, false); t.eq(s.payload_ttl, 3600); t.eq(s.global_ratelimit.limit, 300)
  t.eq(s.ip_allow[1], "203.0.113.0/24"); t.eq(s.ip_clear[1].ip, "198.51.100.7")
  t.ok(assert(config.validate_settings({ global_ratelimit = json.null, payload_ttl = json.null })))
  rejects(t, "settings_invalid", parse_snap({ settings = { under_atack = true } }))
  rejects(t, "settings_invalid", parse_snap({ settings = { under_attack = "yes" } }))
  rejects(t, "settings_invalid", parse_snap({ settings = { tarpit = 1 } }))
  rejects(t, "settings_invalid", parse_snap({ settings = { 1, 2 } }))
  rejects(t, "settings_invalid", parse_snap({ settings = json.null }))
end

function T.payload_ttl_bounds(t)
  t.eq((config.validate_settings({ payload_ttl = 3599 })), nil)
  t.eq((config.validate_settings({ payload_ttl = 2592001 })), nil)
  t.eq((config.validate_settings({ payload_ttl = 4000.5 })), nil)
  t.eq(assert(config.validate_settings({ payload_ttl = 2592000 })).payload_ttl, 2592000)
end

function T.ip_allow_floors_match_app_allowlist(t)
  for _, bad in ipairs({ "10.0.0.0/8", "10.66.0.5", "192.168.1.0/24", "203.0.0.0/16", "2001:db8::/32", "fc00::1",
                         "::1", "127.0.0.1", "not-an-ip", "100.64.0.1" }) do
    t.eq((config.validate_settings({ ip_allow = { bad } })), nil, "ip_allow " .. bad .. " must be rejected")
  end
  t.eq((config.validate_settings({ ip_allow = "203.0.113.0/24" })), nil)
  t.eq((config.validate_settings({ ip_allow = { cidr = "203.0.113.0/24" } })), nil)
  local s = assert(config.validate_settings({ ip_allow = { "203.0.113.0/24", "2001:db8:1::/48" } }))
  t.eq(#s.ip_allow_compiled, 2)
end

function T.ip_clear_and_global_ratelimit_shapes(t)
  for _, bad in ipairs({ { { ip = "1.2.3.4" } }, { { ip = "nope", at = 1 } }, { { ip = "1.2.3.4", at = -1 } },
                         { { ip = "1.2.3.4", at = 1, extra = 1 } }, { "1.2.3.4" }, { ip = "1.2.3.4", at = 1 } }) do
    t.eq((config.validate_settings({ ip_clear = bad })), nil)
  end
  local many = {}
  for i = 1, config.MAX_IP_CLEAR + 1 do many[i] = { ip = "198.51.100.1", at = i } end
  t.eq((config.validate_settings({ ip_clear = many })), nil, "too many ip_clear entries")
  for _, bad in ipairs({ { limit = 0, window = 60 }, { limit = 10 }, { limit = 10, window = 86401 },
                         { limit = 10, window = 60, burst = 1 }, "300/60" }) do
    t.eq((config.validate_settings({ global_ratelimit = bad })), nil)
  end
end

-- keys, base64, from_image --------------------------------------------------------------------------------
function T.base64_decode_strict(t)
  t.eq(config.base64_decode(""), "")
  t.eq(config.base64_decode("YQ=="), "a"); t.eq(config.base64_decode("YWI="), "ab"); t.eq(config.base64_decode("YWJj"), "abc")
  t.eq(config.base64_decode(pc.base64("\0\1\2\253\254\255")), "\0\1\2\253\254\255")
  local all = {}
  for i = 0, 255 do all[#all + 1] = string.char(i) end
  all = table.concat(all)
  t.eq(config.base64_decode(pc.base64(all)), all)
  for _, bad in ipairs({ "Y", "YQ", "YQ=", "Y===", "YQ=a", "=YQ=", "YR==", "YWJ=", "YW\nJj", "YW-j", "YW_j", "YWJj====" }) do
    local v, err = config.base64_decode(bad)
    t.eq(v, nil, "base64 '" .. bad .. "' must be rejected"); t.ok(err)
  end
  t.eq((config.base64_decode(42)), nil)
end

function T.key_file_format(t)
  local b64 = pc.base64(string.rep("\7", 32))
  t.eq(config.parse_key(b64), string.rep("\7", 32))
  t.eq(config.parse_key(b64 .. "\n"), string.rep("\7", 32))
  t.eq(config.parse_key("  " .. b64 .. "\r\n"), string.rep("\7", 32))
  for _, bad in ipairs({ "", pc.base64(string.rep("\7", 31)), pc.base64(string.rep("\7", 33)), b64:sub(1, 43) .. "!",
                         b64 .. "\n" .. b64, string.rep("A", 300) }) do
    local v, reason = config.parse_key(bad)
    t.eq(v, nil); t.eq(reason, "key_format")
  end
  t.eq((config.parse_key(nil)), nil)
end

function T.min_serial_and_load_keys(t)
  t.eq(config.parse_min_serial("0\n"), 0); t.eq(config.parse_min_serial(" 42 "), 42)
  for _, bad in ipairs({ "", "-1", "1.5", "abc", "1e3", string.rep("9", 16) }) do
    t.eq((config.parse_min_serial(bad)), nil)
  end
  local good = pc.base64(string.rep("\9", 32))
  local keys, errs = config.load_keys({ ["k2026a.pub"] = good .. "\n", ["README.md"] = "x", min_serial = "0",
                                        ["bad.pub"] = "nope", ["..pub"] = good })
  t.eq(keys.k2026a, string.rep("\9", 32)); t.eq(keys.bad, nil)
  t.eq(#errs, 2)
end

function T.waf_keys_directory_ships_min_serial_zero_and_no_keys(t)
  local f = io.open(t.root .. "/keys/min_serial", "rb")
  t.ok(f, "waf/keys/min_serial missing")
  local text = f:read("*a"); f:close()
  t.eq(config.parse_min_serial(text), 0)
end

function T.from_image_builds_bootstrap_config(t)
  local cfg = assert(config.from_image(registry(), IMAGE_RULES))
  t.eq(cfg.source, "image"); t.eq(cfg.serial, nil); t.eq(cfg.settings.payload_ttl, 604800)
  local raw = { schema = 1, version = "raw", thresholds = { challenge = 10, block = 20 },
                rules = { { id = "WAF-0009", version = 1, stage = "experimental", category = "sqli",
                            description = "raw ruleset test", targets = { "args" }, operator = "contains",
                            value = "or 1=1", score = 5 } } }
  t.eq(assert(config.from_image(registry(), raw, { under_attack = true })).ruleset.version, "raw")
  t.eq(select(2, config.from_image({}, IMAGE_RULES)), "apps_invalid")
  t.eq(select(2, config.from_image(registry(), { schema = 1 })), "rules_invalid")
  t.eq(select(2, config.from_image(registry(), IMAGE_RULES, { nope = 1 })), "settings_invalid")
end


-- planes (ADR-018) ------------------------------------------------------------------------------------
local function two_plane_registry()
  local r = registry()
  r.apps[2] = { id = "waf-panel", hosts = { "waf.internal" }, upstream = "waf_panel", plane = "management" }
  return r
end

function T.snapshot_apps_are_filtered_by_plane(t)
  local pub = assert(parse_snap({ apps = two_plane_registry() }, { plane = "public" }))
  t.eq(#pub.apps.apps, 1); t.eq(pub.apps.by_id.hub.upstream, "hub_shop"); t.eq(pub.apps.by_id["waf-panel"], nil)
  local mg = assert(parse_snap({ apps = two_plane_registry() }, { plane = "management" }))
  t.eq(#mg.apps.apps, 1); t.eq(mg.apps.by_id["waf-panel"].plane, "management"); t.eq(mg.apps.by_id.hub, nil)
  local all = assert(parse_snap({ apps = two_plane_registry() }))
  t.eq(#all.apps.apps, 2)
  local bad = two_plane_registry(); bad.apps[2].plane = "admin"
  rejects(t, "apps_invalid", parse_snap({ apps = bad }, { plane = "public" }))
end

function T.management_snapshot_without_management_apps_is_rejected(t)
  local public_only = two_plane_registry(); table.remove(public_only.apps, 2)
  rejects(t, "plane_empty", parse_snap({ apps = public_only }, { plane = "management" }))
  -- the public plane may be empty-handed for management apps; only the management gateway refuses
  assert(parse_snap({ apps = public_only }, { plane = "public" }))
end

function T.from_image_filters_by_plane(t)
  local cfg = assert(config.from_image(two_plane_registry(), IMAGE_RULES, nil, "management"))
  t.eq(#cfg.apps.apps, 1); t.eq(cfg.apps.apps[1].id, "waf-panel")
  t.eq(select(2, config.from_image(two_plane_registry(), IMAGE_RULES, nil, "admin")), "apps_invalid")
end

return T
