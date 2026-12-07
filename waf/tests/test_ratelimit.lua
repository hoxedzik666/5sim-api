local rl = require "waf.ratelimit"
local T = {}
local function store()
  local d = { data = {} }
  function d:incr(k, v, init) self.data[k] = (self.data[k] or init) + v; return self.data[k] end
  function d:get(k) return self.data[k] end
  return d
end
function T.limit(t)
  local st = store()
  for _ = 1, 3 do t.eq((rl.check(st, "k", 3, 60)), true) end
  local allowed, count = rl.check(st, "k", 3, 60); t.eq(allowed, false); t.eq(count, 4)
end
function T.fails_open_with_error(t)
  local st = { incr = function() return nil, "no memory" end }
  local allowed, count, err = rl.check(st, "k", 1, 1); t.eq(allowed, true); t.eq(count, 0); t.eq(err, "no memory")
end
function T.bad_args(t) t.raises(function() rl.check(store(), "k", 0, 60) end, "positive") end
function T.behavior(t)
  local st, cfg = store(), { window = 60, flagged = 2, score = 7 }
  t.eq(rl.behavior_bonus(st, "ip", cfg), 0)
  rl.mark_flagged(st, "ip", cfg); rl.mark_flagged(st, "ip", cfg)
  t.eq(rl.behavior_bonus(st, "ip", cfg), 7)
  t.eq(rl.behavior_bonus(nil, "ip", cfg), 0)
end
return T
