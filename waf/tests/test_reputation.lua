local rep = require "waf.reputation"
local T = {}

local function store()
  local d = { data = {}, ttl = {} }
  function d:get(k) return self.data[k] end
  function d:set(k, v, ttl) self.data[k] = v; self.ttl[k] = ttl; return true end
  return d
end
local function near(t, a, b, tol, msg)
  t.ok(math.abs(a - b) <= (tol or 0.01), (msg or "values differ") .. ": expected ~" .. b .. ", got " .. tostring(a))
end

function T.key_ipv4_and_ipv6_slash64(t)
  t.eq(rep.key("203.0.113.7"), "rep:203.0.113.7")
  t.eq(rep.key("2001:db8:0:1:aaaa:bbbb:cccc:dddd"), "rep:2001:db8:0:1::/64")
  t.eq(rep.key("2001:DB8:0:1::5"), "rep:2001:db8:0:1::/64", "same /64, same key")
  t.eq(rep.key("2001:0db8:0000:0001:ffff::1"), "rep:2001:db8:0:1::/64", "leading zeros normalised")
  t.ok(rep.key("2001:db8:0:2::1") ~= rep.key("2001:db8:0:1::1"))
  local k, err = rep.key("not-an-ip"); t.eq(k, nil); t.ok(err)
  t.eq(rep.key("::ffff:203.0.113.7"), "rep:203.0.113.7", "IPv4-mapped -> IPv4")
  t.eq(rep.key("::FFFF:cb00:7107"), "rep:203.0.113.7", "hex mapped form")
  t.eq((rep.key("::")), nil, "unspecified address has no key"); t.eq((rep.key("0.0.0.0")), nil)
  t.eq((rep.key(nil)), nil); t.eq((rep.key(string.rep("1", 100))), nil); t.eq((rep.key("1.2.3.4/24")), nil)
end

function T.state_thresholds(t)
  t.eq(rep.state(0), "clean"); t.eq(rep.state(19.9), "clean"); t.eq(rep.state(20), "watch")
  t.eq(rep.state(59), "watch"); t.eq(rep.state(60), "suspicious"); t.eq(rep.state(149), "suspicious")
  t.eq(rep.state(150), "confirmed"); t.eq(rep.state(nil), "clean"); t.eq(rep.state(0 / 0), "clean")
  t.eq(rep.state(30, { thresholds = { watch = 40, suspicious = 80, confirmed = 200 } }), "clean")
end

function T.observe_adds_default_weights(t)
  local st = store()
  local r = rep.observe(st, "203.0.113.7", { "scanner" }, 1000)
  t.eq(r.score, 40); t.eq(r.state, "watch"); t.eq(r.err, nil)
  r = rep.observe(st, "203.0.113.7", { { name = "rule", weight = 25 } }, 1000)
  t.eq(r.score, 65); t.eq(r.state, "suspicious")
  t.eq(rep.get(st, "203.0.113.7", 1000).score, 65)
end

function T.experimental_and_unknown_signals_weigh_nothing(t)
  local st = store()
  local r = rep.observe(st, "203.0.113.7", { "experimental", { name = "experimental", weight = 50 },
                                             { name = "rule", weight = 50, stage = "experimental" }, "nonsense" }, 10)
  t.eq(r.score, 0); t.eq(r.state, "clean")
  t.eq(next(st.data), nil, "nothing written for a zero delta")
end

function T.decay_halves_after_one_half_life(t)
  local st = store()
  rep.observe(st, "203.0.113.7", { "scanner" }, 0)
  near(t, rep.get(st, "203.0.113.7", 1800).score, 20)
  near(t, rep.get(st, "203.0.113.7", 3600).score, 10)
  near(t, rep.get(st, "203.0.113.7", 900, { half_life = 900 }).score, 20)
  -- decay applies before the new signal is added
  local r = rep.observe(st, "203.0.113.7", { "scanner" }, 1800)
  near(t, r.score, 60)
end

function T.clock_going_backwards_does_not_grow_score(t)
  local st = store()
  rep.observe(st, "203.0.113.7", { "scanner" }, 1000)
  near(t, rep.get(st, "203.0.113.7", 10).score, 40)
end

function T.score_capped_at_1000(t)
  local st = store()
  local r = rep.observe(st, "203.0.113.7", { { name = "rule", weight = 900 }, { name = "rule", weight = 900 } }, 5)
  t.eq(r.score, 1000)
  r = rep.observe(st, "203.0.113.7", { { name = "rule", weight = 1e9 } }, 5)
  t.eq(r.score, 1000)
end

function T.single_class_caps_at_suspicious(t)
  local st = store()
  -- same-origin honeypot hit: full weight (150), but one class only -> not confirmed (threat model H3)
  local r = rep.observe(st, "203.0.113.7", { { name = "honeypot", sec_fetch_site = "same-origin" } }, 5)
  t.eq(r.score, 150); t.eq(r.state, "suspicious")
  r = rep.observe(st, "203.0.113.8", { { name = "rule", weight = 100 }, { name = "rule", weight = 100 } }, 5)
  t.eq(r.score, 200); t.eq(r.state, "suspicious")
  t.eq(rep.get(st, "203.0.113.8", 5).state, "suspicious")
end

function T.two_classes_confirm(t)
  local st = store()
  rep.observe(st, "203.0.113.7", { "honeypot" }, 5)
  local r = rep.observe(st, "203.0.113.7", { "scanner" }, 6)
  t.eq(r.state, "confirmed"); t.eq(rep.get(st, "203.0.113.7", 7).state, "confirmed")
  local raw = st.data[rep.key("203.0.113.7")]
  t.ok(raw:find("honeypot", 1, true) and raw:find("scanner", 1, true), "classes are kept in the stored value")
end

local CRED_CANARY = { name = "canary", position = "authorization" }

function T.canary_reuse_confirms_alone(t)
  local st = store()
  local r = rep.observe(st, "203.0.113.7", { CRED_CANARY }, 5)
  t.eq(r.score, 200); t.eq(r.state, "confirmed"); t.eq(rep.exportable(r), true)
  r = rep.observe(store(), "203.0.113.7", { { name = "canary", position = "body" } }, 5)
  t.eq(r.state, "confirmed")
end

-- Review M3: a canary in a URL can be planted by a third party (link previews, embeds, old browsers).
function T.canary_in_url_is_weak_and_never_forces(t)
  for _, sig in ipairs({ "canary", { name = "canary", position = "args" }, { name = "canary", position = "uri" },
                         { name = "canary", position = "nonsense" } }) do
    local r = rep.observe(store(), "203.0.113.7", { sig }, 5)
    t.eq(r.score, 40); t.eq(r.state, "watch"); t.eq(r.classes[1], "canary-url")
  end
  local st = store()
  rep.observe(st, "203.0.113.7", { "canary" }, 5)
  local r = rep.observe(st, "203.0.113.7", { "canary" }, 6)
  t.ok(r.state ~= "confirmed", "repeated url canaries stay one class")
end

function T.exportable_only_for_strong_confirmation(t)
  local st = store()
  rep.observe(st, "203.0.113.7", { "honeypot" }, 5)
  local r = rep.observe(st, "203.0.113.7", { "scanner" }, 6)
  t.eq(r.state, "confirmed"); t.eq(rep.exportable(r), true)
  r = rep.observe(store(), "203.0.113.8", { { name = "rule", weight = 300 } }, 5)
  t.eq(rep.exportable(r), false)
  t.eq(rep.exportable(nil), false); t.eq(rep.exportable("confirmed"), false)
  t.eq(rep.exportable({ state = "confirmed", classes = { "scanner" } }), false)
  t.eq(rep.exportable({ state = "suspicious", classes = { "scanner", "rule" } }), false)
  t.eq(rep.exportable({ state = "confirmed", classes = { "canary-url" } }), false)
end

function T.confirmed_lasts_for_ttl_after_last_signal(t)
  local st = store()
  rep.observe(st, "203.0.113.7", { CRED_CANARY }, 0)
  t.eq(rep.get(st, "203.0.113.7", 3599).state, "confirmed", "decayed score below 150 but within the TTL")
  t.ok(rep.get(st, "203.0.113.7", 3601).state ~= "confirmed")
  t.ok(st.ttl[rep.key("203.0.113.7")] >= 3600, "store TTL outlives the confirmed TTL")
end

function T.cross_site_honeypot_is_weak_and_classless(t)
  local st = store()
  local r = rep.observe(st, "203.0.113.7", { { name = "honeypot", sec_fetch_site = "cross-site" } }, 5)
  t.eq(r.score, 10)
  r = rep.observe(st, "203.0.113.8", { { name = "honeypot", sec_fetch_site = "same-site" } }, 5)
  t.eq(r.score, 10)
  r = rep.observe(st, "203.0.113.9", { { name = "honeypot", sec_fetch_site = "none" } }, 5)
  t.eq(r.score, 150)
  r = rep.observe(st, "203.0.113.10", { { name = "honeypot", sec_fetch_site = "Same-Origin" } }, 5)
  t.eq(r.score, 150)
  -- an embedding site cannot assemble two classes for a victim
  st = store()
  rep.observe(st, "203.0.113.7", { { name = "honeypot", sec_fetch_site = "cross-site" } }, 5)
  r = rep.observe(st, "203.0.113.7", { { name = "rule", weight = 200, sec_fetch_site = "cross-site" } }, 6)
  t.eq(r.state, "suspicious")
end

function T.cross_site_canary_does_not_confirm(t)
  local st = store()
  local r = rep.observe(st, "203.0.113.7", { { name = "canary", sec_fetch_site = "cross-site" } }, 5)
  t.eq(r.score, 10); t.eq(r.state, "clean")
  r = rep.observe(store(), "203.0.113.7", { { name = "canary", position = "authorization", sec_fetch_site = "cross-site" } }, 5)
  t.eq(r.score, 10); t.eq(r.state, "clean")
end

function T.custom_weights(t)
  local st = store()
  local r = rep.observe(st, "203.0.113.7", { "scanner" }, 5, { weights = { scanner = 7 } })
  t.eq(r.score, 7)
  r = rep.observe(st, "203.0.113.8", { CRED_CANARY }, 5, { weights = { canary = 0 } })
  t.eq(r.score, 0); t.eq(r.state, "clean", "a disabled signal does not force confirmed")
end

function T.ipv6_clients_share_their_slash64(t)
  local st = store()
  rep.observe(st, "2001:db8:0:1::1", { "scanner" }, 5)
  t.eq(rep.get(st, "2001:db8:0:1::ffff", 5).score, 40)
  t.eq(rep.get(st, "2001:db8:0:2::1", 5).score, 0)
end

function T.allowlisted_never_scored(t)
  local st = store()
  local r = rep.observe(st, "10.1.2.3", { "canary" }, 5, { allowlist = { "10.0.0.0/8" } })
  t.eq(r.score, 0); t.eq(r.state, "clean"); t.eq(r.allowlisted, true)
  t.eq(next(st.data), nil)
end

function T.allowlist_cidr_matching(t)
  t.eq(rep.allowlisted("10.1.2.3", { "10.0.0.0/8" }), true)
  t.eq(rep.allowlisted("11.0.0.1", { "10.0.0.0/8" }), false)
  t.eq(rep.allowlisted("203.0.113.7", { "203.0.113.7/32" }), true)
  t.eq(rep.allowlisted("203.0.113.8", { "203.0.113.7/32" }), false)
  t.eq(rep.allowlisted("203.0.113.8", { "203.0.113.7" }), false)
  t.eq(rep.allowlisted("1.2.3.4", { "0.0.0.0/0" }), true)
  t.eq(rep.allowlisted("10.255.255.255", { "10.0.0.0/8" }), true)
  t.eq(rep.allowlisted("10.1.2.3", { "10.0.0.0/33" }), false, "malformed CIDR never matches")
  t.eq(rep.allowlisted("10.1.2.3", { "10.0.0/8", "garbage", 5 }), false)
  t.eq(rep.allowlisted("10.1.2.3", nil), false)
  t.eq(rep.allowlisted(nil, { "10.0.0.0/8" }), false)
  t.eq(rep.allowlisted("10.1.2.3x", { "10.0.0.0/8" }), false)
end

function T.allowlist_ipv6(t)
  t.eq(rep.allowlisted("2001:db8::1", { "2001:0db8:0:0:0:0:0:1" }), true, "literal compared after parsing")
  t.eq(rep.allowlisted("2001:db8:1:2::5", { "2001:db8:1::/48" }), true)
  t.eq(rep.allowlisted("2001:db8:2::5", { "2001:db8:1::/48" }), false)
  t.eq(rep.allowlisted("2001:db8:1:ff00::5", { "2001:db8:1:ff00::/56" }), true)
  t.eq(rep.allowlisted("2001:db8:1:fe00::5", { "2001:db8:1:ff00::/57" }), false)
  t.eq(rep.allowlisted("::1", { "::1" }), true)
  t.eq(rep.allowlisted("10.0.0.1", { "::/0" }), false, "families never cross-match")
  t.eq(rep.allowlisted("::ffff:10.1.2.3", { "10.0.0.0/8" }), true, "mapped form matches the IPv4 entry")
  t.eq(rep.allowlisted("10.1.2.3", { "::ffff:10.0.0.0/104" }), true, "mapped CIDR is an IPv4 /8")
end

function T.compiled_allowlist(t)
  local c, errs = rep.compile_allowlist({ "10.0.0.0/8", "bad", "2001:db8::/32" })
  t.eq(#errs, 1)
  t.eq(rep.allowlisted("10.9.9.9", c), true); t.eq(rep.allowlisted("2001:db8::7", c), true)
  t.eq(rep.allowlisted("11.9.9.9", c), false)
end

function T.parse_cidr(t)
  local c = rep.parse_cidr("10.66.0.0/24"); t.eq(c.v, 4); t.eq(c.prefix, 24)
  c = rep.parse_cidr("2001:db8::/48"); t.eq(c.v, 6); t.eq(c.prefix, 48)
  t.eq(rep.parse_cidr("1.2.3.4").prefix, 32); t.eq(rep.parse_cidr("::").prefix, 128)
  for _, bad in ipairs({ "1.2.3.4/", "1.2.3.4/-1", "1:2:3:4:5:6:7:8:9", "1::2::3", "::g", "1.2.3.4.5", "12345::" }) do
    t.eq(rep.parse_cidr(bad), nil, bad)
  end
  t.ok(rep.parse_cidr("::ffff:1.2.3.4"))
  t.ok(rep.parse_cidr("1:2:3:4:5:6:7:8"))
end

function T.store_get_failure_fails_open(t)
  local st = { get = function() return nil, "no memory" end, set = function() error("must not write") end }
  local r = rep.get(st, "203.0.113.7", 5)
  t.eq(r.score, 0); t.eq(r.state, "clean"); t.ok(r.err and r.err:find("no memory", 1, true))
  r = rep.observe(st, "203.0.113.7", { "canary" }, 5)
  t.eq(r.state, "clean"); t.ok(r.err)
end

function T.store_throwing_or_set_failing_fails_open(t)
  local st = { get = function() error("boom") end, set = function() return true end }
  local r = rep.get(st, "203.0.113.7", 5); t.eq(r.state, "clean"); t.ok(r.err)
  st = store(); st.set = function() return false, "no memory" end
  r = rep.observe(st, "203.0.113.7", { "canary" }, 5)
  t.eq(r.state, "clean"); t.ok(r.err and r.err:find("no memory", 1, true))
end

function T.corrupt_stored_values_are_clean(t)
  for _, raw in ipairs({ "garbage", "12:", ":12", "1e400:5", "-5:5", "5:5:5:5:5", "abc:def", 42, { 1 }, "" }) do
    local st = store(); st.data[rep.key("203.0.113.7")] = raw
    local r = rep.get(st, "203.0.113.7", 10)
    t.eq(r.state, "clean", tostring(raw)); t.eq(r.score, 0, tostring(raw))
  end
  -- legacy "score:ts" is accepted; bogus class names are dropped
  local st = store(); st.data[rep.key("203.0.113.7")] = "80.5:10"
  t.eq(rep.get(st, "203.0.113.7", 10).score, 80.5)
  st.data[rep.key("203.0.113.7")] = "200:10:0:scanner,<x>,scanner"
  t.eq(rep.get(st, "203.0.113.7", 10).state, "suspicious", "one real class only")
end

function T.invalid_ip_is_clean_with_err(t)
  local r = rep.observe(store(), "999.1.1.1", { "canary" }, 5)
  t.eq(r.state, "clean"); t.ok(r.err)
  r = rep.get(store(), nil, 5); t.eq(r.state, "clean"); t.ok(r.err)
end

function T.signal_list_is_bounded_and_tolerant(t)
  local many = {}
  for i = 1, 500 do many[i] = { name = "rule", weight = 1 } end
  local r = rep.observe(store(), "203.0.113.7", many, 5)
  t.eq(r.score, rep.MAX_SIGNALS)
  r = rep.observe(store(), "203.0.113.7", "scanner", 5); t.eq(r.score, 0)
  r = rep.observe(store(), "203.0.113.7", { 5, true, { weight = 10 } }, 5); t.eq(r.score, 0)
end

function T.bad_cfg_never_raises(t)
  local st = store()
  for _, cfg in ipairs({ 42, "x", true, { half_life = "x", confirmed_ttl = -1, ttl = 0 / 0, weights = 5,
                         thresholds = { confirmed = "high", watch = {} }, allowlist = "10.0.0.0/8" } }) do
    local r = rep.observe(st, "203.0.113.7", { "scanner" }, 5, cfg)
    t.ok(r.err, "bad cfg reported"); t.ok(r.score > 0, "defaults used")
    r = rep.get(st, "203.0.113.7", 5, cfg); t.ok(r.err); t.ok(r.score > 0)
  end
  t.eq(rep.state(30, { thresholds = { watch = "x" } }), "watch", "non-number threshold falls back")
  t.eq(rep.state(30, 7), "watch")
end

function T.programmer_errors_raise(t)
  t.raises(function() rep.get(nil, "1.2.3.4", 5) end, "store")
  t.raises(function() rep.get(store(), "1.2.3.4", "now") end, "now")
end

return T
