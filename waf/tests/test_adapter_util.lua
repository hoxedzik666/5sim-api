-- waf.adapter_util and waf.ngx_redis (adapter-side helpers) with fake stores and a fake Redis client.
local util = require "waf.adapter_util"
local nr = require "waf.ngx_redis"
local json = require "waf.json"
local T = {}

-- Fake ngx.shared.DICT: get/set/add/delete/incr(init, init_ttl)/llen/rpush/lpush/lpop.
local function dict(opts)
  opts = opts or {}
  local d = { data = {}, ttl = {}, lists = {}, calls = 0 }
  function d:get(k) return self.data[k] end
  function d:set(k, v, ttl) if opts.fail then return nil, "no memory" end self.data[k] = v; self.ttl[k] = ttl; return true end
  function d:add(k, v, ttl)
    if opts.fail then return nil, "no memory" end
    if self.data[k] ~= nil then return false, "exists" end
    self.data[k] = v; self.ttl[k] = ttl; return true
  end
  function d:delete(k) self.data[k] = nil; return true end
  function d:incr(k, by, init, init_ttl)
    if opts.fail then return nil, "no memory" end
    local v = self.data[k]
    if v == nil then
      if init == nil then return nil, "not found" end
      v = init; self.ttl[k] = init_ttl
    end
    v = v + by; self.data[k] = v; return v
  end
  local function list(self, k) self.lists[k] = self.lists[k] or {}; return self.lists[k] end
  function d:llen(k) return #list(self, k) end
  function d:rpush(k, v) if opts.fail then return nil, "no memory" end local l = list(self, k); l[#l + 1] = v; return #l end
  function d:lpush(k, v) local l = list(self, k); table.insert(l, 1, v); return #l end
  function d:lpop(k) local l = list(self, k); if #l == 0 then return nil end return table.remove(l, 1) end
  return d
end

function T.ip_untrusted_rules(t)
  t.eq(util.ip_untrusted("198.51.100.7", "172.30.0.10", "198.51.100.7"), false, "realip applied")
  t.eq(util.ip_untrusted("172.30.0.10", "172.30.0.10", "198.51.100.7"), true, "realip did not apply")
  t.eq(util.ip_untrusted("198.51.100.7", "172.30.0.10", nil), true, "no header")
  t.eq(util.ip_untrusted("198.51.100.7", "172.30.0.10", ""), true, "empty header")
  t.eq(util.ip_untrusted("198.51.100.7", "172.30.0.10", { "a", "b" }), true, "repeated header")
  t.eq(util.ip_untrusted(nil, "172.30.0.10", "x"), true)
  t.eq(util.ip_untrusted("198.51.100.7", nil, "x"), true)
end

function T.client_key_matches_reputation_key(t)
  t.eq(util.client_key("198.51.100.7"), "198.51.100.7")
  t.eq(util.client_key("2001:db8:1:2:3:4:5:6"), "2001:db8:1:2::/64")
  t.eq(util.client_key("not-an-ip"), nil)
end

function T.queue_is_bounded_and_fifo(t)
  local q = dict()
  t.ok(util.queue_push(q, "e", "a", 2))
  t.ok(util.queue_push(q, "e", "b", 2))
  local ok, err = util.queue_push(q, "e", "c", 2)
  t.eq(ok, nil); t.eq(err, "queue_full")
  local items = util.queue_pop(q, "e", 10)
  t.eq(#items, 2); t.eq(items[1], "a"); t.eq(items[2], "b")
  t.eq(#util.queue_pop(q, "e", 10), 0)
end

function T.queue_push_reports_store_errors(t)
  local ok, err = util.queue_push(dict({ fail = true }), "e", "a", 10)
  t.eq(ok, nil); t.eq(err, "no memory")
  local ok2, err2 = util.queue_push(nil, "e", "a", 10)
  t.eq(ok2, nil); t.ok(err2)
end

function T.requeue_keeps_order_and_bound(t)
  local q = dict()
  util.queue_push(q, "e", "z", 10)
  t.eq(util.queue_requeue(q, "e", { "a", "b", "c" }, 10), 0)
  local items = util.queue_pop(q, "e", 10)
  t.eq(table.concat(items, ","), "a,b,c,z")
  -- room for 2 of 3: the newest of the batch is dropped
  util.queue_push(q, "e", "z", 3)
  t.eq(util.queue_requeue(q, "e", { "a", "b", "c" }, 3), 1)
  t.eq(table.concat(util.queue_pop(q, "e", 10), ","), "a,b,z")
end

function T.payload_push_once_per_interval(t)
  local q = dict()
  t.eq(util.payload_push_due(q, "91977be4", 60), true, "first push")
  t.eq(util.payload_push_due(q, "91977be4", 60), false, "within the interval")
  t.eq(q.ttl["pp:91977be4"], 60)
  t.eq(util.payload_push_due(q, "../x", 60), false, "invalid id")
  q.data["pp:91977be4"] = nil                      -- marker expired
  t.eq(util.payload_push_due(q, "91977be4", 60), true)
end

function T.payload_entry_keeps_contract_fields_only(t)
  local raw = json.encode({ id = "91977be4", h2 = "deadbeef", rule = "WAF-1001", category = "sqli", target = "args",
    app = "hub", stage = "validated", first = 1, last = 2, count = 3, excerpt_b64 = "eA==", display = "x",
    ips = setmetatable({ "198.51.100.7" }, json.array_mt), extra = "no" })
  local out = util.payload_entry(raw, json.decode, json.encode)
  local e = json.decode(out)
  t.eq(e.h2, nil, "check hash stripped (event-sink rejects unknown fields)")
  t.eq(e.extra, nil)
  t.eq(e.id, "91977be4"); t.eq(e.count, 3); t.eq(e.ips[1], "198.51.100.7")
  t.eq(util.payload_entry(nil, json.decode, json.encode), nil)
  t.eq(util.payload_entry("not json", json.decode, json.encode), nil)
  t.eq(util.payload_entry(json.encode({ id = "x" }), json.decode, json.encode), nil, "count required")
end

function T.tarpit_slots_are_strictly_bounded(t)
  local s = dict()
  local a = util.tarpit_enter(s, "198.51.100.7", 3, 2)
  local b = util.tarpit_enter(s, "198.51.100.7", 3, 2)
  t.ok(a and b)
  t.eq(util.tarpit_enter(s, "198.51.100.7", 3, 2), nil, "per-IP cap")
  t.eq(s.data["g"], 2, "global counter undone after a per-IP refusal")
  local c = util.tarpit_enter(s, "198.51.100.8", 3, 2)
  t.ok(c)
  t.eq(util.tarpit_enter(s, "198.51.100.9", 3, 2), nil, "global cap")
  t.eq(s.data["ip:198.51.100.9"], nil, "no per-IP slot taken when the global cap refuses")
  local g, ip = util.tarpit_counts(s, "198.51.100.7")
  t.eq(g, 3); t.eq(ip, 2)
  util.tarpit_leave(s, a); util.tarpit_leave(s, b); util.tarpit_leave(s, c)
  t.eq(s.data["g"], nil, "counter deleted at zero")
  t.eq(s.data["ip:198.51.100.7"], nil)
  t.eq(s.ttl["g"], util.TARPIT_KEY_TTL, "safety TTL on creation")
end

function T.tarpit_without_store_or_on_errors_never_sleeps(t)
  t.eq(util.tarpit_enter(nil, "x", 3, 2), nil)
  t.eq(util.tarpit_enter(dict({ fail = true }), "x", 3, 2), nil)
  local g, ip = util.tarpit_counts(nil, "x")
  t.eq(g, nil); t.eq(ip, nil)
  util.tarpit_leave(nil, { ck = "x" })            -- no error
end

function T.log_budget_per_second(t)
  local st = {}
  t.eq(util.log_allowed(st, 100.1, 2), true)
  t.eq(util.log_allowed(st, 100.5, 2), true)
  t.eq(util.log_allowed(st, 100.9, 2), false)
  t.eq(st.suppressed, 1)
  t.eq(util.log_allowed(st, 101.0, 2), true)
end

function T.event_wanted_rules(t)
  t.eq(util.event_wanted({ action = "allow", matches = {}, signals = {} }), false)
  t.eq(util.event_wanted({ action = "log", matches = {}, signals = {} }), true)
  t.eq(util.event_wanted({ action = "deceive", matches = {}, signals = {} }), true)
  t.eq(util.event_wanted({ action = "allow", matches = { {} }, signals = {} }), true)
  t.eq(util.event_wanted({ action = "allow", matches = {}, signals = {}, ratelimited = true }), true)
  t.eq(util.event_wanted({ action = "allow", matches = {}, signals = { "404-burst" } }), true)
  t.eq(util.event_wanted({ action = "allow", matches = {}, signals = {}, fallback = true }), true)
  t.eq(util.event_wanted(nil), false)
end

function T.response_headers_allow_list(t)
  local allowed = { ["cache-control"] = "Cache-Control", ["retry-after"] = "Retry-After",
                    ["x-content-type-options"] = "X-Content-Type-Options" }
  local out = util.response_headers({ ["Content-Type"] = "text/html", ["Cache-Control"] = "no-store",
    ["Set-Cookie"] = "a=b", Location = "https://x.invalid/", ["X-Content-Type-Options"] = "nosniff",
    ["Retry-After"] = "30\r\nX-Evil: 1" }, allowed, { ["x-content-type-options"] = true })
  local got = {}
  for _, h in ipairs(out) do got[h[1]] = h[2] end
  t.eq(got["Content-Type"], "text/html")
  t.eq(got["Cache-Control"], "no-store")
  t.eq(got["Set-Cookie"], nil); t.eq(got["Location"], nil)
  t.eq(got["X-Content-Type-Options"], nil, "skipped: the server adds it")
  t.eq(got["Retry-After"], nil, "control characters refused")
end

function T.content_length_is_strict(t)
  t.eq(util.content_length("123"), 123)
  t.eq(util.content_length("0"), 0)
  t.eq(util.content_length("-1"), nil)
  t.eq(util.content_length("12a"), nil)
  t.eq(util.content_length({ "1", "2" }), nil, "repeated header")
  t.eq(util.content_length(string.rep("9", 16)), nil)
end

function T.unknown_upstreams_listed(t)
  local apps = { by_id = { hub = { upstream = "hub_shop" }, shop2 = { upstream = "missing" } } }
  local out = util.unknown_upstreams(apps, { hub_shop = true })
  t.eq(#out, 1); t.eq(out[1], "shop2")
  t.eq(#util.unknown_upstreams(apps, nil), 0)
end

function T.strip_line(t)
  t.eq(util.strip_line("secret\r\n"), "secret")
  t.eq(util.strip_line(nil), nil)
end

-- Fake lua-resty-redis ---------------------------------------------------------------------------
local NULL = {}
local function fake_redis(opts)
  opts = opts or {}
  local log = {}
  local R = { log = log }
  function R.new() -- called as redis:new()
    local c = { reused = opts.reused or 0, pipe = nil }
    function c:set_timeouts() end
    function c:connect(host, port, o)
      log[#log + 1] = "connect " .. host .. ":" .. port .. " pool=" .. o.pool
      if opts.connect_fail then return nil, "connection refused" end
      return true
    end
    function c:get_reused_times() return self.reused end
    function c:auth(user, pw)
      log[#log + 1] = "auth " .. tostring(user) .. (pw and " ***" or "")
      if opts.auth_fail then return nil, "WRONGPASS invalid username-password pair or user is disabled." end
      return "OK"
    end
    function c:close() log[#log + 1] = "close" end
    function c:set_keepalive() log[#log + 1] = "keepalive"; return true end
    function c:get(k) if opts.get_err then return nil, "timeout" end return opts.value or NULL end
    function c:init_pipeline() self.pipe = {} end
    function c:xadd(...) self.pipe[#self.pipe + 1] = { ... } end
    function c:commit_pipeline()
      if opts.commit_fail then return nil, "closed" end
      local res = {}
      for i, cmd in ipairs(self.pipe) do
        log[#log + 1] = table.concat({ cmd[1], cmd[2], cmd[3], tostring(cmd[4]), cmd[5], cmd[6] }, " ")
        if opts.noperm_at == i then res[i] = { false, "NOPERM this user has no permissions" }
        else res[i] = "1-" .. i end
      end
      return res
    end
    return c
  end
  return R
end

function T.redis_connect_auths_fresh_connections_only(t)
  local R = fake_redis()
  local cfg = { host = "waf-redis", port = 6379, user = "gateway", password = "pw" }
  local red = assert(nr.connect(cfg, R))
  t.eq(R.log[1], "connect waf-redis:6379 pool=waf_gw:gateway@waf-redis:6379")
  t.eq(R.log[2], "auth gateway ***")
  local R2 = fake_redis({ reused = 3 })
  assert(nr.connect(cfg, R2))
  t.eq(#R2.log, 1, "pooled connection is not re-authenticated")
  nr.release(red, cfg)
end

function T.redis_errors_never_contain_the_password(t)
  local cfg = { host = "waf-redis", user = "gateway", password = "s3cr3t-value" }
  local red, err = nr.connect(cfg, fake_redis({ auth_fail = true }))
  t.eq(red, nil)
  t.ok(err:find("redis: auth:", 1, true))
  t.ok(not err:find("s3cr3t", 1, true))
  local red2, err2 = nr.connect(cfg, fake_redis({ connect_fail = true }))
  t.eq(red2, nil); t.ok(err2:find("connect", 1, true))
  t.eq((nr.connect({ host = "" }, fake_redis())), nil)
  t.eq((nr.connect(cfg, nil)), nil)
end

function T.redis_get_maps_null_and_errors(t)
  local red = fake_redis().new()
  t.eq(nr.get(red, "waf:config:current", NULL), nil)
  local v = fake_redis({ value = "{}" }).new()
  t.eq(nr.get(v, "k", NULL), "{}")
  local e = fake_redis({ get_err = true }).new()
  local val, err = nr.get(e, "k", NULL)
  t.eq(val, nil); t.ok(err:find("timeout", 1, true))
end

function T.redis_xadd_batch_counts_and_connection_errors(t)
  local R = fake_redis({ noperm_at = 2 })
  local red = R.new()
  local res = nr.xadd_batch(red, "waf:events", 1000000, "e", { "a", "b", "c" })
  t.eq(res.sent, 2); t.eq(res.failed, 1); t.ok(res.cmd_err:find("NOPERM", 1, true))
  t.eq(R.log[1], "waf:events MAXLEN ~ 1000000 * e")
  local res2 = nr.xadd_batch(fake_redis({ commit_fail = true }).new(), "waf:events", 10, "e", { "a" })
  t.ok(res2.conn_err); t.eq(res2.sent, 0)
  t.eq(nr.xadd_batch(red, "waf:events", 10, "e", {}).sent, 0)
end

return T
