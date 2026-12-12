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

function T.unicode_normalize_fullwidth_latin(t)
  -- ｕｎｉｏｎ ｓｅｌｅｃｔ (U+FF55 U+FF4E U+FF49 U+FF4F U+FF4E space U+FF53 U+FF45 U+FF4C U+FF45 U+FF43 U+FF54)
  local input = "\xef\xbd\x95\xef\xbd\x8e\xef\xbd\x89\xef\xbd\x8f\xef\xbd\x8e \xef\xbd\x93\xef\xbd\x85\xef\xbd\x8c\xef\xbd\x85\xef\xbd\x83\xef\xbd\x94"
  t.eq(n.apply(input, { "unicode_normalize", "lowercase" }), "union select")
end

function T.unicode_normalize_fullwidth_capitals(t)
  -- Ａ (U+FF21) → A, Ｚ (U+FF3A) → Z
  local a_full = "\xef\xbc\xa1"   -- U+FF21 Ａ: EF BC A1 → A1-60 = 41 = 'A'
  local z_full = "\xef\xbc\xba"   -- U+FF3A Ｚ: EF BC BA → BA-60 = 5A = 'Z'
  t.eq(n.apply(a_full .. z_full, { "unicode_normalize" }), "AZ")
end

function T.unicode_normalize_passthrough_ascii(t)
  -- Plain ASCII must pass through unchanged.
  t.eq(n.apply("hello world 123", { "unicode_normalize" }), "hello world 123")
end

function T.unicode_normalize_passthrough_other_multibyte(t)
  -- Non-fullwidth multibyte (e.g. U+00E9 é = C3 A9) must be left intact.
  local e_accent = "\xc3\xa9"
  t.eq(n.apply(e_accent, { "unicode_normalize" }), e_accent)
end

return T
