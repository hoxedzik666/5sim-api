-- Minimal test runner for the WAF Lua modules (no busted dependency).
--   luajit waf/tests/run.lua            -- all test_*.lua files listed below
-- Exit code 0 when every test passes, 1 otherwise. t.skip(reason) marks a test as skipped (for example
-- FFI tests under plain Lua 5.1); skipped tests are listed and counted, never counted as passed.
local here = (arg[0]:match("^(.*)/tests/[^/]+$") or ".")
package.path = here .. "/lua/?.lua;" .. here .. "/tests/?.lua;" .. package.path

local SUITES = { "test_json", "test_normalize", "test_rules", "test_scoring", "test_core", "test_ratelimit",
                 "test_event", "test_fixtures", "test_payload_cache", "test_reputation", "test_deception",
                 "test_apps", "test_ed25519", "test_config", "test_pipeline", "test_adapter_util",
                 "test_fingerprint" }

local t = {}
function t.eq(a, b, msg)
  if a ~= b then error((msg or "values differ") .. ": expected " .. tostring(b) .. ", got " .. tostring(a), 2) end
end
function t.ok(v, msg) if not v then error(msg or "expected truthy value", 2) end end
function t.raises(fn, pattern)
  local ok, err = pcall(fn)
  if ok then error("expected an error", 2) end
  if pattern and not tostring(err):find(pattern, 1, true) then
    error("error '" .. tostring(err) .. "' does not contain '" .. pattern .. "'", 2)
  end
end
function t.contains(list, value)
  for _, v in ipairs(list) do if v == value then return end end
  error("list does not contain " .. tostring(value), 2)
end
function t.skip(reason) error({ skip = tostring(reason or "skipped") }, 0) end
t.root = here

local passed, failed, skipped = 0, {}, {}
for _, suite_name in ipairs(SUITES) do
  local suite = require(suite_name)
  local names = {}
  for name in pairs(suite) do names[#names + 1] = name end
  table.sort(names)
  for _, name in ipairs(names) do
    local ok, err = pcall(suite[name], t)
    if ok then passed = passed + 1
    elseif type(err) == "table" and err.skip then skipped[#skipped + 1] = suite_name .. "." .. name .. ": " .. err.skip
    else failed[#failed + 1] = suite_name .. "." .. name .. ": " .. tostring(err) end
  end
end
for _, f in ipairs(skipped) do io.write("SKIP ", f, "\n") end
for _, f in ipairs(failed) do io.write("FAIL ", f, "\n") end
io.write(string.format("%d passed, %d failed, %d skipped\n", passed, #failed, #skipped))
os.exit(#failed == 0 and 0 or 1)
