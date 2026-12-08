-- Pure helpers for waf.ngx_adapter (no ngx calls), unit-tested with fake stores in
-- waf/tests/test_adapter_util.lua. Stores are ngx.shared.DICT-like objects (method calls with `:`).
--
--   ip_untrusted(remote_addr, realip_remote_addr, cf_connecting_ip) -> bool
--     true when real-IP resolution did not apply (INFRA_V2 4 step 2): the CF-Connecting-IP header is
--     missing, or nginx's realip module left the address unchanged (connection not from the trusted
--     proxy, or an unparsable header value).
--   client_key(ip) -> "<ipv4>" | "<4 hextets>::/64" | nil   same key as decision.client_key
--
--   Bounded queues on a shared dict list (lua-nginx-module >= 0.10.6: llen/rpush/lpush/lpop):
--   queue_push(store, key, value, max) -> true | nil, err        err "queue_full" at max entries
--   queue_pop(store, key, n) -> { values }                        oldest first, at most n
--   queue_requeue(store, key, values, max) -> dropped             puts values back at the head (order kept)
--   payload_push_due(store, id, interval) -> bool                 first push now, then at most once per
--                                                                  interval per id ("pp:<id>" marker)
--   payload_entry(raw, decode, encode) -> json | nil              contract section 4 fields only
--
--   Tarpit slots (global and per client, both bounded; INFRA_V2 6.4):
--   tarpit_counts(store, ck) -> active, ip_active                 nil, nil without a store
--   tarpit_enter(store, ck, cap, per_ip) -> token | nil           strict bound: incr first, undo when over
--   tarpit_leave(store, token)                                     decrement (adapter: log phase, so a
--                                                                  client abort still releases the slot)
--
--   log_allowed(state, now, per_second) -> bool                   per-worker log line budget
--   event_wanted(decision) -> bool                                which requests produce an event
--   response_headers(headers, allowed, skip) -> { {name, value} } allow-list filter for decoy responses
--   content_length(v) -> integer | nil                            strict decimal Content-Length
--   unknown_upstreams(apps, known) -> { app_id }                  apps whose upstream nginx does not define
--   strip_line(s) -> s                                            secret file value without CR/LF
local reputation = require "waf.reputation"

local M = {}

local sub, match, gsub = string.sub, string.match, string.gsub

M.TARPIT_KEY_TTL = 300          -- safety TTL so a slot leaked by a crashed worker frees itself
M.PAYLOAD_FIELDS = { "id", "rule", "category", "target", "app", "stage", "first", "last", "count",
                     "excerpt_b64", "display", "ips" }
M.MAX_PAYLOAD_ENTRY = 8192      -- event-sink MAX_PAYLOAD_BYTES

function M.ip_untrusted(remote_addr, realip_remote_addr, cf_connecting_ip)
  if type(cf_connecting_ip) == "table" then return true end          -- repeated header: never trusted
  if type(cf_connecting_ip) ~= "string" or cf_connecting_ip == "" then return true end
  if type(remote_addr) ~= "string" or remote_addr == "" then return true end
  if type(realip_remote_addr) ~= "string" or realip_remote_addr == remote_addr then return true end
  return false
end

function M.client_key(ip)
  local key = reputation.key(ip)
  if not key then return nil end
  return sub(key, #reputation.KEY_PREFIX + 1)
end

-- Queues -------------------------------------------------------------------------------------------
local function scall(store, method, ...)
  if store == nil then return nil, "no store" end
  local found, fn = pcall(function() return store[method] end)
  if not found or type(fn) ~= "function" then return nil, "store has no " .. method end
  local ok, v, err = pcall(fn, store, ...)
  if not ok then return nil, method .. " failed" end
  return v, err
end
M.scall = scall

function M.queue_push(store, key, value, max)
  local n, err = scall(store, "llen", key)
  if n == nil and err then return nil, err end
  if type(n) == "number" and n >= max then return nil, "queue_full" end
  local len, perr = scall(store, "rpush", key, value)
  if not len then return nil, perr or "rpush failed" end
  return true
end

function M.queue_pop(store, key, n)
  local out = {}
  for _ = 1, n do
    local v = scall(store, "lpop", key)
    if v == nil then break end
    out[#out + 1] = v
  end
  return out
end

function M.queue_requeue(store, key, values, max)
  local n = scall(store, "llen", key)
  local room = max - (type(n) == "number" and n or 0)
  local keep = math.max(0, math.min(#values, room))
  -- newest of the batch dropped first; the remainder goes back to the head in its original order
  for i = keep, 1, -1 do
    if not scall(store, "lpush", key, values[i]) then return #values - (keep - i) end
  end
  return #values - keep
end

function M.payload_push_due(store, id, interval)
  if type(id) ~= "string" or not match(id, "^%x+$") or #id > 16 then return false end
  local ok, err = scall(store, "add", "pp:" .. id, true, interval)
  if ok then return true end
  return false, err ~= "exists" and err or nil
end

function M.payload_entry(raw, decode, encode)
  if type(raw) ~= "string" or raw == "" then return nil end
  local ok, e = pcall(decode, raw)
  if not ok or type(e) ~= "table" then return nil end
  local out = {}
  for _, k in ipairs(M.PAYLOAD_FIELDS) do out[k] = e[k] end
  if type(out.id) ~= "string" or type(out.count) ~= "number" then return nil end
  local ok_enc, s = pcall(encode, out)
  if not ok_enc or type(s) ~= "string" or #s > M.MAX_PAYLOAD_ENTRY then return nil end
  return s
end

-- Tarpit ------------------------------------------------------------------------------------------
function M.tarpit_counts(store, ck)
  if store == nil then return nil, nil end
  local g = scall(store, "get", "g")
  local ip = ck and scall(store, "get", "ip:" .. ck) or 0
  return type(g) == "number" and g or 0, type(ip) == "number" and ip or 0
end

local function dec(store, key)
  local v = scall(store, "incr", key, -1, 0)
  if type(v) == "number" and v <= 0 then scall(store, "delete", key) end
end

function M.tarpit_enter(store, ck, cap, per_ip)
  if store == nil or type(cap) ~= "number" or cap < 1 then return nil end
  local g = scall(store, "incr", "g", 1, 0, M.TARPIT_KEY_TTL)
  if type(g) ~= "number" then return nil end
  if g > cap then dec(store, "g"); return nil end
  if ck then
    local key = "ip:" .. ck
    local n = scall(store, "incr", key, 1, 0, M.TARPIT_KEY_TTL)
    if type(n) ~= "number" then dec(store, "g"); return nil end
    if n > per_ip then dec(store, key); dec(store, "g"); return nil end
  end
  return { ck = ck }
end

function M.tarpit_leave(store, token)
  if store == nil or type(token) ~= "table" then return end
  if token.ck then dec(store, "ip:" .. token.ck) end
  dec(store, "g")
end

-- Logging and events ------------------------------------------------------------------------------
function M.log_allowed(state, now, per_second)
  local sec = math.floor(now)
  if state.sec ~= sec then state.sec, state.n = sec, 0 end
  if state.n >= per_second then
    state.suppressed = (state.suppressed or 0) + 1
    return false
  end
  state.n = state.n + 1
  return true
end

function M.event_wanted(d)
  if type(d) ~= "table" then return false end
  return (type(d.matches) == "table" and #d.matches > 0) or d.ratelimited == true
    or (d.action ~= nil and d.action ~= "allow") or (type(d.signals) == "table" and #d.signals > 0)
    or d.fallback == true
end

-- Decoy response headers -----------------------------------------------------------------------------
-- allowed: lowercase name -> canonical name (waf.deception.ALLOWED_HEADERS); Content-Type is always
-- allowed; skip: lowercase names the server already adds with add_header (no duplicates).
function M.response_headers(headers, allowed, skip)
  local out = {}
  if type(headers) ~= "table" then return out end
  local names = {}
  for name in pairs(headers) do
    if type(name) == "string" then names[#names + 1] = name end
  end
  table.sort(names)
  for _, name in ipairs(names) do
    local v = headers[name]
    local lname = string.lower(name)
    local canon = lname == "content-type" and "Content-Type" or (allowed and allowed[lname])
    if canon and not (skip and skip[lname]) and type(v) == "string" and #v <= 256 and not match(v, "[%c]") then
      out[#out + 1] = { canon, v }
    end
  end
  return out
end

function M.content_length(v)
  if type(v) ~= "string" or #v > 15 or not match(v, "^%d+$") then return nil end
  return tonumber(v)
end

function M.unknown_upstreams(apps, known)
  local out = {}
  if type(apps) ~= "table" or type(apps.by_id) ~= "table" or type(known) ~= "table" then return out end
  local ids = {}
  for id in pairs(apps.by_id) do ids[#ids + 1] = id end
  table.sort(ids)
  for _, id in ipairs(ids) do
    local app = apps.by_id[id]
    if type(app) == "table" and not known[app.upstream] then out[#out + 1] = id end
  end
  return out
end

function M.strip_line(s)
  if type(s) ~= "string" then return nil end
  return (gsub(s, "[\r\n]", ""))
end

return M
