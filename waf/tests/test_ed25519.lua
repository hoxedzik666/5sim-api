-- waf.ed25519 against RFC 8032 section 7.1 vectors (TEST 1-3) and tampered inputs. Needs LuaJIT FFI and
-- a libcrypto with Ed25519; without them (plain Lua 5.1) the verification tests are reported as skipped
-- and only the input checks run.
local ed = require "waf.ed25519"
local T = {}

local function unhex(h)
  return (h:gsub("%x%x", function(x) return string.char(tonumber(x, 16)) end))
end

local VECTORS = {
  { name = "TEST 1", pub = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", msg = "",
    sig = "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b" },
  { name = "TEST 2", pub = "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", msg = "72",
    sig = "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00" },
  { name = "TEST 3", pub = "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", msg = "af82",
    sig = "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a" },
}

local function need_lib(t)
  local ok, err = ed.available()
  if not ok then t.skip(err or "libcrypto unavailable") end
end

local function flip(s, pos)
  local b = s:byte(pos)
  local nb = b == 255 and 254 or b + 1
  return s:sub(1, pos - 1) .. string.char(nb) .. s:sub(pos + 1)
end

function T.rfc8032_vectors_verify(t)
  need_lib(t)
  for _, v in ipairs(VECTORS) do
    local ok, err = ed.verify(unhex(v.pub), unhex(v.msg), unhex(v.sig))
    t.eq(ok, true, v.name .. " should verify (" .. tostring(err) .. ")")
    t.eq(err, nil)
  end
end

function T.tampered_message_fails(t)
  need_lib(t)
  local v2 = VECTORS[2]
  t.eq((ed.verify(unhex(v2.pub), "\115", unhex(v2.sig))), false, "different 1-byte message")
  t.eq((ed.verify(unhex(v2.pub), "", unhex(v2.sig))), false, "message dropped")
  t.eq((ed.verify(unhex(v2.pub), unhex(v2.msg) .. "\0", unhex(v2.sig))), false, "byte appended")
  local v1 = VECTORS[1]
  t.eq((ed.verify(unhex(v1.pub), "x", unhex(v1.sig))), false, "empty-message signature over other data")
end

function T.tampered_signature_fails_at_every_position_sampled(t)
  need_lib(t)
  local v = VECTORS[3]
  local pub, msg, sig = unhex(v.pub), unhex(v.msg), unhex(v.sig)
  for _, pos in ipairs({ 1, 2, 16, 32, 33, 48, 63, 64 }) do
    local ok, err = ed.verify(pub, msg, flip(sig, pos))
    t.eq(ok, false, "flipped signature byte " .. pos)
    t.ok(type(err) == "string")
  end
end

function T.wrong_or_tampered_key_fails(t)
  need_lib(t)
  local v1, v2 = VECTORS[1], VECTORS[2]
  t.eq((ed.verify(unhex(v1.pub), unhex(v2.msg), unhex(v2.sig))), false, "signature from another key")
  t.eq((ed.verify(flip(unhex(v2.pub), 1), unhex(v2.msg), unhex(v2.sig))), false, "tampered key byte 1")
  t.eq((ed.verify(flip(unhex(v2.pub), 32), unhex(v2.msg), unhex(v2.sig))), false, "tampered key byte 32")
  t.eq((ed.verify(string.rep("\0", 32), unhex(v2.msg), unhex(v2.sig))), false, "all-zero key")
  t.eq((ed.verify(string.rep("\255", 32), unhex(v2.msg), unhex(v2.sig))), false, "all-ones key")
end

function T.repeated_calls_do_not_leak_or_change_results(t)
  need_lib(t)
  local v = VECTORS[2]
  local pub, msg, sig = unhex(v.pub), unhex(v.msg), unhex(v.sig)
  for i = 1, 300 do
    if i % 2 == 0 then t.eq((ed.verify(pub, msg, sig)), true)
    else t.eq((ed.verify(pub, msg, flip(sig, 10))), false) end
  end
end

-- Input checks run everywhere (they do not need libcrypto) and never raise.
function T.malformed_input_returns_false_never_raises(t)
  local v = VECTORS[2]
  local pub, msg, sig = unhex(v.pub), unhex(v.msg), unhex(v.sig)
  local cases = {
    { nil, msg, sig }, { 42, msg, sig }, { {}, msg, sig }, { pub:sub(1, 31), msg, sig }, { pub .. "\0", msg, sig },
    { "", msg, sig }, { pub, msg, nil }, { pub, msg, sig:sub(1, 63) }, { pub, msg, sig .. "\0" }, { pub, msg, "" },
    { pub, nil, sig }, { pub, 7, sig }, { pub, {}, sig }, { v.pub, msg, sig }, { pub, msg, v.sig },
  }
  for i, c in ipairs(cases) do
    local ok, res, err = pcall(ed.verify, c[1], c[2], c[3])
    t.ok(ok, "case " .. i .. " raised: " .. tostring(res))
    t.eq(res, false, "case " .. i .. " must be false")
    t.ok(type(err) == "string" and #err < 80, "case " .. i .. " has a short reason")
  end
end

function T.available_reports_reason_without_ffi(t)
  local ok, err = ed.available()
  if ok then t.eq(err, nil) return end
  t.ok(type(err) == "string" and err:find("ed25519:", 1, true) == 1)
  t.eq((ed.verify(string.rep("a", 32), "m", string.rep("b", 64))), false)
end

function T.init_with_bogus_library_list_falls_back_or_reports(t)
  -- A list of non-existent paths must not raise; ffi.C or a clean error is the result.
  local ok, res = pcall(ed.init, { "/nonexistent/libcrypto.so", 12 })
  t.ok(ok, "init raised: " .. tostring(res))
  ed.init()                                  -- restore the default lookup for later suites
end

return T
