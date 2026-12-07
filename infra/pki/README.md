# infra/pki — private PKI for the management plane (owner-run)

PROPOSED — not deployed. Implements INFRA_V2 section 3 (threat model H5) and INFRA_V2_CONTRACTS
section 7 (D3: WireGuard + mTLS client certificate + panel login). **Agents never run this against
real keys and never put keys in the repository.** `pki.sh` refuses any `PKI_DIR` inside a git work
tree (checked before anything is created).

## Design

| Item | Choice | Why |
|---|---|---|
| Server CA | self-signed root, EC P-384, key AES-256 encrypted, 10 years, `basicConstraints critical CA:TRUE pathlen:0`, `nameConstraints critical permitted DNS:.internal` + all IPv4/IPv6 excluded, EKU `serverAuth` | Installed in the owner's device trust stores. Even if its key leaked it could only vouch for `*.internal` names, never for a public site or an IP address. EKU on the CA keeps its chain to TLS server use |
| Client CA | a **separate** self-signed root, P-384, encrypted key, EKU `clientAuth`, `pathlen:0` | Trusted only by `mgmt-gateway` (`ssl_client_certificate`), never by a device. Separate from the server CA so that (1) no certificate the server CA ever issues can open the panels, (2) the device trust stores never contain a CA that can mint client credentials, (3) its CRL covers exactly the device certificates, and (4) `ssl_verify_depth 1` holds: device certificate -> client CA root, no intermediate. The alternative (one CA, clientAuth EKU on leaves) would make every server-CA leaf a candidate client credential and mix the trust-store CA with the access-control CA |
| Server certificate | P-256, 397 days, SAN `waf.internal`, `infra.internal`, `hub-admin.internal`, EKU `serverAuth` | Under the 398/825-day limits browsers and Apple apply even to private roots |
| Device certificates | P-256, 397 days, `CN=<device name>` (`^[a-z0-9][a-z0-9-]{1,62}$`), EKU `clientAuth`, exported as PKCS#12 | The CN reaches the panels as `X-Client-Cert-CN` (a panel user can be bound to it, recorded in audit events) |
| Revocation | `openssl ca` database + CRL from the client CA, mounted in `mgmt-gateway` (`ssl_crl`) | A lost device is revoked without touching the others. nginx refuses to start without the CRL and rejects **every** client once it is past `nextUpdate`: regenerate it (`pki.sh crl`, default validity 180 days) well before; infra-admin shows its expiry (`certs.json`) |
| Server certificate revocation | none (browsers do not fetch a private CRL); rotate the key and certificate instead | |

Where the keys live: on an offline machine or an encrypted USB volume (`PKI_DIR`, default
`~/platform-pki`, mode 0700). Only public certificates, the CRL and the server key go to the host.
Prefer the CSR flow so the server key is created on the host and never travels.

## Commands

```bash
export PKI_DIR=/media/offline/platform-pki      # outside any git repository
bash infra/pki/pki.sh init-server-ca            # CA passphrase prompted by openssl
bash infra/pki/pki.sh init-client-ca            # also writes the first (empty) CRL

# Server certificate, CSR flow (recommended):
bash infra/pki/pki.sh server-csr infra/mgmt/tls        # ON THE HOST: key + CSR, key stays there
bash infra/pki/pki.sh server-sign /path/to/server.csr  # on the CA machine
# ...or all on the CA machine: bash infra/pki/pki.sh server-cert

bash infra/pki/pki.sh client-cert owner-laptop          # PKCS#12 export passphrase prompted twice
bash infra/pki/pki.sh client-cert owner-phone --legacy  # older iOS/macOS/Android key stores
bash infra/pki/pki.sh list
bash infra/pki/pki.sh revoke owner-phone                # lost device; writes a new CRL
bash infra/pki/pki.sh crl                               # periodic CRL renewal
bash infra/pki/pki.sh export-mgmt /path/to/staging      # server.crt, client-ca.crt, client-ca.crl, server-ca.crt (+ server.key)
```

No passphrase is ever accepted on the command line or from the environment; openssl asks on the
terminal. The script prints subjects, SANs, serials and dates only, never key material.

## Install on the host (owner)

Files in `infra/mgmt/tls/` (gitignored, mounted read-only at `/etc/openresty/mgmt-tls`):

| File | Mode / owner | Used by |
|---|---|---|
| `server.crt` | 0644 root | nginx `ssl_certificate` |
| `server.key` | 0400, uid 65534 (`nobody`, the gateway user) | nginx `ssl_certificate_key` |
| `client-ca.crt` | 0644 root | nginx `ssl_client_certificate` |
| `client-ca.crl` | 0644 root | nginx `ssl_crl` |
| directory | 0755 root | traversal by uid 65534 |

Validate inside the image before (re)starting: `docker compose -f infra/compose.yml run --rm
--no-deps --entrypoint openresty mgmt-gateway -t` (owner step; needs the daemon). Then reload or
restart `mgmt-gateway` (management plane only; the public site is unaffected).

Devices: import `server-ca.crt` into the OS/browser trust store (it can only vouch for `.internal`),
import the device `.p12` (passphrase given separately, then delete the file), add the hosts entries
from `infra/wireguard/client.conf.example`.

## Lost device runbook

1. `pki.sh revoke <name>`, copy `client-ca.crl` to the host, reload `mgmt-gateway`.
2. Remove the WireGuard peer (`wg set wg0 peer <pubkey> remove` and delete its block in `wg0.conf`)
   and its line in `/etc/platform/wg-peers.map`.
3. In the panels: bump the user's `session_version`, reset their authenticator (TOTP).

## Not done here

- No real key, certificate or CRL exists in the repository; `.gitignore` covers `infra/pki/out/`,
  `*.key`, `*.p12`, `*.csr`, `*.crl` under `infra/pki/` and `infra/mgmt/tls/`.
- OCSP is not used (no responder for a private CA; nginx checks the CRL file).
- Not run against a live nginx: the script was tested end to end on dummy passphrases in a scratch
  directory (CA extensions, name constraints rejecting `www.example.com`, CRL revocation with
  `-crl_check_all`, PKCS#12 modern and legacy). `openresty -t` with these files is an owner step.
