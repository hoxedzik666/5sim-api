-- waf-redis client for the gateway (contract section 4): AUTH as the ACL user `gateway`,
-- GET waf:config:current, XADD to waf:events / waf:payloads. Nothing else is allowed by the ACL.
-- Runs only from worker 0's timer (cosockets are unavailable in init, init_worker, log, header and body
-- filters). The client library is injected (`opts.redis` = lua-resty-redis module) so the batching
-- and error handling are unit-tested with a fake (waf/tests/test_adapter_util.lua).
--
--   connect(cfg, redis) -> red | nil, err     cfg = { host, port, user, password, pool_size, timeouts }
--                                             AUTH only on a fresh connection (pooled ones are
--                                             already authenticated); err never contains the password
--   release(red, cfg)                         back to the keepalive pool
--   get(red, key, null) -> value | nil, err   nil without err when the key does not exist
--   xadd_batch(red, stream, maxlen, field, values) -> result
--       result = { sent = n, failed = n (per-command errors, dropped), conn_err = string | nil }
--       conn_err set -> nothing is known to be sent: the caller re-queues `values` and closes `red`
local M = {}

M.DEFAULT_PORT = 6379
M.TIMEOUTS = { connect = 500, send = 1000, read = 2000 }   -- ms; a hung Redis never stalls the timer long
M.POOL_SIZE = 2
M.KEEPALIVE_MS = 30000
M.MAX_ERR = 120

local function short(err)
  local s = tostring(err or "error")
  s = s:gsub("[%c]", " ")
  if #s > M.MAX_ERR then s = s:sub(1, M.MAX_ERR) end
  return s
end
M.short = short

function M.connect(cfg, redis)
  if type(cfg) ~= "table" or type(cfg.host) ~= "string" or cfg.host == "" then return nil, "redis: not configured" end
  if type(redis) ~= "table" or type(redis.new) ~= "function" then return nil, "redis: client library unavailable" end
  local red, nerr = redis:new()
  if not red then return nil, "redis: new failed: " .. short(nerr) end
  local t = type(cfg.timeouts) == "table" and cfg.timeouts or M.TIMEOUTS
  if red.set_timeouts then red:set_timeouts(t.connect, t.send, t.read) end
  local port = tonumber(cfg.port) or M.DEFAULT_PORT
  local ok, err = red:connect(cfg.host, port, {
    pool = "waf_gw:" .. tostring(cfg.user or "") .. "@" .. cfg.host .. ":" .. port,
    pool_size = cfg.pool_size or M.POOL_SIZE })
  if not ok then return nil, "redis: connect: " .. short(err) end
  local reused = red.get_reused_times and red:get_reused_times() or 0
  if (reused == nil or reused == 0) and type(cfg.password) == "string" and cfg.password ~= "" then
    local aok, aerr
    if type(cfg.user) == "string" and cfg.user ~= "" then aok, aerr = red:auth(cfg.user, cfg.password)
    else aok, aerr = red:auth(cfg.password) end
    if not aok then
      if red.close then red:close() end
      return nil, "redis: auth: " .. short(aerr)
    end
  end
  return red
end

function M.release(red, cfg)
  if not red then return end
  local pool = type(cfg) == "table" and cfg.pool_size or M.POOL_SIZE
  local ok = red.set_keepalive and red:set_keepalive(M.KEEPALIVE_MS, pool)
  if not ok and red.close then red:close() end
end

function M.get(red, key, null)
  local v, err = red:get(key)
  if v == nil then return nil, "redis: get: " .. short(err) end
  if v == null or (null == nil and type(v) ~= "string") then return nil end
  if type(v) ~= "string" then return nil end
  return v
end

function M.xadd_batch(red, stream, maxlen, field, values)
  local res = { sent = 0, failed = 0 }
  if #values == 0 then return res end
  red:init_pipeline(#values)
  for i = 1, #values do
    red:xadd(stream, "MAXLEN", "~", maxlen, "*", field, values[i])
  end
  local results, err = red:commit_pipeline()
  if not results then
    res.conn_err = "redis: xadd " .. stream .. ": " .. short(err)
    return res
  end
  for i = 1, #values do
    local r = results[i]
    if type(r) == "string" then res.sent = res.sent + 1
    else
      res.failed = res.failed + 1
      if not res.cmd_err and type(r) == "table" and r[1] == false then res.cmd_err = short(r[2]) end
    end
  end
  return res
end

return M
