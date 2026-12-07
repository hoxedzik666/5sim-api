local json = require "waf.json"
local T = {}
function T.roundtrip(t)
  local v = assert(json.decode('{"a":[1,2,{"b":"x\\n\\u0041"}],"c":true,"d":null,"e":-1.5e2}'))
  t.eq(v.a[3].b, "x\nA"); t.eq(v.c, true); t.eq(v.d, json.null); t.eq(v.e, -150)
  t.eq(json.encode({ b = 1, a = "q\"" }), '{"a":"q\\"","b":1}')
end
function T.empty_array_keeps_type(t)
  t.eq(json.encode(setmetatable({}, json.array_mt)), "[]")
  t.eq(json.encode(assert(json.decode("[]"))), "[]")
end
function T.errors_do_not_throw(t)
  for _, bad in ipairs({ "{", '{"a":}', "[1,]", '"abc', "tru", "{} x", "" }) do
    local v, err = json.decode(bad)
    t.eq(v, nil, "decode " .. bad); t.ok(err, "error message for " .. bad)
  end
  local v, err = json.decode(nil); t.eq(v, nil); t.ok(err:find("string", 1, true))
end
function T.deep_nesting_rejected(t)
  local v = json.decode(string.rep("[", 100) .. string.rep("]", 100)); t.eq(v, nil)
end
return T
