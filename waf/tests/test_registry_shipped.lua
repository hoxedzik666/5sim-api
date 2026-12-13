-- The SHIPPED app registries (waf/apps/apps.json and waf/apps/apps.example.json, the one v2test uses)
-- routed by the real code: waf.config.from_image(registry, ruleset, {}, "public") -> waf.pipeline.compile
-- -> waf.pipeline.decide, with fake ngx.shared stores. Guards the XMR checkout paths of the `hub` app
-- (spec 05 section 2.1, spec 06 F-1, F-5 and section 6.2):
--   * /checkout/<id>, /o/<t>, /o/<t>/refund-address, /o/<t>/cancel are proxied in every mode
--   * a validated-rule match there in deceive mode gets an honest 429, never a decoy (never_deceive)
--   * /admin, /api/v1, /internal and near misses of the new prefixes (/o, /ox/..., /checkoutx) stay denied
-- Red until task A7 changes both registries; run.lua keeps it in PENDING until then.
local apps = require "waf.apps"
local config = require "waf.config"
local core = require "waf.core"
local json = require "waf.json"
local pipeline = require "waf.pipeline"
local T = {}

local REGISTRIES = { "apps/apps.json", "apps/apps.example.json" }
local MODES = { "monitor", "deceive", "challenge", "enforce" }          -- waf.pipeline.MODES
local NOW = 1765584000
-- Synthetic values only (no real order token, address or CSRF token).
local TOKEN = ("fixture-order-token-"):rep(3):sub(1, 43)                 -- token_urlsafe(32) length
local ADDRESS = "4" .. ("Fixture1"):rep(12):sub(1, 94)                   -- 95 chars, base58 alphabet
local CSRF = "[REDACTED]"
local MARKER = "xmr-route-marker"                                        -- hits VALIDATED_RULES only

-- Fake ngx.shared.DICT (same contract as test_pipeline.lua); a fresh set per decision, so no rate limit.
local function store()
  local d = { data = {} }
  function d:get(k) return self.data[k] end
  function d:set(k, v) self.data[k] = v; return true end
  function d:incr(k, v, init)
    if self.data[k] == nil then
      if init == nil then return nil, "not found" end
      self.data[k] = init
    end
    self.data[k] = self.data[k] + v
    return self.data[k]
  end
  function d:add(k, v)
    if self.data[k] ~= nil then return false, "exists" end
    self.data[k] = v; return true
  end
  function d:delete(k) self.data[k] = nil end
  return d
end
local function ctx(mode)
  return { now = NOW, global_mode = mode,
           stores = { ratelimit = store(), behavior = store(), reputation = store(), payloads = store(),
                      canaries = store() } }
end

local function read_json(t, rel)
  local f = assert(io.open(t.root .. "/" .. rel, "rb"), rel .. " is missing")
  local s = f:read("*a"); f:close()
  return assert(json.decode(s), rel .. " is not valid JSON")
end
local function hub_of(reg, rel)
  for _, a in ipairs(reg.apps or {}) do if a.id == "hub" then return a end end
  error(rel .. ": no app with id hub", 0)
end

-- One validated rule on args and body: a match makes the recommendation "block" (score 20), which is
-- what drives deceive mode to a decoy unless never_deceive applies. Synthetic on purpose, so the test
-- does not depend on which shipped rules are validated today.
local VALIDATED_RULES = { schema = 1, version = "registry-shipped-1", thresholds = { challenge = 10, block = 20 },
  category_caps = {},
  rules = {
    { id = "WAF-0901", version = 1, stage = "validated", category = "xss",
      description = "validated marker for the routing tests", targets = { "args", "body" },
      operator = "contains", value = MARKER, score = 20 },
  } }

-- compiled(t, rel, ruleset, edit) -> pipeline-compiled public-plane config, hub (raw), host
local function compiled(t, rel, ruleset, edit)
  local reg = read_json(t, rel)
  local hub = hub_of(reg, rel)
  if edit then edit(hub) end
  local cfg, err = config.from_image(reg, ruleset or read_json(t, "rules/core.json"), {}, "public")
  if not cfg then error(rel .. ": config.from_image failed: " .. tostring(err), 0) end
  return assert(pipeline.compile(cfg)), hub, hub.hosts[1]
end

local function req(host, method, uri, body)
  local r = { method = method, host = host, uri = uri, args = {}, client_ip = "203.0.113.7",
              cf = { country = "PL" },
              headers = { ["user-agent"] = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
                          ["accept"] = "text/html,application/xhtml+xml",
                          ["referer"] = "https://" .. host .. "/o/" .. TOKEN } }
  local q = uri:match("%?(.*)$")
  if q then for k, v in q:gmatch("([^&=]+)=([^&]*)") do r.args[k] = v end end
  if body then
    r.body = body
    r.headers["content-type"] = "application/x-www-form-urlencoded"
    r.headers["origin"] = "https://" .. host
    r.headers["sec-fetch-site"] = "same-origin"
  end
  return r
end

-- The buyer requests of the XMR checkout (design spec section 9 and 10).
local function checkout_requests(host, marker)
  local q = marker and ("?q=" .. marker) or ""
  local extra = marker and ("&note=" .. marker) or ""
  return {
    { "GET /checkout/42", req(host, "GET", "/checkout/42" .. q) },
    { "POST /checkout/42", req(host, "POST", "/checkout/42" .. q, "csrf_token=" .. CSRF .. extra) },
    { "GET /o/<t>", req(host, "GET", "/o/" .. TOKEN .. q) },
    { "GET /o/<t>?lang=en", req(host, "GET", "/o/" .. TOKEN .. "?lang=en" .. (marker and ("&q=" .. marker) or "")) },
    { "POST /o/<t>/refund-address", req(host, "POST", "/o/" .. TOKEN .. "/refund-address" .. q,
                                        "csrf_token=" .. CSRF .. "&address=" .. ADDRESS .. extra) },
    { "POST /o/<t>/cancel", req(host, "POST", "/o/" .. TOKEN .. "/cancel" .. q, "csrf_token=" .. CSRF .. extra) },
  }
end

-- Failures are collected so one run lists every red case (registry x request x mode).
local function collector()
  local fails = {}
  local c = {}
  function c.check(cond, label) if not cond then fails[#fails + 1] = label end end
  function c.done()
    if #fails > 0 then
      local show = {}
      for i = 1, math.min(#fails, 40) do show[i] = fails[i] end
      error(#fails .. " failing case(s):\n    " .. table.concat(show, "\n    ")
        .. (#fails > #show and "\n    ..." or ""), 0)
    end
  end
  return c
end

-- Labels print "<t>" instead of the token (plain find: the token contains pattern characters).
local function label_path(p)
  local i = p:find(TOKEN, 1, true)
  if not i then return p end
  return p:sub(1, i - 1) .. "<t>" .. p:sub(i + #TOKEN)
end

local function show(d)
  return string.format("route=%s action=%s status=%s profile=%s not_public=%s never_deceive=%s",
    tostring(d.route), tostring(d.action), tostring(d.response and d.response.status),
    tostring(d.response and d.response.profile), tostring(d.not_public), tostring(d.never_deceive))
end

-- Tests ----------------------------------------------------------------------------------------------
function T.shipped_registries_compile_for_the_public_gateway(t)
  for _, rel in ipairs(REGISTRIES) do
    local c, hub, host = compiled(t, rel)
    t.ok(c.apps.by_id.hub ~= nil, rel .. ": hub is a public-plane app")
    t.eq(type(host), "string", rel .. ": hub has a host")
    t.eq(apps.match(c.apps, host).id, "hub", rel .. ": hub host matches hub")
    t.eq(hub.plane, nil, rel .. ": hub has no plane (public)")
  end
end

function T.shipped_registries_agree_on_hub_paths(t)
  local a, b = hub_of(read_json(t, REGISTRIES[1]), REGISTRIES[1]), hub_of(read_json(t, REGISTRIES[2]), REGISTRIES[2])
  for _, k in ipairs({ "public_paths", "deny_paths", "never_deceive", "mode" }) do
    t.eq(json.encode(a[k] or {}), json.encode(b[k] or {}), "hub." .. k .. " differs between " .. REGISTRIES[1]
      .. " and " .. REGISTRIES[2])
  end
end

function T.shipped_registry_proxies_xmr_checkout_paths(t)
  local c = collector()
  for _, rel in ipairs(REGISTRIES) do
    local comp, hub, host = compiled(t, rel)
    for _, case in ipairs(checkout_requests(host)) do
      for _, mode in ipairs(MODES) do
        local d = pipeline.decide(case[2], comp, ctx(mode))
        local label = rel .. " " .. mode .. " " .. case[1] .. ": " .. show(d)
        c.check(d.app == "hub" and d.route == "proxy" and d.upstream == hub.upstream and d.not_public == false, label)
      end
    end
  end
  c.done()
end

-- never_deceive is checked with the hub's own `mode` removed, so global deceive mode applies: the
-- property is "these pages never get a decoy", whatever mode the owner runs the hub in.
function T.shipped_registry_never_deceives_xmr_checkout_paths(t)
  local c = collector()
  for _, rel in ipairs(REGISTRIES) do
    local comp, hub, host = compiled(t, rel, VALIDATED_RULES, function(h) h.mode = nil end)
    for _, case in ipairs(checkout_requests(host, MARKER)) do
      local who = rel .. " " .. case[1]
      local d = pipeline.decide(case[2], comp, ctx("deceive"))
      c.check(#d.matches == 1 and d.matches[1].id == "WAF-0901", who .. ": validated marker rule matched")
      c.check(d.route == "honest429" and d.never_deceive == true and d.response and d.response.status == 429
        and d.response.profile == "never-deceive", who .. " deceive: want honest429/never-deceive, " .. show(d))
      for _, mode in ipairs({ "challenge", "enforce" }) do
        local e = pipeline.decide(case[2], comp, ctx(mode))
        c.check(e.route ~= "decoy" and e.route ~= "proxy" and e.response and e.response.status ~= 200
          and e.response.status ~= 404, who .. " " .. mode .. ": want honest 429/403, " .. show(e))
      end
      local m = pipeline.decide(case[2], comp, ctx("monitor"))
      c.check(m.route == "proxy" and m.action == "log", who .. " monitor: want proxy/log, " .. show(m))
    end
    local ch = comp.apps.by_id.hub
    for _, p in ipairs({ "/checkout/42", "/o/" .. TOKEN, "/o/" .. TOKEN .. "/refund-address", "/o/" .. TOKEN .. "/cancel" }) do
      c.check(apps.never_deceive(ch, p), rel .. ": apps.never_deceive(hub, " .. label_path(p) .. ")")
    end
  end
  c.done()
end

-- Control for the test above: the same validated match on an ordinary public page does get a decoy, so
-- the honest 429 there comes from never_deceive and not from the rule or the harness.
function T.control_validated_match_on_plain_public_page_gets_a_decoy(t)
  for _, rel in ipairs(REGISTRIES) do
    local comp, _, host = compiled(t, rel, VALIDATED_RULES, function(h) h.mode = nil end)
    local d = pipeline.decide(req(host, "GET", "/shop?q=" .. MARKER), comp, ctx("deceive"))
    t.eq(d.route, "decoy", rel .. " /shop deceive route")
    t.eq(d.never_deceive, false, rel .. " /shop never_deceive")
  end
end

local DENIED = { "/admin", "/admin/users", "/api/v1", "/api/v1/orders", "/internal", "/internal/",
                 "/internal/payments/notify", "/o", "/ox/" .. TOKEN, "/checkoutx", "/checkoutx/42", "/checkout",
                 "/o/../admin", "/o/" .. TOKEN .. "/../../internal/x", "/checkout/%2e%2e/api/v1",
                 "/O/../ADMIN", "/%6f/%2e%2e/internal" }

function T.shipped_registry_still_denies_admin_internal_and_near_misses(t)
  local c = collector()
  for _, rel in ipairs(REGISTRIES) do
    local comp, _, host = compiled(t, rel)
    for _, path in ipairs(DENIED) do
      for _, mode in ipairs(MODES) do
        for _, method in ipairs({ "GET", "POST" }) do
          local d = pipeline.decide(req(host, method, path, method == "POST" and ("csrf_token=" .. CSRF) or nil),
                                    comp, ctx(mode))
          c.check(d.app == "hub" and d.route == "deny" and d.upstream == nil and d.response
            and d.response.status == 404, rel .. " " .. mode .. " " .. method .. " " .. label_path(path)
            .. ": want deny/404, " .. show(d))
        end
      end
    end
  end
  c.done()
end

-- Defence in depth (spec 05 section 2.1): /internal is denied by deny_paths, not only because it is
-- outside public_paths (an empty public_paths list would mean "no restriction").
function T.shipped_registry_lists_internal_in_deny_paths(t)
  local c = collector()
  for _, rel in ipairs(REGISTRIES) do
    local hub = compiled(t, rel).apps.by_id.hub
    for _, p in ipairs({ "/internal", "/internal/", "/internal/payments/notify", "/INTERNAL/x" }) do
      c.check(apps.path_denied(hub, p), rel .. ": apps.path_denied(hub, " .. p .. ")")
    end
  end
  c.done()
end

-- The shipped ruleset on its own: none of the clean checkout requests above matches any rule, so the
-- routing results come from the registry and not from a stray rule match.
function T.clean_checkout_requests_match_no_shipped_rule(t)
  local rs = assert(core.load(read_json(t, "rules/core.json")))
  for _, case in ipairs(checkout_requests("shop.example.com")) do
    local matches = core.inspect(case[2], rs, { app = "hub" })
    t.eq(#matches, 0, case[1] .. " rule matches")
  end
end

return T
