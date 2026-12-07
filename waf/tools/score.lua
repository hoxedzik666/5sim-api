-- Run the WAF engine over fixtures or one request sample and print JSON results.
-- Used by `aie waf score-test|fp-report|analyze`; runnable directly:
--   luajit waf/tools/score.lua --rules waf/rules/core.json --fixtures waf/fixtures/attacks.json [--mode monitor]
--   luajit waf/tools/score.lua --rules waf/rules/core.json --request sample.json
-- Exit codes: 0 ok, 2 bad arguments or input. Never makes network calls.
local here = (arg[0]:match("^(.*)/tools/[^/]+$") or ".")
package.path = here .. "/lua/?.lua;" .. package.path

local core = require "waf.core"
local json = require "waf.json"

local function fail(msg)
  io.stderr:write("score.lua: ", msg, "\n")
  os.exit(2)
end

local opts = { mode = "monitor" }
local i = 1
while i <= #arg do
  local k, v = arg[i], arg[i + 1]
  if k == "--rules" or k == "--fixtures" or k == "--request" or k == "--mode" then
    if not v then fail("missing value for " .. k) end
    opts[k:sub(3)] = v
    i = i + 2
  else
    fail("unknown argument " .. tostring(k))
  end
end
if not opts.rules or not (opts.fixtures or opts.request) then
  fail("usage: score.lua --rules FILE (--fixtures FILE | --request FILE) [--mode monitor|challenge|enforce]")
end

local function load(path)
  local f, err = io.open(path, "rb")
  if not f then fail("cannot open " .. path .. ": " .. tostring(err)) end
  local data = f:read("*a")
  f:close()
  local value, derr = json.decode(data)
  if value == nil then fail(path .. ": " .. tostring(derr)) end
  return value
end

local compiled, errs = core.load(load(opts.rules))
if not compiled then fail("invalid ruleset: " .. table.concat(errs, "; ")) end

local function summary(name, request, expect)
  local ok, d = pcall(core.evaluate, request, compiled, { mode = opts.mode })
  if not ok then return { name = name, error = tostring(d) } end
  local ids = setmetatable({}, json.array_mt)
  for _, m in ipairs(d.matches) do ids[#ids + 1] = m.id end
  return { name = name, expect = expect, matched = ids, score = d.score, score_total = d.score_total,
           recommended = d.recommended, action = d.action, mode = d.mode,
           skipped = setmetatable(d.skipped, json.array_mt) }
end

local results = setmetatable({}, json.array_mt)
if opts.request then
  local sample = load(opts.request)
  results[1] = summary(sample.name or "sample", sample.request or sample, sample.expect)
else
  local fx = load(opts.fixtures)
  if type(fx.cases) ~= "table" then fail(opts.fixtures .. ": expected an object with 'cases'") end
  for n, case in ipairs(fx.cases) do
    if type(case.request) ~= "table" then fail(opts.fixtures .. ": case " .. n .. " has no request") end
    local expect = case.expect and setmetatable(case.expect, json.array_mt) or nil
    results[#results + 1] = summary(case.name or ("case-" .. n), case.request, expect)
  end
end
io.write(json.encode({ ruleset_version = compiled.version, mode = opts.mode, results = results }), "\n")
