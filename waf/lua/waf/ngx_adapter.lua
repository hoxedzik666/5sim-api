-- OpenResty glue. Phases (see waf/conf/waf.conf):
--   init_by_lua_block    { require("waf.ngx_adapter").init("/etc/openresty/waf/rules/core.json") }
--   access_by_lua_block  { require("waf.ngx_adapter").access() }
--   log_by_lua_block     { require("waf.ngx_adapter").log() }
-- Not unit-tested outside OpenResty (no ngx here); it only moves data between ngx and waf.core.
-- luacheck: globals ngx
local core = require "waf.core"
local scoring = require "waf.scoring"
local event = require "waf.event"

local ok_cjson, cjson = pcall(require, "cjson.safe")
local json = ok_cjson and cjson or require "waf.json"

local M = { compiled = nil, mode = "monitor", inspect_body = false, max_body = 65536 }

local function read_file(path)
  local f, err = io.open(path, "rb")
  if not f then return nil, err end
  local data = f:read("*a")
  f:close()
  return data
end

-- init phase (master): load and validate rules once; a broken ruleset stops startup loudly.
function M.init(rules_path, opts)
  opts = opts or {}
  local data = assert(read_file(rules_path))
  local decoded, err = json.decode(data)
  if not decoded then error("waf: cannot parse " .. rules_path .. ": " .. tostring(err)) end
  local compiled, errs = core.load(decoded)
  if not compiled then error("waf: invalid ruleset " .. rules_path .. ": " .. table.concat(errs, "; ")) end
  for _, r in ipairs(compiled.rules) do
    if r.operator == "regex" then  -- compile every PCRE once at startup: a bad regex must fail loudly
      local _, _, rerr = ngx.re.find("", r.value, "jo")
      if rerr then error("waf: invalid regex in " .. r.id .. ": " .. rerr) end
    end
  end
  M.compiled = compiled
  M.mode = opts.mode or os.getenv("WAF_MODE") or "monitor"
  if not scoring.MODES[M.mode] then
    -- fail loudly at startup: an unknown mode would otherwise raise on every request and fail open
    error("waf: invalid WAF_MODE " .. tostring(M.mode) .. " (monitor, challenge or enforce)")
  end
  M.inspect_body = opts.inspect_body or false
  M.max_body = tonumber(opts.max_body) or 65536 -- bodies larger than this (or spooled to disk) are not inspected
  M.ratelimit = opts.ratelimit -- { limit = 300, window = 60 } or nil
end

local function request_table()
  local args = ngx.req.get_uri_args(100)
  local headers = ngx.req.get_headers(60)
  local body
  if M.inspect_body then
    ngx.req.read_body()
    local data = ngx.req.get_body_data()
    if data and #data <= M.max_body then body = data end
  end
  return { method = ngx.req.get_method(), uri = ngx.var.request_uri, args = args, headers = headers,
           client_ip = ngx.var.remote_addr, host = ngx.var.host, body = body }
end

function M.access()
  if not M.compiled then
    ngx.log(ngx.ERR, "waf: ruleset not loaded, passing request (fail-open)")
    return
  end
  local request = request_table()
  local ok, decision = pcall(core.evaluate, request, M.compiled, {
    mode = M.mode, ratelimit = M.ratelimit,
    stores = { ratelimit = ngx.shared.waf_ratelimit, behavior = ngx.shared.waf_behavior },
  })
  if not ok then
    ngx.log(ngx.ERR, "waf: evaluation error, passing request: ", decision)
    return
  end
  if decision.store_error then
    ngx.log(ngx.ERR, "waf: rate-limit store error, request counted as allowed: ", decision.store_error)
  end
  ngx.ctx.waf = { request = request, decision = decision }
  if decision.action == "block" then
    return ngx.exit(ngx.HTTP_FORBIDDEN)
  elseif decision.action == "challenge" then
    -- Placeholder until a challenge provider is chosen (ADR needed): refuse with 429 + Retry-After.
    ngx.header["Retry-After"] = "30"
    return ngx.exit(429)
  end
end

function M.log()
  local w = ngx.ctx.waf
  if not w or (#w.decision.matches == 0 and not w.decision.ratelimited) then return end
  local e = event.build(w.request, w.decision, { ts = ngx.now(), request_id = ngx.var.request_id,
    array_mt = ok_cjson and cjson.empty_array_mt or json.array_mt })
  e.status = ngx.status
  ngx.log(ngx.WARN, event.PREFIX, json.encode(e))
end

return M
