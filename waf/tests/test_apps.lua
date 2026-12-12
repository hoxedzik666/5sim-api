local apps = require "waf.apps"
local json = require "waf.json"
local T = {}

local NIL = {}
local function app(over)
  local a = { id = "hub", hosts = { "shop.example.com" }, upstream = "hub_shop", mode = "monitor",
              public_paths = { "/d/", "/static/" }, deny_paths = { "/admin", "/api/v1" },
              deception_profile = "soft-200", llm = false,
              limits = { rps = 20, burst = 40, conn = 30, body_kb = 64 },
              never_deceive = { "/d/" },
              allowlist = { "203.0.113.0/24", "2001:db8:1::/48", "198.51.100.7" } }
  for k, v in pairs(over or {}) do
    if v == NIL then a[k] = nil else a[k] = v end
  end
  return a
end
local function reg(...) return { schema = 1, version = "2026.12.07-1", apps = { ... } } end
local function has_err(errs, needle)
  for _, e in ipairs(errs or {}) do if e:find(needle, 1, true) then return true end end
  return false
end
local function rejects(t, registry, needle)
  local ok, errs = apps.validate(registry)
  t.eq(ok, false, "registry should be rejected (" .. needle .. ")")
  t.ok(has_err(errs, needle), "expected an error containing '" .. needle .. "', got: " .. table.concat(errs, " | "))
end

local function compiled()
  return assert(apps.compile(reg(
    app(),
    app({ id = "wild", hosts = { "*.example.com" }, upstream = "wild" }),
    app({ id = "local", hosts = { "localhost", "127.0.0.1" }, upstream = "local", deny_paths = NIL, never_deceive = NIL }))))
end

function T.valid_registry_passes(t)
  local ok, errs = apps.validate(reg(app(), app({ id = "blog", hosts = { "*.blog.example.com" }, upstream = "blog",
                                                     mode = NIL, deception_profile = NIL, limits = NIL })))
  t.eq(ok, true, table.concat(errs or {}, " | ")); t.eq(#errs, 0)
end

function T.example_file_validates(t)
  local f = assert(io.open(t.root .. "/apps/apps.example.json", "rb"))
  local text = f:read("*a"); f:close()
  local decoded, err = json.decode(text)
  t.ok(decoded, err)
  local ok, errs = apps.validate(decoded)
  t.eq(ok, true, table.concat(errs or {}, " | "))
end

-- ADR-019: the shipped registry proxies the published site pages and the catalogue, but never the
-- panel-only site builder / onboarding routes or the denied admin/API prefixes.
function T.example_file_site_builder_paths(t)
  local f = assert(io.open(t.root .. "/apps/apps.example.json", "rb"))
  local text = f:read("*a"); f:close()
  local c = assert(apps.compile(assert(json.decode(text)), "public"))
  local hub = c.by_id.hub
  for _, p in ipairs({ "/", "/shop", "/p/about", "/p/o-nas", "/contact", "/d/abc", "/static/css/site.css" }) do
    t.eq(apps.path_public(hub, p), true, "public: " .. p)
    t.eq(apps.path_denied(hub, p), false, "not denied: " .. p)
  end
  for _, p in ipairs({ "/site/pages/", "/site/theme", "/onboarding/", "/setup/", "/shop/x", "/p" }) do
    t.eq(apps.path_public(hub, p), false, "not public: " .. p)
  end
  for _, p in ipairs({ "/api/v1/site/pages", "/admin" }) do
    t.eq(apps.path_denied(hub, p), true, "denied: " .. p)
  end
end

function T.rejects_bad_top_level(t)
  rejects(t, nil, "registry must be an object")
  rejects(t, "x", "registry must be an object")
  rejects(t, { schema = 2, version = "v", apps = { app() } }, "schema must be 1")
  rejects(t, { schema = 1, apps = { app() } }, "version")
  rejects(t, { schema = 1, version = "v", apps = {} }, "apps must be a non-empty array")
  rejects(t, { schema = 1, version = "v" }, "apps must be a non-empty array")
end

function T.rejects_bad_ids(t)
  for _, id in ipairs({ "Hub", "h", "1hub", "hub_1", "hub.x", "-hub", string.rep("a", 32), "", 5 }) do
    rejects(t, reg(app({ id = id })), "id must match")
  end
  t.eq((apps.validate(reg(app({ id = "ab" })))), true)
  t.eq((apps.validate(reg(app({ id = string.rep("a", 31) })))), true)
  t.eq((apps.validate(reg(app({ id = "a-1-b" })))), true)
end

function T.rejects_duplicate_ids_and_hosts(t)
  rejects(t, reg(app(), app({ hosts = { "other.example.com" } })), "duplicate id hub")
  rejects(t, reg(app(), app({ id = "two" })), "duplicate host shop.example.com")
end

function T.rejects_bad_hosts(t)
  for _, h in ipairs({ "Shop.example.com", "shop.example.com:443", "*.*.example.com", "a.*.example.com",
                       "*example.com", "*.com", "", "exa mple.com", "-bad.example.com", "bad-.example.com",
                       "shop..example.com", "http://shop.example.com", string.rep("a", 64) .. ".com", 7 }) do
    rejects(t, reg(app({ hosts = { h } })), "host")
  end
  rejects(t, reg(app({ hosts = {} })), "hosts must be a non-empty array")
  rejects(t, reg(app({ hosts = NIL })), "hosts must be a non-empty array")
  t.eq((apps.validate(reg(app({ hosts = { "localhost", "*.example.com", "127.0.0.1" } })))), true)
end

function T.rejects_bad_mode_and_upstream(t)
  rejects(t, reg(app({ mode = "challenge" })), "mode must be")
  rejects(t, reg(app({ mode = "MONITOR" })), "mode must be")
  t.eq((apps.validate(reg(app({ mode = "deceive" })))), true)
  t.eq((apps.validate(reg(app({ mode = "enforce" })))), true)
  t.eq((apps.validate(reg(app({ mode = NIL })))), true)
  rejects(t, reg(app({ upstream = NIL })), "upstream")
  rejects(t, reg(app({ upstream = "hub shop; deny all" })), "upstream")
end

function T.rejects_bad_limits(t)
  local cases = {
    { { rps = 0 }, "limits.rps" }, { { rps = 10001 }, "limits.rps" }, { { rps = 1.5 }, "limits.rps" },
    { { rps = "10" }, "limits.rps" }, { { conn = 10001 }, "limits.conn" }, { { body_kb = 10241 }, "limits.body_kb" },
    { { body_kb = -1 }, "limits.body_kb" }, { { burst = 0 }, "limits.burst" }, { { rate = 5 }, "unknown limit rate" },
  }
  for _, c in ipairs(cases) do rejects(t, reg(app({ limits = c[1] })), c[2]) end
  rejects(t, reg(app({ limits = "fast" })), "limits must be an object")
  t.eq((apps.validate(reg(app({ limits = { rps = 10000, conn = 10000, body_kb = 10240 } })))), true)
end

function T.rejects_bad_paths(t)
  rejects(t, reg(app({ public_paths = { "static/" } })), "public_paths[1] must start with /")
  rejects(t, reg(app({ deny_paths = { "/ok", "admin" } })), "deny_paths[2] must start with /")
  rejects(t, reg(app({ deny_paths = { 5 } })), "deny_paths[1] must start with /")
  rejects(t, reg(app({ deny_paths = "/admin" })), "deny_paths must be an array")
  rejects(t, reg(app({ deny_paths = { "/a\nb" } })), "deny_paths[1]")
end

function T.rejects_unknown_profile_bool_fields_and_keys(t)
  -- INFRA_V2 section 3 example uses "generic-web", which is not a profile (reported as doc drift).
  rejects(t, reg(app({ deception_profile = "generic-web" })), "unknown deception_profile")
  rejects(t, reg(app({ llm = "yes" })), "llm must be a boolean")
  rejects(t, reg(app({ fake_passwd = 1 })), "fake_passwd must be a boolean")
  rejects(t, reg(app({ ratelimit_profile = "default" })), "ratelimit_profile must be")
  rejects(t, reg(app({ deny_path = { "/admin" } })), "unknown field deny_path")
  t.eq((apps.validate(reg(app({ fake_passwd = true, ratelimit_profile = "soft-200" })))), true)
end

function T.rejects_bad_allowlist(t)
  for _, a in ipairs({ "10.0.0.0/33", "256.1.1.1", "10.0.0", "abc", "2001:db8::/129", "1.2.3.4/8x",
                       "01.2.3.4", "1:2:3", "fe80::1%eth0", "", 5 }) do
    rejects(t, reg(app({ allowlist = { a } })), "allowlist[1]")
  end
  rejects(t, reg(app({ allowlist = "203.0.113.7" })), "allowlist must be an array")
  local ok = apps.validate(reg(app({ allowlist = { "203.0.113.0/24", "2001:db8:1::/48", "2001:db8::1",
                                                    "198.51.100.7/32", "8.8.8.8" } })))
  t.eq(ok, true)
end

-- Allowlist floor (threat model C3): a broken real-IP setup makes every client look like a private or
-- gateway address, so a public allowlist may never be wide or touch private / WireGuard ranges.
function T.rejects_wide_or_private_allowlist(t)
  for _, a in ipairs({ "0.0.0.0/0", "203.0.0.0/16", "203.0.112.0/23", "::/0", "2001:db8::/32", "2001:db8::/47",
                       "10.0.0.0/8", "10.1.2.3", "10.66.0.0/24", "10.66.0.5", "172.16.5.0/24", "172.31.255.255",
                       "192.168.1.1", "fc00::/48", "fd12:3456::1", "127.0.0.1", "::1", "::ffff:10.0.0.1", "::" }) do
    rejects(t, reg(app({ allowlist = { a } })), "allowlist[1]")
  end
  t.eq((apps.validate(reg(app({ allowlist = { "172.32.0.1", "192.169.0.0/24", "11.0.0.0/24", "fe00::/48", "::ffff:203.0.113.7" } })))), true)
end

function T.never_deceive_validation(t)
  rejects(t, reg(app({ never_deceive = { "d/" } })), "never_deceive[1] must start with /")
  rejects(t, reg(app({ never_deceive = "/d/" })), "never_deceive must be an array")
  t.eq((apps.validate(reg(app({ never_deceive = NIL })))), true)
end

function T.never_deceive_prefix(t)
  local hub = apps.match(compiled(), "shop.example.com")
  t.eq(apps.never_deceive(hub, "/d/abc/claim"), true)
  t.eq(apps.never_deceive(hub, "/D/abc"), true)
  t.eq(apps.never_deceive(hub, "//d/abc?x=1"), true)
  t.eq(apps.never_deceive(hub, "/"), false)
  t.eq(apps.never_deceive(hub, "/static/d/x"), false)
  t.eq(apps.never_deceive(hub, nil), true, "unreadable path: prefer an honest answer over a decoy")
  t.eq(apps.never_deceive(nil, "/d/x"), false)
  t.eq(apps.never_deceive(apps.match(compiled(), "localhost"), "/d/x"), false)
end

function T.compile_rejects_invalid(t)
  local c, errs = apps.compile(reg(app({ id = "BAD" })))
  t.eq(c, nil); t.ok(has_err(errs, "id must match"))
end

function T.match_exact_case_port_and_trailing_dot(t)
  local c = compiled()
  t.eq(apps.match(c, "shop.example.com").id, "hub")
  t.eq(apps.match(c, "SHOP.Example.COM").id, "hub")
  t.eq(apps.match(c, "shop.example.com:8443").id, "hub")
  t.eq(apps.match(c, "shop.example.com.").id, "hub")
  t.eq(apps.match(c, "127.0.0.1:80").id, "local")
end

function T.match_wildcard_one_label_and_exact_first(t)
  local c = compiled()
  t.eq(apps.match(c, "api.example.com").id, "wild")
  t.eq(apps.match(c, "API.example.com:443").id, "wild")
  t.eq(apps.match(c, "shop.example.com").id, "hub", "exact host wins over the wildcard")
  t.eq(apps.match(c, "a.b.example.com"), nil, "wildcard covers exactly one label")
  t.eq(apps.match(c, "example.com"), nil, "wildcard does not cover the apex")
end

function T.match_unknown_and_malformed_hosts(t)
  local c = compiled()
  t.eq(apps.match(c, "evil.test"), nil)
  t.eq(apps.match(c, nil), nil)
  t.eq(apps.match(c, 42), nil)
  t.eq(apps.match(c, {}), nil)
  t.eq(apps.match(c, ""), nil)
  t.eq(apps.match(c, ":443"), nil)
  t.eq(apps.match(nil, "shop.example.com"), nil)
  local started = os.clock()
  t.eq(apps.match(c, string.rep("a.", 50000) .. "example.com"), nil)
  t.ok(os.clock() - started < 0.2, "huge host must be rejected quickly")
end

function T.compiled_apps_keep_fields(t)
  local hub = apps.match(compiled(), "shop.example.com")
  t.eq(hub.upstream, "hub_shop"); t.eq(hub.mode, "monitor"); t.eq(hub.limits.rps, 20)
  t.ok(hub.allowlist_compiled, "allowlist is precompiled for the hot path")
end

function T.path_denied_prefix(t)
  local hub = apps.match(compiled(), "shop.example.com")
  for _, p in ipairs({ "/admin", "/admin/users", "/ADMIN", "//admin", "/admin?x=1", "/api/v1/products", "/adminx" }) do
    t.eq(apps.path_denied(hub, p), true, p)
  end
  for _, p in ipairs({ "/", "/d/abc", "/static/app.css", "/api/v2", "/healthz" }) do
    t.eq(apps.path_denied(hub, p), false, p)
  end
  t.eq(apps.path_denied(hub, nil), true, "unreadable path fails closed for the deny check")
  -- dot segments are removed after %XX decoding (up to 3 rounds, like the detector) and ";params" stripping
  for _, p in ipairs({ "/x/../admin", "/static/%2e%2e/admin", "/./admin", "/static/..%2fadmin", "/a/b/../../admin/x",
                       "/../../admin", "/static\\..\\admin",
                       "/static/%252e%252e/admin/x", "/static/%25252e%25252e/admin", "/static/..;/admin/x",
                       "/static/..;x=1/admin", "/admin;foo=bar", "/;x/admin", "/static/%2e%2e;/admin" }) do
    t.eq(apps.path_denied(hub, p), true, p)
  end
  t.eq(apps.path_denied(hub, "/admin/../static"), false)
  -- a deny entry ending in "/" still matches when the last segment was "..;", ".;", ";x" (review finding)
  local sec = apps.compile(reg(app({ deny_paths = { "/secret/" }, never_deceive = { "/d/" } }))).by_id.hub
  for _, p in ipairs({ "/secret/", "/secret/x/..;", "/secret/;x", "/secret/.;", "/secret/x/%2e%2e%3b", "/secret/x/.." }) do
    t.eq(apps.path_denied(sec, p), true, "deny: " .. p)
  end
  -- "/secret/..;" is denied too: a backend without ";params" reads "..;" as a literal segment under /secret/
  t.eq(apps.path_denied(sec, "/secret/..;"), true)
  for _, p in ipairs({ "/secret", "/secretx", "/secret/../x" }) do
    t.eq(apps.path_denied(sec, p), false, "not deny: " .. p)
  end
  t.eq(apps.never_deceive(sec, "/d/x/..;"), true)
  t.eq(apps.never_deceive(sec, "/d/;x"), true)
  -- M1: denied if ANY reading is under a deny prefix
  for _, p in ipairs({ "/admin/%252e%252e/static/x", "/admin%252f..%252fstatic/x",
                       "/api/v1/x/%252e%252e/%252e%252e/%252e%252e/static/x" }) do
    t.eq(apps.path_denied(hub, p), true, "deny (any reading): " .. p)
  end
  local r = apps._norm_paths("/A/%252e%252e;x/b")
  t.ok(#r >= 3, "several readings")
  t.eq(apps.never_deceive(hub, "/x/../d/tok/claim"), true)
  t.eq(apps.path_denied(nil, "/admin"), false)
  t.eq(apps.path_denied(apps.match(compiled(), "localhost"), "/admin"), false, "no deny_paths -> nothing denied")
end

function T.allowlist_errors_reuses_app_floors(t)
  t.eq(#apps.allowlist_errors({ "203.0.113.0/24", "2001:db8:1::/48" }, "settings.ip_allow"), 0)
  t.eq(#apps.allowlist_errors(nil), 0)
  local errs = apps.allowlist_errors({ "10.0.0.0/24", "203.0.0.0/16", "x" }, "settings.ip_allow")
  t.eq(#errs, 3); t.ok(errs[1]:find("settings.ip_allow", 1, true))
  t.eq(#apps.allowlist_errors("203.0.113.0/24"), 1)
end
function T.path_public_semantics(t)
  local a = apps.compile(reg(app({ public_paths = { "/", "/d/", "/static/", "/healthz", "/Contact" } }))).by_id.hub
  for _, p in ipairs({ "/", "", "//", "/.", "/?q=1", "/#x", "/d/tok", "/d/tok/claim", "/D/tok", "/static/css/app.css",
                       "/healthz", "/healthz?x=1", "/contact", "/CONTACT", "/static/x/../y.css",
                       "/d/..", "/static/a%2520b.css" }) do  -- /d/.. resolves to "/" (root is public)
    t.eq(apps.path_public(a, p), true, "public: " .. p)
  end
  for _, p in ipairs({ "/index.html", "/d", "/healthz/", "/healthzx", "/healthz/x", "/contact/", "/contacts",
                       "/static", "/staticx/a", "/login", "/admin", "/static/../login", "/static/%2e%2e/login",
                       "/d/%2E%2E/admin", "/static\\..\\login", "/readyz", "/static/%252e%252e/login",
                       "/static/..;/login", "/contact;jsessionid=1",
                       -- security review M1: a once-decoding backend reads these under a non-public prefix
                       "/admin/%252e%252e/static/x", "/login/%252e%252e/static/x", "/login/..;/static/x",
                       "/admin%252f..%252fstatic/x", "/api/v1/x/%252e%252e/%252e%252e/%252e%252e/static/x" }) do
    t.eq(apps.path_public(a, p), false, "not public: " .. p)
  end
  t.eq(apps.path_public(a, nil), false, "non-string path fails closed")
  t.eq(apps.path_public(a, 42), false)
end

function T.empty_or_absent_public_paths_means_no_restriction(t)
  local compiled = apps.compile(reg(app({ public_paths = {} })))
  t.eq(apps.path_public(compiled.by_id.hub, "/anything/at/all"), true)
  t.eq(apps.path_public(compiled.by_id.hub, nil), true)
  t.eq(apps.path_public({ id = "raw" }, "/x"), true, "uncompiled app without the field")
  t.eq(apps.path_public({ public_paths = { "/a/" } }, "/a/b"), true, "uncompiled app with the field")
  t.eq(apps.path_public({ public_paths = { "/a/" } }, "/b"), false)
  t.eq(apps.path_public(nil, "/x"), false)
end

function T.overlong_path_fails_closed_for_every_list(t)
  local a = apps.compile(reg(app({ public_paths = { "/static/" }, deny_paths = { "/admin" }, never_deceive = { "/d/" } }))).by_id.hub
  local long = "/static/" .. string.rep("a", apps.MAX_NORM_PATH) .. "/../../admin"
  t.eq(apps.path_public(a, long), false, "truncation must not make it public")
  t.eq(apps.path_denied(a, long), true, "truncation must not hide /admin")
  t.eq(apps.never_deceive(a, long), true)
  -- a long query string alone does not trigger the fail-closed path
  local q = "/static/app.css?" .. string.rep("x", 10000)
  t.eq(apps.path_public(a, q), true); t.eq(apps.path_denied(a, q), false)
end

function T.example_registry_covers_the_hub_public_routes(t)
  -- Routes of app/modules/shop.py, public.py and health.py that buyers use (checked 2026-12-08).
  -- /readyz stays internal: it reports database/Redis state and is only for container health checks.
  local f = assert(io.open(t.root .. "/apps/apps.example.json", "rb"))
  local text = f:read("*a"); f:close()
  local hub = assert(apps.compile(assert(json.decode(text)))).by_id.hub
  for _, p in ipairs({ "/", "/?lang=pl", "/contact", "/pgp.asc", "/lang/en", "/lang/pl", "/healthz",
                       "/static/css/app.css", "/static/vendor/jquery/jquery.min.js",
                       "/d/AbC123", "/d/AbC123/claim", "/d/AbC123/status", "/d/AbC123/start-handoff",
                       "/d/AbC123/session", "/d/AbC123/key.asc" }) do
    t.eq(apps.path_public(hub, p) and not apps.path_denied(hub, p), true, "Hub route must be proxied: " .. p)
  end
  for _, p in ipairs({ "/readyz", "/login", "/login/mfa", "/account", "/setup", "/admin", "/api/v1/stock",
                       "/delivery/links", "/operations", "/wp-login.php", "/.env" }) do
    t.eq(apps.path_public(hub, p) and not apps.path_denied(hub, p), false, "must not be proxied: " .. p)
  end
end

-- planes (ADR-018) ------------------------------------------------------------------------------------
local function mgmt_app(over)
  local a = { id = "waf-panel", hosts = { "waf.internal" }, upstream = "waf_panel", plane = "management",
              mode = "monitor" }
  for k, v in pairs(over or {}) do
    if v == NIL then a[k] = nil else a[k] = v end
  end
  return a
end

function T.plane_field_is_validated(t)
  local ok, errs = apps.validate(reg(app(), mgmt_app(), app({ id = "pub", hosts = { "p.example.com" }, plane = "public" })))
  t.eq(ok, true, table.concat(errs or {}, " | "))
  rejects(t, reg(app({ plane = "admin" })), "plane must be public or management")
  rejects(t, reg(app({ plane = true })), "plane must be public or management")
  rejects(t, reg(app({ plane = "Management" })), "plane must be public or management")
end

function T.hosts_are_unique_across_planes(t)
  rejects(t, reg(app(), mgmt_app({ hosts = { "shop.example.com" } })), "duplicate host shop.example.com")
  rejects(t, reg(app(), mgmt_app({ id = "hub" })), "duplicate id hub")
end

function T.compile_keeps_only_the_requested_plane(t)
  local r = reg(app(), mgmt_app(), mgmt_app({ id = "infra-admin", hosts = { "infra.internal" }, upstream = "infra_admin" }))
  local pub = assert(apps.compile(r, "public"))
  t.eq(#pub.apps, 1); t.eq(pub.apps[1].id, "hub"); t.eq(pub.apps[1].plane, "public"); t.eq(pub.plane, "public")
  t.eq(apps.match(pub, "shop.example.com").id, "hub")
  t.eq(apps.match(pub, "waf.internal"), nil, "a management host must never match on the public plane")
  t.eq(pub.by_id["waf-panel"], nil)
  local mg = assert(apps.compile(r, "management"))
  t.eq(#mg.apps, 2); t.eq(apps.match(mg, "waf.internal").id, "waf-panel")
  t.eq(apps.match(mg, "INFRA.internal:443").id, "infra-admin")
  t.eq(apps.match(mg, "shop.example.com"), nil, "a public host must never match on the management plane")
  t.eq(mg.by_id["waf-panel"].plane, "management")
  local all = assert(apps.compile(r))
  t.eq(#all.apps, 3, "no plane = every app (offline tools)")
end

function T.compile_with_an_empty_plane_and_a_bad_plane(t)
  local only_public = assert(apps.compile(reg(app()), "management"))
  t.eq(#only_public.apps, 0); t.eq(apps.match(only_public, "shop.example.com"), nil)
  local c, errs = apps.compile(reg(app()), "admin")
  t.eq(c, nil); t.ok(has_err(errs, "plane must be public or management"))
  -- the whole registry is still validated when compiling one plane
  local c2, errs2 = apps.compile(reg(app(), mgmt_app({ plane = "nope" })), "public")
  t.eq(c2, nil); t.ok(has_err(errs2, "plane must be public or management"))
end


function T.example_registry_keeps_internal_hosts_off_the_public_plane(t)
  local f = assert(io.open(t.root .. "/apps/apps.example.json", "rb"))
  local text = f:read("*a"); f:close()
  local r = assert(json.decode(text))
  local pub = assert(apps.compile(r, "public"))
  local mg = assert(apps.compile(r, "management"))
  for _, h in ipairs({ "hub-admin.internal", "infra.internal", "waf.internal" }) do
    t.eq(apps.match(pub, h), nil, "public plane must not serve " .. h)
    t.ok(apps.match(mg, h), "management plane must serve " .. h)
    t.eq(apps.match(mg, h).mode, "monitor", h .. " starts in monitor (owner decision for anything else)")
  end
  t.eq(apps.match(pub, "shop.example.com").id, "hub")
  t.eq(apps.match(mg, "shop.example.com"), nil)
end

return T
