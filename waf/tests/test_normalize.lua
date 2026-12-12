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

-- Reference implementations (the pre-optimisation code): the table/fast-path versions must agree.
local function ref_urldecode_once(s)
  s = s:gsub("+", " ")
  return (s:gsub("%%(%x%x)", function(h) return string.char(tonumber(h, 16)) end))
end
local function ref_unicode(s)
  local out, i, len = {}, 1, #s
  while i <= len do
    local b1 = s:byte(i)
    if b1 == 0xEF and i + 2 <= len then
      local b2, b3 = s:byte(i + 1), s:byte(i + 2)
      if b2 == 0xBC and b3 >= 0x81 and b3 <= 0xBF then out[#out + 1] = string.char(b3 - 0x60); i = i + 3
      elseif b2 == 0xBD and b3 >= 0x80 and b3 <= 0x9E then out[#out + 1] = string.char(b3 - 0x20); i = i + 3
      else out[#out + 1] = string.char(b1); i = i + 1 end
    else out[#out + 1] = string.char(b1); i = i + 1 end
  end
  return table.concat(out)
end
local REF = {
  urldecode = ref_urldecode_once,
  unicode_normalize = ref_unicode,
  remove_nulls = function(s) return (s:gsub("%z", "")) end,
  compress_ws = function(s) return (s:gsub("%s+", " ")) end,
}
-- Bytes that exercise every fast path and table: %, +, hex digits, &, whitespace, NUL, EF/BC/BD, high bytes.
local ALPHABET = { "%", "+", "2", "7", "a", "F", "g", "&", "#", ";", " ", "  ", "\t", "\n", "\0", "\239",
                   "\188", "\189", "\128", "\129", "\158", "\159", "\191", "\192", "x", "\195\169" }
local function random_string(len)
  local parts = {}
  for i = 1, len do parts[i] = ALPHABET[math.random(#ALPHABET)] end
  return table.concat(parts)
end

function T.fast_transforms_match_reference(t)
  math.randomseed(20261212)
  for _ = 1, 3000 do
    local s = random_string(math.random(0, 40))
    for name, ref in pairs(REF) do
      t.eq(n.apply(s, { name }), ref(s), name .. " differs for " .. string.format("%q", s))
    end
  end
end

function T.urldecode_mixed_case_hex(t)
  t.eq(n.apply("%3c%3C%3a%3A%7e", { "urldecode" }), "<<::~")
  t.eq(n.apply("%zz%4", { "urldecode" }), "%zz%4", "invalid escapes are kept")
end

function T.unicode_normalize_edges(t)
  t.eq(n.apply("\239\188\128\239\189\159", { "unicode_normalize" }), "\239\188\128\239\189\159", "outside the ranges: kept")
  t.eq(n.apply("\239\239\188\129", { "unicode_normalize" }), "\239!", "restart after a lone EF")
  t.eq(n.apply("a\239\188", { "unicode_normalize" }), "a\239\188", "truncated sequence: kept")
end

function T.apply_memo_equals_apply(t)
  local chains = {
    { "urldecode_multi", "lowercase" },
    { "urldecode_multi", "lowercase", "compress_ws" },
    { "urldecode_multi", "unicode_normalize", "html_entity_decode", "remove_nulls", "lowercase" },
    { "urldecode_multi" },
    { "lowercase" },
    {},
  }
  math.randomseed(7)
  for _ = 1, 300 do
    local s = random_string(math.random(0, 60)) .. "%2527%EF%BC%B5Union  &lt;Select"
    local memo = {}
    -- Order matters: later chains reuse prefixes the earlier ones stored.
    for _, list in ipairs(chains) do
      t.eq(n.apply_memo(memo, s, list, n.chain_keys(list)), n.apply(s, list))
    end
    for i = #chains, 1, -1 do
      t.eq(n.apply_memo(memo, s, chains[i], n.chain_keys(chains[i])), n.apply(s, chains[i]), "cached result")
    end
  end
end

function T.apply_memo_truncates_like_apply(t)
  local s = string.rep("a", n.MAX_LEN + 10)
  t.eq(#n.apply_memo({}, s, {}, {}), n.MAX_LEN)
  t.eq(#n.apply_memo({}, s, { "lowercase" }, n.chain_keys({ "lowercase" })), n.MAX_LEN)
end

function T.chain_keys_are_prefixes(t)
  local k = n.chain_keys({ "urldecode_multi", "lowercase", "compress_ws" })
  t.eq(k[1], "urldecode_multi"); t.eq(k[2], "urldecode_multi,lowercase"); t.eq(k[3], "urldecode_multi,lowercase,compress_ws")
end

return T
