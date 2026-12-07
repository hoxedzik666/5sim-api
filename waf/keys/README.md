# WAF config signing: public keys

The gateway checks every config snapshot from `waf-redis` (`waf:config:current`) against these keys
before it uses the snapshot (contract `.docs/architecture/INFRA_V2_CONTRACTS.md` section 5, decision D4).
Only **public** keys belong here. The private signing key is a Docker secret of `waf-publisher`
(`waf_config_signing_key`) and never goes into the repository or the gateway image.

| File | Content |
|---|---|
| `<key_id>.pub` | one line: base64 of the raw 32-byte Ed25519 public key (44 characters, `=` padded) |
| `min_serial` | one integer; the gateway rejects every snapshot with a lower `serial` |

`key_id` matches `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` and equals the publisher's `WAF_KEY_ID`.
Parsing is done by `waf.config.parse_key`, `parse_min_serial` and `load_keys` (unit-tested in
`waf/tests/test_config.lua`). The repository ships **no key** and `min_serial` = `0`; without a key
every snapshot is rejected with `unknown_key` and the gateway keeps running on its image files.

## Adding a key (owner)

1. Generate the key pair on a trusted machine (not on the gateway host), for example with Python
   `cryptography`: `Ed25519PrivateKey.generate()`; store the private key as PKCS#8 PEM in
   `infra/secrets/waf_config_signing_key`.
2. Write the raw public key as base64 to `waf/keys/<key_id>.pub`, commit it, rebuild the gateway image.
3. Set `WAF_KEY_ID=<key_id>` for `waf-publisher`.

## Rotating or revoking

- Rotation: add the new `.pub`, rebuild and deploy the gateway, switch `WAF_KEY_ID`, then remove the
  old `.pub` and rebuild again.
- Revocation or rollback protection: raise `min_serial` to the publisher's current serial and rebuild,
  so no snapshot signed earlier (or with a compromised key) can be replayed.
