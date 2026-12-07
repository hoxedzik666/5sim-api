-- Fixed-window counters on an ngx.shared.DICT-compatible store (incr(key, value, init, init_ttl)).
-- init_ttl needs lua-nginx-module >= 0.10.12; tests pass a fake store with the same signature.
local M = {}

-- check(store, key, limit, window) -> allowed (bool), count (number) ; fails open on store errors
-- but reports the error so it reaches the WAF event and the error log.
function M.check(store, key, limit, window)
  if type(limit) ~= "number" or limit < 1 or type(window) ~= "number" or window < 1 then
    error("ratelimit: limit and window must be positive numbers")
  end
  local count, err = store:incr(key, 1, 0, window)
  if not count then return true, 0, err end
  return count <= limit, count
end

-- Behavioural score: clients with many flagged requests in a window get a bonus on later requests.
function M.behavior_bonus(store, client_key, cfg)
  if not (store and cfg) then return 0 end
  local count = store:get("flagged:" .. client_key) or 0
  if count >= cfg.flagged then return cfg.score end
  return 0
end

function M.mark_flagged(store, client_key, cfg)
  if store and cfg then store:incr("flagged:" .. client_key, 1, 0, cfg.window) end
end

return M
