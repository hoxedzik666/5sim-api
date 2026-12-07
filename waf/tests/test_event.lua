local event = require "waf.event"
local json = require "waf.json"
local T = {}
function T.no_query_or_headers(t)
  local req = { method = "GET", uri = "/a?token=secret", headers = { cookie = "sid=1", authorization = "Bearer x" },
                client_ip = "192.0.2.1", host = "h" }
  local d = { mode = "monitor", action = "log", recommended = "block", score = 20, score_total = 20,
              ruleset_version = "v", matches = { { id = "WAF-1", category = "sqli", score = 20, stage = "validated", target = "args" } },
              skipped = {} }
  local e = event.build(req, d, { array_mt = json.array_mt, ts = 1 })
  local s = json.encode(e)
  t.eq(e.path, "/a"); t.ok(not s:find("secret", 1, true)); t.ok(not s:find("sid=", 1, true)); t.ok(not s:find("Bearer", 1, true))
  t.ok(s:find('"skipped":[]', 1, true), "empty array encoded as []")
  t.eq(e.schema, 1)
end
function T.delivery_link_token_is_masked(t)
  local d = { mode = "monitor", action = "allow", recommended = "allow", score = 0, score_total = 5,
              ruleset_version = "v", matches = {}, skipped = {} }
  local e = event.build({ uri = "/d/AbC123secretTok/claim?x=1" }, d, { array_mt = json.array_mt })
  t.eq(e.path, "/d/[REDACTED]/claim")
  t.eq(event.build({ uri = "/download/x" }, d, {}).path, "/download/x")
end
return T
