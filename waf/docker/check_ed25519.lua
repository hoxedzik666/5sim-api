-- Build-time check (Dockerfile test stage): waf.ed25519 must load a libcrypto with Ed25519 in this
-- image and verify RFC 8032 TEST 1, and reject a tampered signature. Exit 1 otherwise, so an image in
-- which signed config snapshots could never be accepted (contract section 5) fails to build.
--   luajit waf/docker/check_ed25519.lua [path/to/waf]     (default: the directory above this file)
local root = arg and arg[1] or ((arg and arg[0] or ""):match("^(.*)/docker/[^/]+$") or ".")
package.path = root .. "/lua/?.lua;" .. package.path

local has_ffi, ffi = pcall(require, "ffi")
if not has_ffi then
  io.stderr:write("check_ed25519: FAIL - needs LuaJIT (ffi)\n")
  os.exit(1)
end
local ed = require "waf.ed25519"

local function unhex(h) return (h:gsub("%x%x", function(x) return string.char(tonumber(x, 16)) end)) end
local PUB = unhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
local SIG = unhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")

-- Which candidate exists here (informational; the module picks the first that loads and exports all symbols).
local found = {}
for _, lib in ipairs(ed.LIBRARIES) do
  if pcall(ffi.load, lib) then found[#found + 1] = lib end
end
io.write("check_ed25519: loadable libcrypto candidates: ", #found > 0 and table.concat(found, ", ") or "none", "\n")

local ok, err = ed.available()
if not ok then
  io.stderr:write("check_ed25519: FAIL - ", tostring(err), "\n")
  os.exit(1)
end
local good, verr = ed.verify(PUB, "", SIG)
if good ~= true then
  io.stderr:write("check_ed25519: FAIL - RFC 8032 TEST 1 did not verify (", tostring(verr), ")\n")
  os.exit(1)
end
local bad_sig = SIG:sub(1, 63) .. string.char((SIG:byte(64) + 1) % 256)
if ed.verify(PUB, "", bad_sig) ~= false or ed.verify(PUB, "x", SIG) ~= false then
  io.stderr:write("check_ed25519: FAIL - a tampered signature or message verified\n")
  os.exit(1)
end
io.write("check_ed25519: OK (RFC 8032 TEST 1 verifies, tampered input rejected)\n")
