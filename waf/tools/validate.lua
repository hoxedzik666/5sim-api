-- Validate a ruleset with the engine's own validator and print {"errors": [...], "rules": N} as JSON.
--   luajit waf/tools/validate.lua waf/rules/core.json
-- Exit codes: 0 valid, 1 invalid, 2 unreadable input.
local here = (arg[0]:match("^(.*)/tools/[^/]+$") or ".")
package.path = here .. "/lua/?.lua;" .. package.path

local json = require "waf.json"
local rules = require "waf.rules"

local path = arg[1]
if not path or arg[2] then
  io.stderr:write("usage: validate.lua RULES.json\n"); os.exit(2)
end
local f, err = io.open(path, "rb")
if not f then io.stderr:write("validate.lua: ", tostring(err), "\n"); os.exit(2) end
local data = f:read("*a")
f:close()
local rs, derr = json.decode(data)
if rs == nil then
  io.write(json.encode({ errors = { "invalid JSON: " .. tostring(derr) }, rules = 0 }), "\n"); os.exit(1)
end
local errs = setmetatable(rules.validate(rs), json.array_mt)
local count = (type(rs) == "table" and type(rs.rules) == "table") and #rs.rules or 0
io.write(json.encode({ errors = errs, rules = count }), "\n")
os.exit(#errs == 0 and 0 or 1)
