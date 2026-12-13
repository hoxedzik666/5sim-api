-- Replay the WAF fixtures through the real rule engine inside OpenResty (image test stage).
--
-- Why: `regex` rules call ngx.re (PCRE). The offline runner (waf/tools/score.lua, `aie waf score-test`,
-- waf/tests/test_fixtures.lua) has no ngx, so it reports those rules as skipped and cannot prove them.
-- This harness runs the same waf.core with ngx.re present and fails on any difference.
--
-- How it runs: the image's `resty` CLI is a perl script and the alpine image ships no perl, so the
-- harness runs from init_worker_by_lua_file in a single-process nginx (master_process off, no listener;
-- waf/docker/fixtures-test.conf) and ends the process with os.exit(status):
--   timeout 120 openresty -c /src/waf/docker/fixtures-test.conf
-- Exit status: 0 every case matches, 1 at least one mismatch, 2 harness or input error.
--
-- Inputs (fixed names, so nothing outside the image is read):
--   rules     $WAF_FIXTURES_RULES or /etc/openresty/waf/rules/core.json
--   fixtures  $WAF_FIXTURES_DIR or /src/waf/fixtures:
--               attacks.json            required (the offline set: must give the same result here)
--               attacks.openresty.json  optional (cases that need ngx.re, e.g. regex rules)
--               benign.json             required
-- Expectations (the `aie waf score-test` format and semantics, plus OpenResty-only checks), per case and
-- per mode (monitor, challenge, enforce):
--   - no engine error;
--   - attack: sorted matched rule ids == sorted `expect`; benign: no rule matches;
--   - nothing skipped (inside OpenResty every operator, regex included, must run);
--   - no ERR log from the engine while evaluating (a PCRE error or lua_regex_match_limit hit makes
--     detectors log and return "no match");
--   - score and recommendation do not depend on the mode;
--   - monitor never answers challenge or block; with no validated match the score is 0 and the action is
--     allow in every mode (experimental rules never block, policy section 4).
-- Fixture structure is checked like aie's validate_fixtures (kind, names, request shape, expect ids);
-- the credential check stays in `aie waf fixtures validate` / `score-test`.
-- Output names only cases, modes and rule ids; request contents are never printed.

local CASE_RE = [[^[a-z0-9][a-z0-9-]{1,63}$]]
local RULE_ID_RE = [[^WAF-\d{4}$]]
local METHODS = { GET = true, HEAD = true, POST = true, PUT = true, PATCH = true, DELETE = true, OPTIONS = true }
local MODES = { "monitor", "challenge", "enforce" }
local FILES = {
  { name = "attacks.json", kind = "attack", required = true },
  { name = "attacks.openresty.json", kind = "attack", required = false },
  { name = "benign.json", kind = "benign", required = true },
}

local out = io.stdout
local function say(...) out:write("run_fixtures: ", ...); out:write("\n") end

local function input_error(msg) error({ input = msg }, 0) end

local function read_json(json, path, required)
  local f, err = io.open(path, "rb")
  if not f then
    if required then input_error("cannot open " .. path .. ": " .. tostring(err)) end
    return nil
  end
  local data = f:read("*a")
  f:close()
  local value, derr = json.decode(data)
  if type(value) ~= "table" then input_error(path .. ": " .. tostring(derr or "not a JSON object")) end
  return value
end

local function re_ok(s, re) return type(s) == "string" and ngx.re.find(s, re, "jo") ~= nil end

local function sorted_ids(list)
  local o = {}
  for i = 1, #list do o[i] = list[i] end
  table.sort(o)
  return table.concat(o, ",")
end

-- Structural checks equivalent to aie.tools.waf_cli.validate_fixtures (minus the credential heuristic).
local function fixture_errors(fx, fname, kind, known)
  local errs = {}
  local function add(m) errs[#errs + 1] = m end
  if fx.kind ~= kind then add(fname .. ": kind must be " .. kind .. " (got " .. tostring(fx.kind) .. ")") end
  if type(fx.cases) ~= "table" or #fx.cases == 0 then add(fname .. ": needs a non-empty cases array"); return errs end
  local names = {}
  for i, c in ipairs(fx.cases) do
    local where = fname .. " case " .. i
    if type(c) ~= "table" then add(where .. ": must be an object")
    else
      if not re_ok(c.name, CASE_RE) then add(where .. ": name must be lowercase-hyphenated")
      elseif names[c.name] then add(where .. ": duplicate name " .. c.name)
      else names[c.name] = true end
      local r = c.request
      if type(r) ~= "table" then add(where .. ": request must be an object")
      else
        if not METHODS[r.method] then add(where .. ": unsupported method") end
        if type(r.uri) ~= "string" or r.uri:sub(1, 1) ~= "/" then add(where .. ": uri must start with '/'") end
        for _, k in ipairs({ "args", "headers" }) do
          if r[k] ~= nil and type(r[k]) ~= "table" then add(where .. ": " .. k .. " must be an object") end
        end
      end
      if kind == "attack" then
        if type(c.expect) ~= "table" or #c.expect == 0 then add(where .. ": attack cases need expect: [WAF-xxxx, ...]")
        else
          for _, e in ipairs(c.expect) do
            if not re_ok(e, RULE_ID_RE) then add(where .. ": bad rule id in expect")
            elseif not known[e] then add(where .. ": expects unknown rule " .. e) end
          end
        end
      elseif c.expect ~= nil then add(where .. ": benign cases must not have expect") end
    end
  end
  return errs
end

local function main()
  if type(ngx) ~= "table" or not ngx.re then input_error("not running inside OpenResty (ngx.re missing)") end
  local json = require "waf.json"
  local core = require "waf.core"
  local detectors = require "waf.detectors"

  local rules_path = os.getenv("WAF_FIXTURES_RULES") or "/etc/openresty/waf/rules/core.json"
  local dir = os.getenv("WAF_FIXTURES_DIR") or "/src/waf/fixtures"
  say("nginx ", tostring(ngx.config.nginx_version), ", ngx_lua ", tostring(ngx.config.ngx_lua_version),
      ", ", jit and jit.version or "no jit")

  -- 1. ngx.re must really be in use: availability flag plus a probe through detectors.match.
  if not detectors.regex_available() then input_error("detectors.regex_available() is false") end
  local probe = { id = "probe", operator = "regex", value = [[^a\d+$]] }
  local hit, skipped = detectors.match(probe, "a123")
  local miss = detectors.match(probe, "b123")
  if not hit or skipped or miss then input_error("ngx.re probe through detectors.match failed") end

  -- 2. Ruleset: same compile as production; every regex compiled once (as ngx_adapter.init does).
  local raw = read_json(json, rules_path, true)
  local compiled, cerrs = core.load(raw)
  if not compiled then input_error("invalid ruleset: " .. table.concat(cerrs, "; ")) end
  local known, regex_ids = {}, {}
  for _, r in ipairs(raw.rules) do
    if type(r) == "table" and r.id then known[r.id] = true end
  end
  for _, r in ipairs(compiled.rules) do
    if r.operator == "regex" then
      local _, _, rerr = ngx.re.find("", r.value, "jo")
      if rerr then input_error("invalid regex in " .. tostring(r.id) .. ": " .. tostring(rerr)) end
      regex_ids[r.id] = true
    end
  end
  local n_regex = 0
  for _ in pairs(regex_ids) do n_regex = n_regex + 1 end
  say("ruleset ", tostring(compiled.version), ": ", #compiled.rules, " active rules, ", n_regex, " regex")

  -- 3. Count engine ERR logs per evaluation (detectors logs PCRE errors and returns "no match").
  local real_log, errlog = ngx.log, {}
  ngx.log = function(level, ...)
    if level == ngx.ERR then errlog[#errlog + 1] = table.concat({ ... }) end
    return real_log(level, ...)
  end

  local mismatches, total, regex_hits = 0, 0, 0
  local function mismatch(fname, case, mode, msg)
    mismatches = mismatches + 1
    say("MISMATCH ", fname, ":", case, " [", mode, "] ", msg)
  end

  for _, spec in ipairs(FILES) do
    local path = dir .. "/" .. spec.name
    local fx = read_json(json, path, spec.required)
    if not fx then
      say(spec.name, ": not present, skipped")
    else
      local ferrs = fixture_errors(fx, spec.name, spec.kind, known)
      if #ferrs > 0 then input_error(table.concat(ferrs, "; ")) end
      local before = mismatches
      for _, c in ipairs(fx.cases) do
        local want = spec.kind == "attack" and sorted_ids(c.expect) or ""
        local first
        for _, mode in ipairs(MODES) do
          total = total + 1
          for k in pairs(errlog) do errlog[k] = nil end
          local ok, d = pcall(core.evaluate, c.request, compiled, { mode = mode })
          if not ok then
            mismatch(spec.name, c.name, mode, "engine error: " .. tostring(d))
          else
            local ids, validated = {}, false
            for i, m in ipairs(d.matches) do
              ids[i] = m.id
              if m.stage == "validated" then validated = true end
              if mode == "monitor" and regex_ids[m.id] then regex_hits = regex_hits + 1 end
            end
            local got = sorted_ids(ids)
            if got ~= want then
              mismatch(spec.name, c.name, mode, "expected [" .. want .. "], got [" .. got .. "]")
            end
            if #d.skipped > 0 then
              mismatch(spec.name, c.name, mode, "rules skipped inside OpenResty: " .. table.concat(d.skipped, ","))
            end
            if #errlog > 0 then
              mismatch(spec.name, c.name, mode, "engine logged errors: " .. table.concat(errlog, " | "):sub(1, 300))
            end
            if mode == "monitor" and d.action ~= "allow" and d.action ~= "log" then
              mismatch(spec.name, c.name, mode, "monitor answered " .. tostring(d.action))
            end
            if not validated and (d.score ~= 0 or d.action ~= "allow") then
              mismatch(spec.name, c.name, mode, "no validated match but score " .. tostring(d.score)
                       .. " action " .. tostring(d.action))
            end
            if first and (first.score ~= d.score or first.score_total ~= d.score_total
                          or first.recommended ~= d.recommended) then
              mismatch(spec.name, c.name, mode, "score/recommendation differ from monitor mode")
            end
            first = first or d
          end
        end
      end
      say(spec.name, ": ", #fx.cases, " cases x ", #MODES, " modes, ",
          mismatches == before and "ok" or ((mismatches - before) .. " mismatches"))
    end
  end
  ngx.log = real_log
  say(total, " evaluations, ", mismatches, " mismatches, ", regex_hits, " regex-rule matches (monitor)")
  return mismatches == 0 and 0 or 1
end

local ok, res = xpcall(main, function(e)
  if type(e) == "table" and e.input then return e end
  return { crash = debug.traceback(tostring(e), 2) }
end)
local status
if ok then status = res
elseif res.input then say("ERROR ", res.input); status = 2
else say("CRASH ", res.crash); status = 2 end
say(status == 0 and "PASS" or "FAIL")
out:flush()
io.stderr:flush()
os.exit(status)
