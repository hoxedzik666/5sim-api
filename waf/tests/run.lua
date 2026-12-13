-- Minimal test runner for the WAF Lua modules (no busted dependency).
--   luajit waf/tests/run.lua                         -- every suite in SUITES (what `aie test lua` runs)
--   WAF_TEST_PENDING=1 luajit waf/tests/run.lua      -- SUITES plus the PENDING suites (a luajit wrapper
--                                                       that runs in Docker may not pass the variable on)
--   luajit waf/tests/run.lua test_a test_b           -- only the named suites (SUITES or PENDING)
-- Exit code 0 when every test passes, 1 otherwise. t.skip(reason) marks a test as skipped (for example
-- FFI tests under plain Lua 5.1); skipped tests are listed and counted, never counted as passed.
local here = (arg[0]:match("^(.*)/tests/[^/]+$") or ".")
package.path = here .. "/lua/?.lua;" .. here .. "/tests/?.lua;" .. package.path

local SUITES = { "test_json", "test_normalize", "test_rules", "test_scoring", "test_core", "test_ratelimit",
                 "test_event", "test_fixtures", "test_payload_cache", "test_reputation", "test_deception",
                 "test_apps", "test_ed25519", "test_config", "test_pipeline", "test_adapter_util",
                 "test_fingerprint", "test_xmr_values", "test_registry_shipped" }

-- Suites that are red on purpose until a change owned by someone else lands (tests first). They are
-- listed on every run but only executed with WAF_TEST_PENDING=1 or by name, so the default run stays
-- green. When the change lands: move the suite into SUITES and delete it here.
local PENDING = {}

if arg[1] then
  local known = {}
  for _, s in ipairs(SUITES) do known[s] = true end
  for _, s in ipairs(PENDING) do known[s] = true end
  SUITES = {}
  for i = 1, #arg do
    if not known[arg[i]] then io.stderr:write("unknown suite ", tostring(arg[i]), "\n"); os.exit(2) end
    SUITES[#SUITES + 1] = arg[i]
  end
  PENDING = {}
elseif os.getenv("WAF_TEST_PENDING") == "1" then
  for _, s in ipairs(PENDING) do SUITES[#SUITES + 1] = s end
  PENDING = {}
end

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
for _, s in ipairs(PENDING) do io.write("PENDING ", s, " (not run; run it by name: run.lua ", s, ")\n") end
for _, f in ipairs(skipped) do io.write("SKIP ", f, "\n") end
for _, f in ipairs(failed) do io.write("FAIL ", f, "\n") end
io.write(string.format("%d passed, %d failed, %d skipped\n", passed, #failed, #skipped))
os.exit(#failed == 0 and 0 or 1)
