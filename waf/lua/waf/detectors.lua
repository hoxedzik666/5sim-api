-- Detection operators. Each returns true/false; values are already transformed.
-- `regex` uses PCRE through ngx.re.find and is only available inside OpenResty; elsewhere the rule is
-- reported as skipped (never silently treated as "no match" without saying so).
local M = {}

M.OPERATORS = { contains = true, contains_any = true, equals = true, starts_with = true,
                pattern = true, regex = true }

local function plain_find(hay, needle) return hay:find(needle, 1, true) ~= nil end

function M.regex_available()
  return type(ngx) == "table" and ngx.re ~= nil -- luacheck: ignore ngx
end

-- returns matched (bool), skipped (bool)
function M.match(rule, value)
  local op = rule.operator
  if op == "contains" then return plain_find(value, rule.value), false
  elseif op == "contains_any" then
    for _, needle in ipairs(rule.values) do
      if plain_find(value, needle) then return true, false end
    end
    return false, false
  elseif op == "equals" then return value == rule.value, false
  elseif op == "starts_with" then return value:sub(1, #rule.value) == rule.value, false
  elseif op == "pattern" then
    local ok, found = pcall(string.find, value, rule.value)
    return ok and found ~= nil, false
  elseif op == "regex" then
    if not M.regex_available() then return false, true end
    local from, _, err = ngx.re.find(value, rule.value, "jo") -- luacheck: ignore ngx
    if err then ngx.log(ngx.ERR, "waf: regex error in ", tostring(rule.id), ": ", err) end -- luacheck: ignore ngx
    return from ~= nil, false
  end
  error("unknown operator: " .. tostring(op))
end

return M
