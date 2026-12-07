-- Ed25519 signature verification (contract section 5, D4) through LuaJIT FFI and OpenSSL >= 1.1.1.
-- The gateway only ever verifies: it holds public keys, never a signing key.
--
--   available()                     -> true | false, err   loads libcrypto once (lazy) and caches the result
--   init(candidates?)               -> true | nil, err     explicit load; `candidates` overrides LIBRARIES
--   verify(pubkey_raw32, msg, sig64) -> true | false, err  never raises on input
--
-- verify() returns false (with a short fixed err) for: a non-string argument, a public key that is not
-- exactly 32 bytes, a signature that is not exactly 64 bytes, a key OpenSSL rejects, a bad signature,
-- or no usable libcrypto (no ffi under plain Lua 5.1, library or symbols missing). It never returns
-- true unless EVP_DigestVerify returned exactly 1. Every OpenSSL object is freed on every path
-- (explicit frees, no reliance on the GC), and the OpenSSL error queue is cleared after a failure so a
-- rejected snapshot cannot leave errors behind for nginx's own TLS code.
--
-- Library lookup (first that loads AND exports every symbol): LIBRARIES in order, then ffi.C (the
-- OpenResty nginx binary is linked against libcrypto, so its symbols are usually global).
-- Declarations use opaque `void *` handles; LuaJIT accepts an identical or compatible redeclaration,
-- so this module coexists with lua-resty-openssl.
local M = {}

M.EVP_PKEY_ED25519 = 1087
M.PUBLIC_KEY_LEN = 32
M.SIGNATURE_LEN = 64
M.LIBRARIES = { "/usr/local/openresty/openssl3/lib/libcrypto.so.3", "/usr/local/openresty/openssl/lib/libcrypto.so",
                "libcrypto.so.3", "crypto" }
M.SYMBOLS = { "EVP_PKEY_new_raw_public_key", "EVP_PKEY_free", "EVP_MD_CTX_new", "EVP_MD_CTX_free",
              "EVP_DigestVerifyInit", "EVP_DigestVerify", "ERR_clear_error" }

local has_ffi, ffi = pcall(require, "ffi")
local CDEF = [[
void *EVP_PKEY_new_raw_public_key(int type, void *e, const unsigned char *key, size_t keylen);
void EVP_PKEY_free(void *pkey);
void *EVP_MD_CTX_new(void);
void EVP_MD_CTX_free(void *ctx);
int EVP_DigestVerifyInit(void *ctx, void **pctx, const void *type, void *e, void *pkey);
int EVP_DigestVerify(void *ctx, const unsigned char *sigret, size_t siglen, const unsigned char *tbs, size_t tbslen);
void ERR_clear_error(void);
]]

local lib            -- loaded library namespace (or ffi.C) once init succeeded
local init_err       -- cached failure reason, so a missing library is probed once, not per call
local initialized = false

local function exports_all(ns)
  for i = 1, #M.SYMBOLS do
    local ok = pcall(function() return ns[M.SYMBOLS[i]] end)
    if not ok then return false end
  end
  return true
end

function M.init(candidates)
  if not has_ffi then
    initialized, init_err = true, "ed25519: ffi not available (plain Lua)"
    return nil, init_err
  end
  local ok_cdef = pcall(ffi.cdef, CDEF)
  if not ok_cdef then
    initialized, init_err = true, "ed25519: ffi declarations failed"
    return nil, init_err
  end
  local list = type(candidates) == "table" and candidates or M.LIBRARIES
  for i = 1, #list do
    if type(list[i]) == "string" then
      local ok, ns = pcall(ffi.load, list[i])
      if ok and ns and exports_all(ns) then
        lib, initialized, init_err = ns, true, nil
        return true
      end
    end
  end
  if exports_all(ffi.C) then
    lib, initialized, init_err = ffi.C, true, nil
    return true
  end
  lib, initialized, init_err = nil, true, "ed25519: libcrypto with Ed25519 support not found"
  return nil, init_err
end

function M.available()
  if not initialized then M.init() end
  if lib then return true end
  return false, init_err
end

function M.verify(pub, msg, sig)
  if type(pub) ~= "string" or #pub ~= M.PUBLIC_KEY_LEN then return false, "ed25519: public key must be 32 bytes" end
  if type(sig) ~= "string" or #sig ~= M.SIGNATURE_LEN then return false, "ed25519: signature must be 64 bytes" end
  if type(msg) ~= "string" then return false, "ed25519: message must be a string" end
  if not initialized then M.init() end
  if not lib then return false, init_err or "ed25519: unavailable" end

  local pkey = lib.EVP_PKEY_new_raw_public_key(M.EVP_PKEY_ED25519, nil, pub, M.PUBLIC_KEY_LEN)
  if pkey == nil then
    lib.ERR_clear_error()
    return false, "ed25519: public key rejected"
  end
  local ctx = lib.EVP_MD_CTX_new()
  if ctx == nil then
    lib.EVP_PKEY_free(pkey)
    lib.ERR_clear_error()
    return false, "ed25519: out of memory"
  end
  local ok, err = false, "ed25519: signature mismatch"
  if lib.EVP_DigestVerifyInit(ctx, nil, nil, nil, pkey) ~= 1 then
    err = "ed25519: verify init failed"
  elseif lib.EVP_DigestVerify(ctx, sig, M.SIGNATURE_LEN, msg, #msg) == 1 then
    ok, err = true, nil
  end
  lib.EVP_MD_CTX_free(ctx)
  lib.EVP_PKEY_free(pkey)
  if not ok then lib.ERR_clear_error() end
  return ok, err
end

return M
