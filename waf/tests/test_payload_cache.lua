local pc = require "waf.payload_cache"
local json = require "waf.json"
local T = {}

local function store()
  local d = { data = {}, ttl = {} }
  function d:get(k) return self.data[k] end
  function d:set(k, v, ttl) self.data[k] = v; self.ttl[k] = ttl; return true end
  return d
end
local VALIDATED = { id = "WAF-1001", category = "sqli", target = "args", stage = "validated" }
local EXPERIMENTAL = { id = "WAF-2001", category = "xss", target = "args", stage = "experimental" }
local function ctx(ip) return { app = "hub", client_ip = ip or "203.0.113.7", name = "q" } end
local function entry(st, id) return assert(json.decode(st.data["p:" .. id])) end
local function absent(t, s, needle, msg) t.eq(s:find(needle, 1, true), nil, (msg or "") .. ": leaked '" .. needle .. "' in " .. s) end

-- Reference vectors computed independently with Python (FNV-1a 32-bit):
--   python3 -c "h=0x811c9dc5; ..."  ->  ''=811c9dc5  'a'=e40c292c  'foobar'=bf9cf968  'union select'=91977be4
function T.unnamed_args_value_is_never_recorded(t)
  -- fail safe until core passes argument names: an args value without its key could be a password
  local st = store()
  local id, err = pc.record(st, VALIDATED, "1' or 1=1--", { app = "hub", client_ip = "203.0.113.7" }, 1)
  t.eq(id, nil); t.eq(err, nil)
  t.eq(next(st.data), nil, "nothing stored")
end

function T.fingerprint_vectors(t)
  t.eq(pc.fingerprint(""), "811c9dc5")
  t.eq(pc.fingerprint("a"), "e40c292c")
  t.eq(pc.fingerprint("foobar"), "bf9cf968")
  t.eq(pc.fingerprint("union select"), "91977be4")
  t.eq(pc.fingerprint("/etc/passwd"), "0bbdb997")
  t.eq(pc.fingerprint(nil), nil); t.eq(pc.fingerprint({}), nil)
  t.eq(#pc.fingerprint(string.rep("\255", 5000)), 8)
end

function T.fnv1a_number_matches_hex(t)
  t.eq(pc.fnv1a("a"), 0xe40c292c); t.eq(pc.fnv1a(""), 0x811c9dc5)
end

function T.base64_vectors(t)
  t.eq(pc.base64(""), ""); t.eq(pc.base64("f"), "Zg=="); t.eq(pc.base64("fo"), "Zm8=")
  t.eq(pc.base64("foo"), "Zm9v"); t.eq(pc.base64("foobar"), "Zm9vYmFy"); t.eq(pc.base64("\0\255\128"), "AP+A")
end

function T.excerpt_redacts_each_secret_shape(t)
  local cases = {
    { "password=hunter2&q=1", "hunter2" }, { "user_passwd=abc123", "abc123" }, { "pwd=s3cr3t", "s3cr3t" },
    { "client_secret=XyZ987", "XyZ987" }, { "access_token=tok_1234567", "tok_1234567" },
    { "api_key=k-998877", "k-998877" }, { "x-api-key: apikeyvalue1", "apikeyvalue1" }, { "APIKEY=Zzz111", "Zzz111" },
    { "aws_access_key=AK00112233", "AK00112233" }, { "private_key=pk0099", "pk0099" },
    { "session_string=sess777", "sess777" }, { "credential=cred555", "cred555" }, { "FERNET_KEY=fern444", "fern444" },
    { [[{"password":"hunter2","q":1}]], "hunter2" }, { [[{"Token" : "tok999"}]], "tok999" },
    { "Authorization: Bearer abc.def-ghi", "abc.def-ghi" }, { "bearer   zzzTOKENzzz", "zzzTOKENzzz" },
    { "x eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlX3Zh y", "eyJzdWIiOiIxIn0" },
    { "GET /d/AbC123_-xyz/claim", "AbC123_-xyz" }, { "../d/tok3n?x", "tok3n" },
    { "postgres://app:dbpass99@db:5432/app", "dbpass99" },
    { "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----", "MIIEow" },
    { "https://api.telegram.org/bot123456:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw/send", "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw" },
  }
  for _, c in ipairs(cases) do
    local e = pc.excerpt(c[1])
    absent(t, e, c[2], c[1]); t.ok(e:find("REDACTED", 1, true), "masked: " .. e)
  end
  -- a non-secret key=value must not swallow a secret key that follows inside its value
  absent(t, pc.excerpt("q=x:password=abc999"), "abc999", "nested key")
  absent(t, pc.excerpt("a=1;token=t0k3nv4l"), "t0k3nv4l", "after ;")
  t.eq(pc.excerpt("union select 1,2"), "union select 1,2")
  t.eq(pc.excerpt("server_tokens=off"), "server_tokens=off", "aie exception kept")
end

function T.excerpt_redacts_before_truncating(t)
  -- the secret starts inside the first 256 bytes and ends after them
  local s = string.rep("a", 240) .. "&password=" .. string.rep("S", 100)
  local e = pc.excerpt(s)
  absent(t, e, "SSS", "straddling secret")
  t.ok(#e <= 256)
end

function T.excerpt_truncates_on_utf8_boundary(t)
  -- 255 bytes that are not one alphanumeric run (runs of XMR_MIN_RUN+ are masked as [REDACTED_XMR])
  local head = string.rep("ab ", 85)
  local e = pc.excerpt(head .. "\226\130\172tail")
  t.eq(e, head)
  e = pc.excerpt(string.rep("\226\130\172", 100))
  t.eq(#e, 255); t.eq(e, string.rep("\226\130\172", 85))
  t.eq(pc.excerpt(nil), ""); t.eq(pc.excerpt(123), "123"); t.eq(pc.excerpt({}), "")
end

function T.display_escapes_controls_bidi_and_zero_width(t)
  local d = pc.display("a\0b\27c\127d\194\133e\226\128\174f\226\129\166g\226\128\139h\239\187\191i\\j")
  t.eq(d, "a\\u{0000}b\\u{001B}c\\u{007F}d\\u{0085}e\\u{202E}f\\u{2066}g\\u{200B}h\\u{FEFF}i\\\\j")
  t.eq(pc.display("caf\195\169 <b>"), "caf\195\169 <b>", "printable text and HTML stay (the panel escapes)")
  t.eq(pc.display("bad\255\192x"), "bad\\x{FF}\\x{C0}x", "invalid UTF-8 bytes are escaped")
  t.eq(pc.display("\226\128"), "\\x{E2}\\x{80}", "truncated sequence")
  t.eq(pc.display("\237\160\128"), "\\x{ED}\\x{A0}\\x{80}", "UTF-16 surrogates are not valid UTF-8")
end

function T.record_validated_stores_excerpt_b64_and_display(t)
  local st = store()
  local value = "1 union\226\128\174 select password=hunter2"
  local id, err = pc.record(st, VALIDATED, value, ctx(), 100)
  t.eq(err, nil); t.eq(id, pc.fingerprint(pc.excerpt(value)))
  local e = entry(st, id)
  t.eq(e.id, id); t.eq(e.rule, "WAF-1001"); t.eq(e.category, "sqli"); t.eq(e.target, "args"); t.eq(e.app, "hub")
  t.eq(e.stage, "validated"); t.eq(e.first, 100); t.eq(e.last, 100); t.eq(e.count, 1)
  t.eq(e.excerpt_b64, pc.base64(pc.excerpt(value))); t.ok(e.display:find("\\u{202E}", 1, true))
  t.eq(e.excerpt, nil, "raw bytes are never stored")
  absent(t, st.data["p:" .. id], "hunter2", "stored entry"); t.eq(e.ips[1], "203.0.113.7")
  t.eq(st.ttl["p:" .. id], 30 * 86400)
end

function T.record_updates_counts_and_last_seen(t)
  local st = store()
  local id = pc.record(st, VALIDATED, "union select", ctx("203.0.113.1"), 100)
  pc.record(st, VALIDATED, "union select", ctx("203.0.113.2"), 200)
  local e = entry(st, id)
  t.eq(e.count, 2); t.eq(e.first, 100); t.eq(e.last, 200); t.eq(#e.ips, 2)
end

function T.experimental_keeps_fingerprint_and_count_only(t)
  local st = store()
  local id = pc.record(st, EXPERIMENTAL, "<svg onload=x>", ctx(), 100)
  pc.record(st, EXPERIMENTAL, "<svg onload=x>", ctx("203.0.113.9"), 150)
  local e = entry(st, id)
  t.eq(e.id, id); t.eq(e.count, 2); t.eq(e.rule, "WAF-2001"); t.eq(e.stage, "experimental")
  t.eq(e.excerpt_b64, nil); t.eq(e.display, nil); t.eq(e.ips, nil)
  -- a later validated match on the same value adds the excerpt
  pc.record(st, { id = "WAF-1002", category = "xss", target = "args", stage = "validated" }, "<svg onload=x>", ctx(), 200)
  e = entry(st, id)
  t.eq(e.count, 3); t.ok(e.excerpt_b64); t.eq(e.stage, "validated"); t.eq(#e.ips, 1)
  -- missing stage is treated as experimental (data minimisation)
  local id2 = pc.record(st, { id = "WAF-3000", category = "rce", target = "args" }, "$(id)", ctx(), 1)
  t.eq(entry(st, id2).excerpt_b64, nil)
end

function T.ips_bounded_unique_most_recent(t)
  local st = store()
  local id
  for i = 1, 25 do id = pc.record(st, VALIDATED, "union select", ctx("203.0.113." .. i), i) end
  pc.record(st, VALIDATED, "union select", ctx("203.0.113.20"), 30)
  local e = entry(st, id)
  t.eq(#e.ips, 10); t.eq(e.ips[10], "203.0.113.20"); t.eq(e.ips[1], "203.0.113.16")
  local seen = {}
  for _, ip in ipairs(e.ips) do t.eq(seen[ip], nil, "unique"); seen[ip] = true end
end

function T.sensitive_targets_and_clients_never_recorded(t)
  local st = store()
  for _, target in ipairs({ "header:authorization", "header:Cookie", "header:proxy-authorization", "header:x-api-key",
                            "HEADER:AUTHORIZATION" }) do
    local id, err = pc.record(st, { id = "WAF-1001", category = "sqli", target = target, stage = "validated" },
                              "union select", ctx(), 1)
    t.eq(id, nil, target); t.eq(err, nil, target)
  end
  t.eq((pc.record(st, VALIDATED, "union select", { app = "hub", client_ip = "1.2.3.4", sensitive_header = true }, 1)), nil)
  t.eq((pc.record(st, VALIDATED, "union select", { app = "hub", client_ip = "1.2.3.4", allowlisted = true }, 1)), nil)
  t.eq(next(st.data), nil, "nothing stored")
end

function T.bad_input_is_rejected_without_throwing(t)
  local st = store()
  local id, err = pc.record(st, nil, "x", ctx(), 1); t.eq(id, nil); t.ok(err)
  id, err = pc.record(st, { id = 5, target = "args" }, "x", ctx(), 1); t.eq(id, nil); t.ok(err)
  id, err = pc.record(st, VALIDATED, "", ctx(), 1); t.eq(id, nil); t.eq(err, nil, "empty value: nothing to cache")
  id = pc.record(st, VALIDATED, "union select", { app = "hub", client_ip = string.rep("9", 500), name = "q" }, 1)
  t.ok(id); t.eq(#entry(st, id).ips, 0, "oversized client ip not stored")
  id, err = pc.record(st, VALIDATED, "union select x", nil, 1); t.eq(id, nil); t.eq(err, nil, "no ctx: no arg name, skipped")
  id = pc.record(st, VALIDATED, "union select x", { name = "q" }, 1); t.ok(id); t.eq(entry(st, id).app, "default")
end

function T.store_failures_return_err(t)
  local st = { get = function() return nil, "no memory" end, set = function() return true end }
  local id, err = pc.record(st, VALIDATED, "union select", ctx(), 1); t.eq(id, nil); t.ok(err:find("no memory", 1, true))
  st = { get = function() return nil end, set = function() return false, "no memory" end }
  id, err = pc.record(st, VALIDATED, "union select", ctx(), 1); t.eq(id, nil); t.ok(err)
  st = { get = function() error("boom") end, set = function() return true end }
  id, err = pc.record(st, VALIDATED, "union select", ctx(), 1); t.eq(id, nil); t.ok(err)
  st = store(); st.data["p:" .. pc.fingerprint("union select")] = "{corrupt"
  id = pc.record(st, VALIDATED, "union select", ctx(), 1); t.ok(id); t.eq(entry(st, id).count, 1, "corrupt entry replaced")
end

function T.hostile_megabyte_is_fast(t)
  local big = string.rep("password=" .. string.rep("x", 50) .. "&eyJ", 20000) -- ~1.2 MB
  local started = os.clock()
  local e = pc.excerpt(big)
  local id = pc.record(store(), VALIDATED, big, ctx(), 1)
  pc.fingerprint(big)
  t.ok(os.clock() - started < 0.5, "bounded work on 1 MB input")
  t.ok(#e <= 256); t.ok(id)
  absent(t, e, "xxxxx", "huge input")
end

-- Review M1: args/headers targets pass the value without its key, so the name decides.
function T.secret_named_values_never_recorded(t)
  local st = store()
  local m = { id = "WAF-1001", category = "sqli", target = "args", stage = "validated" }
  for _, name in ipairs({ "password", "user[password]", "PASSPHRASE", "pass", "api-key", "session_id", "X-Auth-Token" }) do
    local id, err = pc.record(st, m, "Tr0ub4dor' or 1=1--", { app = "hub", client_ip = "1.2.3.4", name = name }, 1)
    t.eq(id, nil, name); t.eq(err, nil, name)
  end
  t.eq(next(st.data), nil, "nothing stored")
  t.ok(pc.record(st, m, "1' or 1=1--", { app = "hub", client_ip = "1.2.3.4", name = "q" }, 1))
  t.ok(pc.record(st, m, "1' or 1=1-- x", { app = "hub", client_ip = "1.2.3.4", name = "compass" }, 1), "pass only as a whole key")
end

function T.headers_target_needs_a_safe_name(t)
  local st = store()
  local m = { id = "WAF-1401", category = "scanner", target = "headers", stage = "validated" }
  local unnamed = ctx(); unnamed.name = nil
  t.eq((pc.record(st, m, "sqlmap/1.0", unnamed, 1)), nil, "no name -> skip")
  for _, name in ipairs({ "Authorization", "cookie", "x-api-key", "Set-Cookie", "proxy-authorization", "x-auth-token" }) do
    local c = ctx(); c.name = name
    t.eq((pc.record(st, m, "sqlmap/1.0", c, 1)), nil, name)
  end
  t.eq(next(st.data), nil)
  local c = ctx(); c.name = "User-Agent"
  t.ok(pc.record(st, m, "sqlmap/1.0", c, 1))
end

-- Review M2: excerpts are usually post-lowercase.
function T.redaction_is_case_insensitive(t)
  local cases = {
    { "-----begin rsa private key-----\nmiieowibaak\n-----end rsa private key-----", "miieowibaak" },
    { "x eyjhbgcioijiuzi1nij9.eyjzdwiioiixin0.c2lnbmf0dxjl y", "eyjzdwiioiixin0" },
    { "x bearer abcdef123", "abcdef123" }, { "x BEARER abcdef123", "abcdef123" },
    { "https://api.telegram.org/bot123456:aahdqtcvch1vgwjxfseofsas0k5paldsaw/send", "aahdqtcvch1vgwjxfseofsas0k5paldsaw" },
    { "GET /D/AbC123xyz", "AbC123xyz" },
  }
  for _, c in ipairs(cases) do absent(t, pc.excerpt(c[1]), c[2], c[1]) end
end

function T.redaction_low_findings(t)
  absent(t, pc.excerpt("passphrase=correcthorse"), "correcthorse", "passphrase")
  absent(t, pc.excerpt("user=a&pass=hunter2"), "hunter2", "pass")
  absent(t, pc.excerpt("user[password]=hunter2"), "hunter2", "bracketed")
  absent(t, pc.excerpt("data[user][pass]=hunter2"), "hunter2", "nested bracketed")
  local e = pc.excerpt([[{"password":"correct horse battery","q":"x"}]])
  absent(t, e, "horse", "quoted value with spaces"); absent(t, e, "battery", "quoted value with spaces")
  t.ok(e:find('"q":"x"', 1, true), "rest kept: " .. e)
  absent(t, pc.excerpt("x 123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw y"), "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", "bare bot token")
  t.eq(pc.excerpt("compass=north&passport=x"), "compass=north&passport=x")
  t.eq(pc.excerpt("time 20261207:12"), "time 20261207:12")
end

-- XMR checkout (spec 05 section 2.3): order tokens and refund addresses never reach the cache.
function T.order_token_is_redacted_like_delivery(t)
  local cases = {
    { "GET /o/AbC123_-xyz/cancel", "GET /o/[REDACTED]/cancel" },
    { "../o/tok3n?x", "../o/[REDACTED]?x" },
    { "/O/UpperTok9", "/o/[REDACTED]" },
    { "/o/tokA/refund-address", "/o/[REDACTED]/refund-address" },
    { "/o/tokB/whatever", "/o/[REDACTED]/whatever" },
  }
  for _, c in ipairs(cases) do t.eq(pc.excerpt(c[1]), c[2], c[1]) end
end

function T.encoded_token_routes_are_redacted(t)
  -- a rule without urldecode in its transforms passes the raw (encoded) value
  local cases = {
    { "/o%2FencTokA/cancel", "encTokA" }, { "/o%2fencTokB", "encTokB" }, { "%2Fo%2FencTokC", "encTokC" },
    { "/%6F/encTokD", "encTokD" }, { "/%4f/encTokE", "encTokE" }, { "/%6F%2FencTokF", "encTokF" },
    { "/%256F%252FencTokG", "encTokG" }, { "%252F%25256F%25252FencTokH", "encTokH" },
    { "/%64/encTokI/claim", "encTokI" }, { "/d%2FencTokJ", "encTokJ" }, { "/%44/encTokK", "encTokK" },
  }
  for _, c in ipairs(cases) do
    local e = pc.excerpt(c[1])
    absent(t, e, c[2], c[1]); t.ok(e:find("[REDACTED]", 1, true), "masked: " .. e)
  end
  t.eq(pc.excerpt("/%6F/encTokL/cancel"), "/o/[REDACTED]/cancel")
end

function T.redact_token_routes_direct(t)
  t.eq(pc.redact_token_routes("a /d/x1 b /o/y2/cancel c"), "a /d/[REDACTED] b /o/[REDACTED]/cancel c")
  t.eq(pc.redact_token_routes("%2F%6f%2Fz3"), "/o/[REDACTED]")
  t.eq(pc.redact_token_routes(""), ""); t.eq(pc.redact_token_routes("no route"), "no route")
  t.eq(pc.redact_token_routes("%"), "%"); t.eq(pc.redact_token_routes("/"), "/"); t.eq(pc.redact_token_routes("/o"), "/o")
end

function T.non_token_routes_are_kept(t)
  for _, s in ipairs({ "/o", "/o/", "/ox/abc", "/oo/abc", "/order/abc", "/%6F", "/%6Fx/abc", "and/or",
                       "%2F%2F", "/%6G/abc", "%25" }) do
    t.eq(pc.excerpt(s), s, s)
  end
end

-- Synthetic, marker-carrying strings with the length of a standard (95) and an integrated (106) address.
local XMR95 = ("4Fixture" .. string.rep("XmrAddr0", 12)):sub(1, 95)
local XMR106 = ("4Fixture" .. string.rep("XmrIntg0", 13)):sub(1, 106)
function T.monero_addresses_are_redacted_by_length(t)
  t.eq(#XMR95, 95); t.eq(#XMR106, 106)
  t.eq(pc.excerpt(XMR95), "[REDACTED_XMR]")
  t.eq(pc.excerpt(XMR106), "[REDACTED_XMR]")
  t.eq(pc.excerpt(XMR95:lower()), "[REDACTED_XMR]", "after the lowercase transform")
  t.eq(pc.excerpt("address=" .. XMR95 .. "&x=<script>"), "address=[REDACTED_XMR]&x=<script>", "attack evidence kept")
  t.eq(pc.excerpt("monero:" .. XMR106 .. "?tx_amount=1"), "monero:[REDACTED_XMR]?tx_amount=1")
  t.eq(pc.excerpt(string.rep("a", 90)), "[REDACTED_XMR]", "90 is the threshold")
end

function T.alnum_runs_below_threshold_are_kept(t)
  local r89 = string.rep("b", 89)
  t.eq(pc.excerpt(r89), r89)
  t.eq(pc.excerpt(r89 .. "-" .. r89), r89 .. "-" .. r89, "runs are counted separately")
  local txhash = string.rep("0123456789abcdef", 4)
  t.eq(pc.excerpt("tx=" .. txhash), "tx=" .. txhash, "64-hex tx hash is not an address")
end

function T.refund_address_never_stored(t)
  local st = store()
  local m = { id = "WAF-2605", category = "xss", target = "body", stage = "validated" }
  local id = assert(pc.record(st, m, "csrf=x&address=" .. XMR95 .. "<script>", { app = "hub", client_ip = "203.0.113.7" }, 1))
  local raw = st.data["p:" .. id]
  absent(t, raw, XMR95:sub(2, 40), "stored entry")
  local e = entry(st, id)
  t.ok(e.display:find("[REDACTED_XMR]", 1, true)); t.ok(e.display:find("<script>", 1, true))
  local id2 = assert(pc.record(st, { id = "WAF-2608", category = "scanner", target = "uri", stage = "validated" },
                               "/o/fixture-order-Z/refund-address", { app = "hub" }, 1))
  absent(t, st.data["p:" .. id2], "fixture-order-Z", "stored uri entry")
end

function T.token_and_address_redaction_is_bounded(t)
  local started = os.clock()
  local hostile = string.rep("%25%25/%6F/", 2000) .. string.rep("z", 100000)
  local e = pc.excerpt(hostile)
  local e2 = pc.excerpt(string.rep("/o/", 5000))
  local e3 = pc.excerpt(string.rep("a b ", 5000))
  t.ok(os.clock() - started < 0.5, "bounded work")
  t.ok(#e <= 256 and #e2 <= 256 and #e3 <= 256)
end

function T.fingerprint_collision_is_not_merged(t)
  local st = store()
  local id = pc.record(st, VALIDATED, "union select", ctx(), 1)
  -- simulate a different excerpt with the same FNV-1a: tamper the stored check hash
  local raw = st.data["p:" .. id]
  st.data["p:" .. id] = raw:gsub('"h2":"%x+"', '"h2":"deadbeef"')
  local id2, err = pc.record(st, VALIDATED, "union select", ctx("203.0.113.99"), 2)
  t.eq(id2, nil); t.ok(err and err:find("collision", 1, true))
  t.eq(entry(st, id).count, 1, "existing entry untouched")
end

function T.programmer_errors_raise(t)
  t.raises(function() pc.record(nil, VALIDATED, "x", ctx(), 1) end, "store")
  t.raises(function() pc.record(store(), VALIDATED, "x", ctx(), "now") end, "now")
end

function T.export_keeps_contract_fields_only(t)
  local st = store()
  local id = assert(pc.record(st, VALIDATED, "1 union select 2", ctx(), 5))
  local e = entry(st, id)
  t.ok(type(e.h2) == "string", "h2 stays in the stored entry (collision check)")
  local x = assert(pc.export(e))
  t.eq(x.h2, nil, "h2 never leaves the gateway")
  for _, k in ipairs({ "id", "rule", "category", "target", "app", "stage", "first", "last", "count", "excerpt_b64", "display" }) do
    t.ok(x[k] ~= nil, "export keeps " .. k)
  end
  t.eq(x.ips[1], "203.0.113.7")
  local allowed = {}
  for _, k in ipairs(pc.EXPORT_FIELDS) do allowed[k] = true end
  for k in pairs(x) do t.ok(allowed[k], "unexpected exported field " .. k) end
  local s = json.encode(x)
  t.ok(not s:find('"h2"', 1, true))
  -- experimental entries export without excerpt or ips; an empty ips list stays a JSON array
  local xid = assert(pc.record(st, EXPERIMENTAL, "<script>", ctx(), 5))
  local xe = assert(pc.export(entry(st, xid)))
  t.eq(xe.excerpt_b64, nil); t.eq(xe.ips, nil); t.eq(xe.stage, "experimental")
  local empty = assert(pc.export({ id = "0123abcd", count = 1, first = 1, ips = {} }))
  t.ok(json.encode(empty):find('"ips":[]', 1, true))
end

function T.export_rejects_malformed_entries(t)
  t.eq(pc.export(nil), nil); t.eq(pc.export("x"), nil); t.eq(pc.export({}), nil)
  t.eq(pc.export({ id = "a", count = "1", first = 1 }), nil)
  local x = assert(pc.export({ id = "a", count = 1, first = 1, rule = { "nested" }, extra = "drop",
                               ips = { "1.2.3.4", 5, { "x" } } }))
  t.eq(x.rule, nil, "non-scalar field dropped"); t.eq(x.extra, nil); t.eq(#x.ips, 1)
end
return T
