local n = require "waf.normalize"
local T = {}
function T.multi_decode(t) t.eq(n.apply("%2527", { "urldecode_multi" }), "'") end
function T.single_decode_and_plus(t) t.eq(n.apply("a+b%2527", { "urldecode" }), "a b%27") end
function T.path(t)
  t.eq(n.apply("/static/./..//.env", { "normalize_path" }), "/.env")
  t.eq(n.apply("\\a\\..\\b", { "normalize_path" }), "/b")
end
function T.entities(t) t.eq(n.apply("&#60;x&#x3e;&lt;&amp;", { "html_entity_decode" }), "<x><&") end
function T.nulls_ws_lower(t) t.eq(n.apply("A\0B  \t C", { "remove_nulls", "compress_ws", "lowercase" }), "ab c") end
function T.truncates(t) t.eq(#n.apply(string.rep("a", n.MAX_LEN + 100), {}), n.MAX_LEN) end
function T.unknown_transform(t) t.raises(function() n.apply("x", { "nope" }) end, "unknown transform") end
return T
