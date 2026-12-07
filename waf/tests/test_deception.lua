local dec = require "waf.deception"
local pc = require "waf.payload_cache"
local T = {}

local function names()
  local out = {}
  for name in pairs(dec.PROFILES) do out[#out + 1] = name end
  table.sort(out)
  return out
end
local function header(resp, name)
  for k, v in pairs(resp.headers) do if k:lower() == name:lower() then return v end end
  return nil
end
local function base_profile(over)
  local p = { status = 200, content_type = "text/html", body = "<p>ok {{hex8}}</p>", tarpit = { 0, 100 } }
  for k, v in pairs(over or {}) do p[k] = v end
  return p
end
local function invalid(t, p, needle)
  local ok, errs = dec.validate_profile(p)
  t.eq(ok, false, "profile should be rejected (" .. needle .. ")")
  local found = false
  for _, e in ipairs(errs) do if e:find(needle, 1, true) then found = true end end
  t.ok(found, "expected error containing '" .. needle .. "', got: " .. table.concat(errs, " | "))
end

function T.required_profiles_exist(t)
  for _, n in ipairs({ "sql-stable", "echo-escaped", "file-not-found", "fake-passwd", "generic-200", "honeypot-env",
                       "honeypot-git", "honeypot-wp-login", "soft-200", "no-redirect", "llm-canned", "cheap-429",
                       "default" }) do
    t.ok(dec.PROFILES[n], "missing profile " .. n)
  end
end

function T.every_profile_validates(t)
  for _, n in ipairs(names()) do
    local ok, errs = dec.validate_profile(dec.PROFILES[n])
    t.eq(ok, true, n .. ": " .. table.concat(errs or {}, " | "))
  end
end

function T.every_profile_renders_safely(t)
  local allowed = { ["text/html; charset=utf-8"] = true, ["text/plain; charset=utf-8"] = true,
                    ["application/json"] = true }
  for _, n in ipairs(names()) do
    local r = dec.respond({ profile = n, path = "/x", seed = 42, tarpit_active = 0, tarpit_ip_active = 0,
                            input = "<script>alert(1)</script>" })
    t.eq(r.profile, n); t.eq(r.err, nil, n)
    t.eq(type(r.status), "number"); t.ok(r.status < 300 or r.status >= 400, n .. ": no 3xx")
    t.ok(#r.body > 0 and #r.body <= dec.MAX_BODY, n .. ": body size")
    t.ok(allowed[header(r, "content-type")], n .. ": content type " .. tostring(header(r, "content-type")))
    t.eq(header(r, "location"), nil, n .. ": no Location"); t.eq(header(r, "refresh"), nil)
    t.eq(header(r, "server"), nil, n .. ": Server header is the gateway's policy")
    t.eq(header(r, "set-cookie"), nil)
    local low = r.body:lower()
    t.eq(low:find("<script", 1, true), nil, n .. ": no script")
    t.eq(low:find("://", 1, true), nil, n .. ": no URLs")
    t.ok(r.delay_ms >= 0 and r.delay_ms <= 3000, n .. ": delay bounds")
    t.eq(r.body:find("{{", 1, true), nil, n .. ": all placeholders filled")
  end
end

function T.same_seed_same_response(t)
  for _, n in ipairs(names()) do
    local a = dec.respond({ profile = n, path = "/p", seed = 1234, tarpit_active = 0, tarpit_ip_active = 0 })
    local b = dec.respond({ profile = n, path = "/p", seed = 1234, tarpit_active = 0, tarpit_ip_active = 0 })
    t.eq(a.body, b.body, n); t.eq(a.delay_ms, b.delay_ms, n); t.eq(a.status, b.status)
  end
end

function T.different_seed_different_canaries(t)
  local a = dec.respond({ profile = "honeypot-env", seed = 1 })
  local b = dec.respond({ profile = "honeypot-env", seed = 2 })
  t.ok(#a.canaries >= 3, "env decoy carries several canaries")
  t.ok(a.canaries[1] ~= b.canaries[1]); t.ok(a.body ~= b.body)
  local soft1 = dec.respond({ profile = "soft-200", seed = 7 }).body
  local seen_other = false
  for s = 8, 20 do if dec.respond({ profile = "soft-200", seed = s }).body ~= soft1 then seen_other = true end end
  t.ok(seen_other, "soft-200 varies with the seed")
end

function T.canaries_are_obviously_fake_and_hashed(t)
  for _, n in ipairs({ "honeypot-env", "honeypot-git", "honeypot-wp-login", "fake-passwd" }) do
    local r = dec.respond({ profile = n, seed = 99 })
    t.ok(#r.canaries > 0, n .. " has canaries"); t.eq(#r.canary_hashes, #r.canaries)
    for i, c in ipairs(r.canaries) do
      t.eq(c:sub(1, 5), "FAKE-", n .. ": canary prefix")
      t.eq(c:find("AKIA", 1, true), nil, "never a real provider token shape")
      t.ok(r.body:find(c, 1, true), n .. ": canary appears in the body")
      t.eq(r.canary_hashes[i], pc.fingerprint(c))
    end
  end
  local plain = dec.respond({ profile = "sql-stable", seed = 1 })
  t.eq(#plain.canaries, 0); t.eq(#plain.canary_hashes, 0)
end

function T.decoys_name_only_reserved_hosts_and_addresses(t)
  for _, n in ipairs(names()) do
    local body = dec.respond({ profile = n, seed = 5 }).body
    for a, b, c in body:gmatch("(%d+)%.(%d+)%.(%d+)%.%d+") do
      t.ok(a == "192" and b == "0" and c == "2", n .. ": address outside 192.0.2.0/24")
    end
    for host in body:gmatch("@([%w%.%-]+)") do
      t.ok(host:sub(-8) == ".invalid", n .. ": host " .. host .. " is not .invalid")
    end
  end
end

function T.echo_escapes_hostile_input(t)
  local r = dec.respond({ profile = "echo-escaped", seed = 3, input = [[<script>alert("x")</script>'&/\]] })
  t.eq(r.body:find("<script", 1, true), nil)
  t.ok(r.body:find("&lt;script&gt;", 1, true)); t.ok(r.body:find("&quot;x&quot;", 1, true))
  t.ok(r.body:find("&#x27;", 1, true)); t.ok(r.body:find("&amp;", 1, true)); t.ok(r.body:find("&#x2F;", 1, true))
  t.ok(r.body:find("&#x5C;", 1, true))
  r = dec.respond({ profile = "echo-escaped", seed = 3, input = "a\0b\r\nc" })
  t.eq(r.body:find("\0", 1, true), nil); t.eq(r.body:find("\r", 1, true), nil)
end

function T.echo_truncated_to_200_bytes(t)
  local r = dec.respond({ profile = "echo-escaped", seed = 3, input = string.rep("a", 10000) })
  t.ok(r.body:find(string.rep("a", 200), 1, true)); t.eq(r.body:find(string.rep("a", 201), 1, true), nil)
  -- a multi-byte character is never cut in half
  r = dec.respond({ profile = "echo-escaped", seed = 3, input = string.rep("a", 199) .. "\226\130\172" })
  t.eq(r.body:find("\226\130", 1, true), nil)
  r = dec.respond({ profile = "echo-escaped", seed = 3, input = 12345 })
  t.eq(r.err, nil)
end

function T.path_echo_escaped(t)
  local r = dec.respond({ profile = "file-not-found", seed = 3, path = "/<img src=x onerror=alert(1)>" })
  t.eq(r.status, 404); t.eq(r.body:find("<img", 1, true), nil); t.ok(r.body:find("&lt;img", 1, true))
end

function T.unknown_profile_falls_back_to_generic_200(t)
  local r = dec.respond({ profile = "nope", seed = 1 })
  t.eq(r.profile, "generic-200"); t.eq(r.status, 200); t.ok(r.err)
  r = dec.respond(nil); t.eq(r.profile, "default"); t.eq(r.status, 404); t.eq(r.err, nil, "no ctx: choose() picks default")
  r = dec.respond({ profile = "default", seed = "not-a-number" }); t.eq(r.profile, "default")
  t.eq(r.body, dec.respond({ profile = "default", seed = 0 / 0 }).body, "bad seeds use one fixed seed")
end

function T.broken_custom_profile_falls_back(t)
  local r = dec.respond({ profile = "x", seed = 1, profiles = { x = base_profile({ content_type = "image/svg+xml" }) } })
  t.eq(r.profile, "generic-200"); t.ok(r.err)
  r = dec.respond({ profile = "x", seed = 1, profiles = { x = base_profile({ body = "{{nope}}" }) } })
  t.eq(r.profile, "generic-200"); t.ok(r.err)
end

function T.body_capped(t)
  local p = base_profile({ body = string.rep("{{input}}", 30) })
  t.eq((dec.validate_profile(p)), true)
  local r = dec.respond({ profile = "big", seed = 1, profiles = { big = p }, input = string.rep("<", 500) })
  t.eq(#r.body, dec.MAX_BODY)
end

function T.custom_profile_cannot_add_location(t)
  local p = base_profile({ headers = { Location = "/x", ["Cache-Control"] = "no-store" } })
  local r = dec.respond({ profile = "x", seed = 1, profiles = { x = p } })
  t.eq(header(r, "location"), nil)
end

function T.delay_bounds_and_jitter(t)
  local seen = {}
  for s = 1, 200 do
    local d = dec.respond({ profile = "honeypot-env", seed = s, tarpit_active = 0, tarpit_ip_active = 0 }).delay_ms
    t.ok(d >= 0 and d <= 3000); seen[d] = true
  end
  local distinct = 0
  for _ in pairs(seen) do distinct = distinct + 1 end
  t.ok(distinct > 20, "jitter from the seed")
end

function T.tarpit_caps(t)
  local ctx = { profile = "honeypot-env", seed = 11, tarpit_active = 0, tarpit_ip_active = 0 }
  t.ok(dec.respond(ctx).delay_ms > 0, "honeypot decoys tarpit when there is capacity")
  ctx.tarpit_active = 50; t.eq(dec.respond(ctx).delay_ms, 0, "global default cap 50")
  ctx.tarpit_active = 10; ctx.tarpit_cap = 10; t.eq(dec.respond(ctx).delay_ms, 0)
  ctx.tarpit_active = 9; t.ok(dec.respond(ctx).delay_ms > 0)
  ctx.tarpit_ip_active = 2; t.eq(dec.respond(ctx).delay_ms, 0, "at most 2 tarpits per IP")
  ctx.tarpit_ip_active = 1; t.ok(dec.respond(ctx).delay_ms > 0)
  -- unknown counters: no tarpit (the gateway's capacity comes first)
  t.eq(dec.respond({ profile = "honeypot-env", seed = 11 }).delay_ms, 0)
  t.eq(dec.respond({ profile = "honeypot-env", seed = 11, tarpit_active = 0 }).delay_ms, 0)
end

function T.cheap_429_never_tarpits(t)
  local r = dec.respond({ profile = "cheap-429", seed = 11, tarpit_active = 0, tarpit_ip_active = 0 })
  t.eq(r.status, 429); t.eq(r.delay_ms, 0); t.ok(header(r, "retry-after")); t.ok(#r.body < 64)
end

function T.never_deceive_is_honest(t)
  local r = dec.respond({ profile = "honeypot-env", seed = 1, never_deceive = true, tarpit_active = 0,
                          tarpit_ip_active = 0 })
  t.eq(r.status, 429); t.ok(header(r, "retry-after")); t.eq(r.delay_ms, 0)
  t.eq(#r.canaries, 0); t.eq(r.body:find("FAKE-", 1, true), nil); t.eq(r.profile, "never-deceive")
end

function T.validate_profile_rejects_unsafe(t)
  invalid(t, nil, "profile must be an object")
  invalid(t, base_profile({ body = "<SCRIPT>x</SCRIPT>" }), "script")
  invalid(t, base_profile({ body = '<a href="https://evil.example">x</a>' }), "URL")
  invalid(t, base_profile({ body = '<img src="//evil.example/x">' }), "URL")
  invalid(t, base_profile({ body = '<meta http-equiv="refresh" content="0">' }), "refresh")
  invalid(t, base_profile({ body = '<a href="javascript:x">' }), "javascript")
  invalid(t, base_profile({ body = '<p onclick="x">' }), "event handler")
  invalid(t, base_profile({ body = '<iframe></iframe>' }), "iframe")
  invalid(t, base_profile({ body = string.rep("a", 9000) }), "body")
  invalid(t, base_profile({ body = 5 }), "body")
  invalid(t, base_profile({ body = "{{nope}}" }), "unknown placeholder")
  invalid(t, base_profile({ body = "DB_HOST=10.0.0.5" }), "192.0.2.0/24")
  invalid(t, base_profile({ body = "url = git@github.com:x/y.git" }), ".invalid")
  invalid(t, base_profile({ status = 302 }), "status")
  invalid(t, base_profile({ status = 200.5 }), "status")
  invalid(t, base_profile({ content_type = "text/javascript" }), "content_type")
  invalid(t, base_profile({ headers = { Location = "/x" } }), "header Location")
  invalid(t, base_profile({ headers = { Server = "nginx" } }), "header Server")
  invalid(t, base_profile({ headers = { ["Cache-Control"] = "a\r\nSet-Cookie: x" } }), "Cache-Control")
  invalid(t, base_profile({ tarpit = { 0, 5000 } }), "tarpit")
  invalid(t, base_profile({ tarpit = { 100, 50 } }), "tarpit")
  invalid(t, base_profile({ tarpit = "slow" }), "tarpit")
  t.eq((dec.validate_profile(base_profile({ body = "DB_HOST=192.0.2.10 db.app.invalid" }))), true)
end

function T.echoed_braces_cannot_force_fallback(t)
  local r = dec.respond({ profile = "echo-escaped", seed = 1, input = "{{hex8}}}}{{" })
  t.eq(r.profile, "echo-escaped"); t.eq(r.err, nil)
  t.ok(r.body:find("&#x7B;&#x7B;hex8&#x7D;&#x7D;", 1, true))
  r = dec.respond({ profile = "file-not-found", seed = 1, path = "/{{x}}" })
  t.eq(r.profile, "file-not-found"); t.eq(r.err, nil)
end

function T.custom_profiles_revalidated_at_respond(t)
  for _, over in ipairs({ { body = "<script>x</script>" }, { body = '<a href="//evil.example">x</a>' },
                          { body = "DB_HOST=10.0.0.5" }, { status = 302 }, { status = 201 },
                          { tarpit = { 0, 9000 } }, { headers = { Location = "/x" } } }) do
    local r = dec.respond({ profile = "x", seed = 1, profiles = { x = base_profile(over) } })
    t.eq(r.profile, "generic-200"); t.ok(r.err)
  end
  local r = dec.respond({ profile = "x", seed = 1, profiles = { x = base_profile({ status = 503 }) } })
  t.eq(r.profile, "x"); t.eq(r.status, 503)
end

function T.validate_profile_decodes_entities_and_backslashes(t)
  invalid(t, base_profile({ body = '<a href="&#x6A;avascript:alert(1)">x</a>' }), "javascript")
  invalid(t, base_profile({ body = '<a href="java&#115;cript:x">x</a>' }), "javascript")
  invalid(t, base_profile({ body = '<a href="javascript&colon;x">x</a>' }), "javascript")
  invalid(t, base_profile({ body = '<a href="java&Tab;script:x">x</a>' }), "javascript")
  invalid(t, base_profile({ body = '<a href="java\tscript:x">x</a>' }), "javascript")
  invalid(t, base_profile({ body = '<img src="\\\\evil.invalid\\x">' }), "URL")
  invalid(t, base_profile({ body = '<img src="/\\evil.invalid">' }), "URL")
  invalid(t, base_profile({ body = '<a href="&#47;&#47;evil.invalid">x</a>' }), "URL")
  invalid(t, base_profile({ status = 201 }), "status")
  for _, code in ipairs({ 200, 403, 404, 410, 429, 503 }) do
    t.eq((dec.validate_profile(base_profile({ status = code }))), true, tostring(code))
  end
end

function T.choose_follows_the_table(t)
  local cases = {
    { "sqli", nil, nil, nil, "sql-stable" }, { "xss", nil, nil, nil, "echo-escaped" },
    { "lfi", nil, nil, nil, "file-not-found" }, { "traversal", nil, nil, nil, "file-not-found" },
    { "lfi", nil, { fake_passwd = true }, nil, "fake-passwd" },
    { "lfi", nil, { deception_profile = "fake-passwd" }, nil, "fake-passwd" },
    { "rce", nil, nil, nil, "generic-200" }, { "expansion", nil, nil, nil, "generic-200" },
    { "honeypot", nil, nil, "/.env", "honeypot-env" }, { "honeypot", nil, nil, "/app/.env.bak", "honeypot-env" },
    { "honeypot", nil, nil, "/.git/config", "honeypot-git" }, { "honeypot", nil, nil, "/wp-login.php", "honeypot-wp-login" },
    { "honeypot", nil, nil, "/phpmyadmin/", "honeypot-wp-login" }, { "honeypot", nil, nil, "/xmlrpc.php", "file-not-found" },
    { nil, { "honeypot" }, nil, "/.ENV", "honeypot-env" },
    { "scanner", nil, nil, nil, "soft-200" }, { "fuzzing", nil, nil, nil, "soft-200" },
    { nil, { "404-burst" }, nil, nil, "soft-200" }, { nil, { { name = "scanner" } }, nil, nil, "soft-200" },
    { "open-redirect", nil, nil, nil, "no-redirect" },
    { "prompt-injection", nil, { llm = true }, nil, "llm-canned" },
    { "prompt-injection", nil, { llm = false }, nil, "default" },
    { nil, { "ratelimit" }, nil, nil, "cheap-429" }, { "sqli", { "ratelimit" }, nil, nil, "cheap-429" },
    { nil, { "ratelimit" }, { ratelimit_profile = "soft-200" }, nil, "soft-200" },
    { nil, nil, nil, nil, "default" }, { "protocol", nil, nil, nil, "default" }, { 5, 5, 5, 5, "default" },
    -- the app's profile overrides generic choices only
    { "rce", nil, { deception_profile = "soft-200" }, nil, "soft-200" },
    { nil, nil, { deception_profile = "soft-200" }, nil, "soft-200" },
    { "sqli", nil, { deception_profile = "soft-200" }, nil, "sql-stable" },
    { nil, nil, { deception_profile = "no-such" }, nil, "default" },
  }
  for i, c in ipairs(cases) do
    t.eq(dec.choose(c[1], c[2], c[3], c[4]), c[5], "case " .. i)
  end
end

function T.respond_chooses_when_no_profile_given(t)
  local r = dec.respond({ category = "sqli", seed = 1 }); t.eq(r.profile, "sql-stable")
  r = dec.respond({ category = "honeypot", path = "/.git/config", seed = 1 }); t.eq(r.profile, "honeypot-git")
end

function T.seed_is_stable_and_spreads(t)
  local a = dec.seed("hub", "/x", "203.0.113.7", "2026-12-07")
  t.eq(a, dec.seed("hub", "/x", "203.0.113.7", "2026-12-07"))
  t.ok(a ~= dec.seed("hub", "/y", "203.0.113.7", "2026-12-07"))
  t.ok(a ~= dec.seed("hub", "/x", "203.0.113.7", "2026-12-08"))
  t.eq(type(dec.seed(nil, nil, nil, nil)), "number")
end

function T.canary_candidates_finds_fake_tokens(t)
  local r = dec.respond({ profile = "honeypot-env", seed = 77 })
  local probe = "key=" .. r.canaries[1] .. "&x=FAKE-&y=" .. r.canaries[2]
  local hashes = dec.canary_candidates(probe)
  t.contains(hashes, r.canary_hashes[1]); t.contains(hashes, r.canary_hashes[2])
  t.eq(#dec.canary_candidates("nothing here"), 0)
  t.eq(#dec.canary_candidates(nil), 0)
  local many = string.rep("FAKE-abcdefgh ", 1000)
  t.ok(#dec.canary_candidates(many) <= dec.MAX_CANARY_CANDIDATES)
end

return T
