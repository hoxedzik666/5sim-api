#!/usr/bin/env bash
# Test suite for infra/installer (ADR-019 step 1). Runs as a normal user, without root and without
# Docker: everything happens in a scratch directory (fake PLATFORM_ROOT, fake repository copy with
# generated test data, fake `docker` on PATH). The real repository is only read; the git status of
# the paths a real run writes (infra/secrets, infra/gateway, infra/mgmt, waf/keys) is compared before
# and after.
#
#   bash infra/installer/tests/run.sh          # prints ok / not ok per check; exit 1 on any failure
set -Euo pipefail
umask 022

HERE=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
INST=$(cd "$HERE/.." && pwd)
REPO=$(cd "$INST/../.." && pwd)
DRIVER=$HERE/driver.sh
SCRATCH=$(mktemp -d "${TMPDIR:-/tmp}/installer-tests.XXXXXX")
trap 'chmod -R u+w "$SCRATCH" 2>/dev/null; rm -rf -- "$SCRATCH"' EXIT

PASS=0
FAIL=0
check() { # description, then a command; the command's exit status decides
    local desc=$1
    shift
    if "$@"; then PASS=$((PASS + 1)); printf 'ok      %s\n' "$desc"
    else FAIL=$((FAIL + 1)); printf 'not ok  %s\n' "$desc"; fi
}
contains() { [[ $1 == *"$2"* ]]; }
not_contains() { [[ $1 != *"$2"* ]]; }
mode_of() { stat -c %a -- "$1"; }

# Paths the installer writes in a real run (secrets, registry, TLS, public keys); scoped so that
# unrelated concurrent edits in the work tree do not make this check flap.
INSTALL_PATHS=(infra/secrets infra/gateway infra/mgmt waf/keys)
GIT_BEFORE=$(git -C "$REPO" status --porcelain --ignored -- "${INSTALL_PATHS[@]}" 2>/dev/null || true)

# ---------------------------------------------------------------- fixtures
# Fake repository: only the files the installer reads, plus GENERATED test data (no real .env).
FAKE=$SCRATCH/repo
mkdir -p "$FAKE/scripts" "$FAKE/waf/apps" "$FAKE/waf/keys" "$FAKE/infra/gateway" "$FAKE/infra/deploy" \
    "$FAKE/infra/mgmt" "$FAKE/sessions"
cp "$REPO/scripts/setup_env.py" "$FAKE/scripts/"
cp "$REPO/waf/apps/apps.example.json" "$FAKE/waf/apps/"
cp "$REPO/infra/compose.yml" "$FAKE/infra/"
cp "$REPO/infra/deploy/deploy.conf.example" "$FAKE/infra/deploy/"
printf 'POSTGRES_DB=\nPOSTGRES_USER=\nPOSTGRES_PASSWORD=\nREDIS_PASSWORD=\nFLASK_SECRET_KEY=\nAPP_ENCRYPTION_KEY=\nPUBLIC_BASE_URL=\nADMIN_EMAIL=\n' \
    > "$FAKE/.env.example"

new_root() { local r; r=$(mktemp -d "$SCRATCH/root.XXXXXX"); printf '%s' "$r"; }
drive() { # root, then driver arguments
    local root=$1
    shift
    PLATFORM_ROOT=$root PLATFORM_REPO=$FAKE PATH="$SCRATCH/bin:$PATH" bash "$DRIVER" "$@"
}

LAB=$SCRATCH/lab.answers
cat > "$LAB" <<'EOF'
# test answers
PUBLIC_HOST=shop.example.com
EXTRA_HOSTS=www.
OWNER_EMAIL=owner@example.com
MODE=lab
WAF_KEY_ID=test-key
EOF

# Fake docker: logs every call; answers the few queries the installer makes.
mkdir -p "$SCRATCH/bin"
cat > "$SCRATCH/bin/docker" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_DOCKER_LOG:?}"
case $1 in
    info) exit 0 ;;
    ps) exit 0 ;;
    volume) [[ $2 == inspect ]] && exit 1; [[ $2 == create ]] && { echo "${!#}"; exit 0; } ;;
    image) exit 0 ;;
    inspect)
        name=${!#}
        case $name in
            platform-migrate-1 | platform-panels-migrate-1) echo exited/0/none ;;
            platform-worker-1 | platform-worker-telegram-1 | platform-scheduler-1) echo running/0/none ;;
            *) echo running/0/healthy ;;
        esac
        exit 0 ;;
    compose)
        for a in "$@"; do
            [[ $a == --services ]] && { printf '%s\n' cloudflared waf-gateway migrate shop web worker worker-telegram \
                scheduler db redis waf-redis waf-db panels-migrate event-sink waf-publisher waf-panel infra-admin \
                infra-status socket-proxy mgmt-gateway; exit 0; }
        done
        exit 0 ;;
esac
exit 0
EOF
chmod 0755 "$SCRATCH/bin/docker"
export FAKE_DOCKER_LOG=$SCRATCH/docker.log

echo "# 1. answers: validation"
t_validate() { # key value expected(0|1)
    local rc=0
    # shellcheck source=infra/installer/lib.sh
    ( set +u; . "$INST/lib.sh"; inst_validate "$1" "$2" ) 2>/dev/null || rc=1
    [[ $rc == "$3" ]]
}
for c in "PUBLIC_HOST shop.example.com 0" "PUBLIC_HOST Shop.Example.com 1" "PUBLIC_HOST localhost 1" \
         "PUBLIC_HOST a.internal 1" "PUBLIC_HOST -bad.example.com 1" "EXTRA_HOSTS www. 0" \
         "EXTRA_HOSTS www.,api.example.org 0" "EXTRA_HOSTS www 1" "EXTRA_HOSTS x.internal 1" \
         "OWNER_EMAIL owner@example.com 0" "OWNER_EMAIL owner 1" "OWNER_EMAIL a@b 1" "MODE lab 0" "MODE prod 1" \
         "WAF_MODE monitor 0" "WAF_MODE enforce 0" "WAF_MODE block 1" "WG_ADDR 10.66.0.1 0" "WG_ADDR 10.66.0.256 1" \
         "WG_ADDR 1.2.3 1" "ADMIN_USER alice 0" "ADMIN_USER Root! 1" "POSTGRES_DB hub 0" "POSTGRES_DB hub-db 1" \
         "WAF_KEY_ID platform-20261212 0" "WAF_KEY_ID .bad 1" "WAF_KEY_ID $(printf 'a%.0s' {1..33}) 1" \
         "DEVICE_NAME owner-laptop 0" "DEVICE_NAME a 1" "HUB_PG_VOLUME 5sim-api_postgres_data 0" "HUB_PG_VOLUME a/b 1"; do
    read -r k v e <<< "$c"
    check "validate $k='$v' -> $([[ $e == 0 ]] && echo accepted || echo rejected)" t_validate "$k" "$v" "$e"
done
check "validate: value with a space rejected" t_validate PUBLIC_HOST "shop example.com" 1
check "validate: value with a newline rejected" t_validate OWNER_EMAIL $'a@b.com\nX=1' 1

echo "# 2. answers: parsing (allow-list, never sourced) and combinations"
R=$(new_root)
out=$(drive "$R" --answers "$LAB" -- inst_print_answers 2>&1)
check "parse: lab answers file accepted" contains "$out" "PUBLIC_HOST         shop.example.com"
check "parse: defaults applied (WG_ADDR 127.0.0.1 in lab)" contains "$out" "WG_ADDR             127.0.0.1"
check "parse: defaults applied (POSTGRES_DB hub, WAF_MODE monitor)" contains "$out" "WAF_MODE            monitor"
check "parse: lab defaults use isolated external volumes" contains "$out" "HUB_PG_VOLUME       5sim-api_lab_postgres_data"
printf 'PUBLIC_HOST=shop.example.com\nTUNNEL_TOKEN=s3cr3t-value-never-echoed\n' > "$SCRATCH/bad1.answers"
out=$(drive "$R" --answers "$SCRATCH/bad1.answers" -- inst_print_answers 2>&1); rc=$?
check "parse: unknown key rejected (exit 2)" test "$rc" = 2
check "parse: error names the key and line" contains "$out" "line 2: unknown key TUNNEL_TOKEN"
check "parse: the rejected value is never echoed" not_contains "$out" "s3cr3t-value-never-echoed"
# shellcheck disable=SC2016  # the literal $(...) is the point: it must never run
printf 'PUBLIC_HOST=shop.example.com\n$(touch %s/pwned)\n' "$SCRATCH" > "$SCRATCH/bad2.answers"
out=$(drive "$R" --answers "$SCRATCH/bad2.answers" -- inst_print_answers 2>&1); rc=$?
check "parse: non KEY=VALUE line rejected" test "$rc" = 2
check "parse: nothing in the file is executed" test ! -e "$SCRATCH/pwned"
printf 'PUBLIC_HOST="shop.example.com"\r\nOWNER_EMAIL=owner@example.com\r\nMODE=lab\r\n' > "$SCRATCH/crlf.answers"
out=$(drive "$R" --answers "$SCRATCH/crlf.answers" -- inst_print_answers 2>&1)
check "parse: quotes and CRLF stripped" contains "$out" "PUBLIC_HOST         shop.example.com"
cp "$LAB" "$SCRATCH/ww.answers" && chmod 0666 "$SCRATCH/ww.answers"
out=$(drive "$R" --answers "$SCRATCH/ww.answers" -- inst_print_answers 2>&1); rc=$?
check "parse: world-writable answers file refused" test "$rc" = 2
t_combo() { # answers-content expected-rc
    printf '%b' "$1" > "$SCRATCH/combo.answers"
    local rc=0
    drive "$R" --answers "$SCRATCH/combo.answers" -- inst_validate_answers >/dev/null 2>&1 || rc=$?
    [[ $rc == "$2" ]]
}
check "combo: lab with a public WG_ADDR rejected" t_combo 'PUBLIC_HOST=a.example.com\nOWNER_EMAIL=o@example.com\nMODE=lab\nWG_ADDR=0.0.0.0\n' 1
check "combo: tunnel with a reserved domain rejected" t_combo 'PUBLIC_HOST=shop.example.com\nOWNER_EMAIL=o@example.com\nMODE=tunnel\n' 1
check "combo: tunnel with loopback WG_ADDR rejected" t_combo 'PUBLIC_HOST=shop.realdomain.pl\nOWNER_EMAIL=o@example.com\nMODE=tunnel\nWG_ADDR=127.0.0.1\n' 1
check "combo: tunnel with a real domain and the default 10.66.0.1 accepted" t_combo 'PUBLIC_HOST=shop.realdomain.pl\nOWNER_EMAIL=o@example.com\nMODE=tunnel\n' 0
check "combo: EXTRA_HOSTS duplicating PUBLIC_HOST rejected" t_combo 'PUBLIC_HOST=a.example.com\nEXTRA_HOSTS=a.example.com\nOWNER_EMAIL=o@example.com\nMODE=lab\n' 1
out=$(drive "$R" --answers "$LAB" -- inst_expand_hosts 2>&1)
check "expand: www. prefix becomes www.<PUBLIC_HOST>" test "$out" = $'shop.example.com\nwww.shop.example.com'

echo "# 3. answers phase: stored 0600, no secrets, --yes without required answers fails"
R=$(new_root)
drive "$R" --yes --answers "$LAB" -- phase_answers >/dev/null 2>&1
check "answers: stored in <root>/etc/platform/install.answers" test -f "$R/etc/platform/install.answers"
check "answers: file mode 0600" test "$(mode_of "$R/etc/platform/install.answers")" = 600
check "answers: directory /etc/platform mode 0700" test "$(mode_of "$R/etc/platform")" = 700
check "answers: stored file has only allow-listed keys" bash -c "! grep -vE '^(#.*|(PUBLIC_HOST|EXTRA_HOSTS|OWNER_EMAIL|MODE|WAF_MODE|WG_ADDR|ADMIN_USER|POSTGRES_DB|POSTGRES_USER|WAF_KEY_ID|DEVICE_NAME|HUB_PG_VOLUME|HUB_BACKUPS_VOLUME)=.*)$' '$R/etc/platform/install.answers'"
out=$(drive "$R" -- inst_print_answers 2>&1)
check "answers: stored file is read back on the next run" contains "$out" "WAF_KEY_ID          test-key"
printf 'PUBLIC_HOST=shop.example.com\nMODE=lab\n' > "$SCRATCH/partial.answers"
R2=$(new_root)
out=$(drive "$R2" --yes --answers "$SCRATCH/partial.answers" -- phase_answers 2>&1 </dev/null); rc=$?
check "answers: --yes with a missing required answer exits 2" test "$rc" = 2
check "answers: names the missing key" contains "$out" "missing answers: OWNER_EMAIL"
check "answers: nothing stored on failure" test ! -e "$R2/etc/platform/install.answers"
out=$(drive "$R2" --mode tunnel --answers "$LAB" -- inst_print_answers 2>&1)
check "answers: --mode overrides the answers file" contains "$out" "MODE                tunnel"

echo "# 4. state file and phase selection"
R=$(new_root)
drive "$R" -- inst_mark_done host >/dev/null 2>&1
drive "$R" -- inst_mark_done preflight >/dev/null 2>&1
check "state: file written" test -f "$R/var/lib/platform/install.state"
check "state: phase=done <UTC timestamp> lines" grep -qE '^host=done [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$' "$R/var/lib/platform/install.state"
check "state: pipeline order kept (preflight before host)" test "$(grep -v '^#' "$R/var/lib/platform/install.state" | cut -d= -f1 | tr '\n' ' ')" = "preflight host "
drive "$R" -- inst_mark_done host >/dev/null 2>&1
check "state: re-marking does not duplicate" test "$(grep -c '^host=' "$R/var/lib/platform/install.state")" = 1
out=$(drive "$R" -- inst_select_phases default | tr '\n' ' ')
check "select: default skips done phases but always runs preflight/test/summary" test "$out" = "preflight answers secrets images registry pki platform deploy seed test owners summary "
out=$(drive "$R" -- inst_select_phases from pki | tr '\n' ' ')
check "select: --from pki" test "$out" = "pki platform deploy seed test owners summary "
out=$(drive "$R" -- inst_select_phases only test,up | tr '\n' ' ')
check "select: --only keeps pipeline order; up is an alias of deploy" test "$out" = "deploy test "
out=$(drive "$R" -- inst_select_phases from up | head -n 1)
check "select: --from up = --from deploy" test "$out" = deploy
drive "$R" -- inst_mark_done deploy pending-d11 >/dev/null 2>&1
check "state: deploy=pending-d11 <UTC> recorded" grep -qE '^deploy=pending-d11 [0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$' "$R/var/lib/platform/install.state"
out=$(drive "$R" -- inst_select_phases default | tr '\n' ' ')
check "select: a pending-d11 deploy is retried by a plain re-run" contains "$out" " deploy "
drive "$R" -- inst_select_phases only nope >/dev/null 2>&1; rc=$?
check "select: unknown phase rejected" test "$rc" != 0
printf 'host=done yesterday\n' >> "$R/var/lib/platform/install.state"
drive "$R" -- inst_select_phases default >/dev/null 2>&1; rc=$?
check "state: malformed line refused (exit 3)" test "$rc" = 3

echo "# 5. registry rendering"
R=$(new_root)
drive "$R" --answers "$LAB" -- phase_registry >/dev/null 2>&1
A=$FAKE/infra/gateway/apps.json
check "registry: apps.json written" test -f "$A"
check "registry: mode 0644" test "$(mode_of "$A")" = 644
check "registry: hub hosts = PUBLIC_HOST + www. expansion, other apps unchanged" python3 -I - "$A" "$REPO/waf/apps/apps.example.json" <<'PY'
import json, sys
new, old = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
hub = [a for a in new["apps"] if a["id"] == "hub"][0]
assert hub["hosts"] == ["shop.example.com", "www.shop.example.com"], hub["hosts"]
rest_new = [a for a in new["apps"] if a["id"] != "hub"]
rest_old = [a for a in old["apps"] if a["id"] != "hub"]
assert rest_new == rest_old
assert {k: v for k, v in hub.items() if k != "hosts"} == {k: v for k, v in [a for a in old["apps"] if a["id"] == "hub"][0].items() if k != "hosts"}
assert new["schema"] == old["schema"]
PY
sum1=$(sha256sum "$A")
out=$(drive "$R" --answers "$LAB" -- phase_registry 2>&1)
check "registry: re-run is idempotent (unchanged)" test "$(sha256sum "$A")" = "$sum1"
check "registry: re-run reports unchanged" contains "$out" "unchanged"
sed 's/^EXTRA_HOSTS=.*/EXTRA_HOSTS=/' "$LAB" > "$SCRATCH/noextra.answers"
drive "$R" --answers "$SCRATCH/noextra.answers" -- phase_registry >/dev/null 2>&1
check "registry: a changed registry keeps the previous file in <root>/var/lib/platform/backup" \
    bash -c "ls '$R/var/lib/platform/backup/' | grep -q '^apps.json\.'"
check "registry: no backup files next to apps.json in the repository" bash -c "! ls '$FAKE/infra/gateway/' | grep -qv '^apps.json$'"
out=$(drive "$R" -- inst_py render-apps "$FAKE/waf/apps/apps.example.json" - - shop.example.com hub-admin.internal 2>&1); rc=$?
check "registry: a host owned by another app is refused" test "$rc" = 2

echo "# 6. secrets phase (fake repository, generated test values)"
R=$(new_root)
rm -f "$FAKE/.env"
out=$(drive "$R" --yes --answers "$LAB" -- phase_secrets 2>&1); rc=$?
S=$FAKE/infra/secrets
check "secrets: phase succeeds in lab mode" test "$rc" = 0
check "secrets: directory mode 0700" test "$(mode_of "$S")" = 700
all_ok=1
for n in waf_db_password waf_panel_db_password waf_publisher_db_password event_sink_db_password infra_admin_db_password \
         waf_redis_gateway_password waf_redis_mgmtgw_password waf_redis_publisher_password waf_redis_panel_password \
         waf_redis_sink_password waf_panel_secret_key infra_admin_secret_key infra_status_token; do
    [[ -f $S/$n && $(mode_of "$S/$n") == 444 && $(wc -c < "$S/$n") == 64 ]] && grep -qxE '[0-9a-f]{64}' "$S/$n" || all_ok=0
done
check "secrets: 13 hex secrets, 0444, 64 hex chars, no newline" test "$all_ok" = 1
all_ok=1
for n in waf_panel_fernet_key infra_admin_fernet_key; do
    [[ $(mode_of "$S/$n") == 444 && $(wc -c < "$S/$n") == 44 ]] || all_ok=0
done
check "secrets: Fernet keys 44 chars, 0444" test "$all_ok" = 1
check "secrets: lab placeholder in tunnel_token" bash -c "[[ \$(cat '$S/tunnel_token') == lab-mode-placeholder-no-cloudflare-tunnel ]]"
check "secrets: .env created by setup_env.py (0600)" test "$(mode_of "$FAKE/.env")" = 600
check "secrets: hub_db_password equals POSTGRES_PASSWORD in .env" python3 -I - "$FAKE" <<'PY'
import sys; sys.path.insert(0, sys.argv[1] + "/scripts"); import setup_env
v = setup_env.parse(open(sys.argv[1] + "/.env").read().splitlines(True))
assert open(sys.argv[1] + "/infra/secrets/hub_db_password").read() == v["POSTGRES_PASSWORD"]
assert open(sys.argv[1] + "/infra/secrets/hub_redis_password").read() == v["REDIS_PASSWORD"]
assert v["POSTGRES_DB"] == "hub" and v["POSTGRES_USER"] == "hub"
assert v["PUBLIC_BASE_URL"] == "https://shop.example.com" and v["ADMIN_EMAIL"] == "owner@example.com"
assert v["TRUSTED_PROXIES"] == "1"
PY
leak=0
for f in "$S"/*; do v=$(cat "$f"); [[ $out == *"$v"* ]] && leak=1; done
check "secrets: no secret value appears in the phase output" test "$leak" = 0
before=$(cd "$S" && sha256sum ./* | sha256sum)
env_before=$(sha256sum < "$FAKE/.env")
drive "$R" --yes --answers "$LAB" -- phase_secrets >/dev/null 2>&1; rc=$?
check "secrets: re-run succeeds" test "$rc" = 0
check "secrets: re-run changes no secret file" test "$(cd "$S" && sha256sum ./* | sha256sum)" = "$before"
check "secrets: re-run leaves .env unchanged" test "$(sha256sum < "$FAKE/.env")" = "$env_before"
chmod u+w "$S/hub_db_password" && printf 'differentvalue_0123456789abcdef' > "$S/hub_db_password" && chmod 0444 "$S/hub_db_password"
out=$(drive "$R" --yes --answers "$LAB" -- phase_secrets 2>&1); rc=$?
check "secrets: hub secret differing from .env stops the phase (exit 3)" test "$rc" = 3
check "secrets: the differing file is not overwritten" test "$(cat "$S/hub_db_password")" = differentvalue_0123456789abcdef
check "secrets: the mismatch message shows no value" not_contains "$out" differentvalue_0123456789abcdef
chmod u+w "$S" && rm -f "$S/hub_db_password" && : > "$S/waf_db_password.tmp" && rm -f "$S/waf_db_password.tmp"
chmod u+w "$S/waf_panel_secret_key" && : > "$S/waf_panel_secret_key"
out=$(drive "$R" --yes --answers "$LAB" -- phase_secrets 2>&1); rc=$?
check "secrets: an existing EMPTY secret file stops the phase (never overwritten)" test "$rc" = 3
check "secrets: the empty file stays empty" test ! -s "$S/waf_panel_secret_key"
rm -f "$S/waf_panel_secret_key"
sed 's/^POSTGRES_DB=.*/POSTGRES_DB=otherdb/' "$FAKE/.env" > "$SCRATCH/env.tmp" && cat "$SCRATCH/env.tmp" > "$FAKE/.env"
out=$(drive "$R" --yes --answers "$LAB" -- phase_secrets 2>&1); rc=$?
check "secrets: POSTGRES_DB in .env different from the answer stops the phase" test "$rc" = 3
check "secrets: the mismatch is named" contains "$out" "POSTGRES_DB in .env differs"
# tunnel mode without a terminal: refuses, never writes a token
R=$(new_root)
cp "$LAB" "$SCRATCH/tun.answers" && sed -i 's/^MODE=lab/MODE=tunnel/; s/^PUBLIC_HOST=.*/PUBLIC_HOST=shop.realdomain.pl/' "$SCRATCH/tun.answers"
chmod -R u+w "$S" && rm -rf "$S" "$FAKE/.env"
out=$(drive "$R" --yes --answers "$SCRATCH/tun.answers" -- phase_secrets 2>&1 </dev/null); rc=$?
check "secrets: tunnel mode with --yes and no token exits 2" test "$rc" = 2
check "secrets: no tunnel_token written" test ! -e "$S/tunnel_token"
printf '%s' lab-mode-placeholder-no-cloudflare-tunnel > "$S/tunnel_token"
printf 'eyJhIjoiZmFrZS10ZXN0LXRva2VuLW5vdC1yZWFsIiwidCI6IjEyMzQifQ==' > "$SCRATCH/tok"
out=$(PLATFORM_ROOT=$R bash -c '. "$1/lib.sh"; inst_py secret-replace-placeholder "$2" tunnel_token lab-mode-placeholder-no-cloudflare-tunnel < "$3"' _ "$INST" "$S" "$SCRATCH/tok" 2>&1); rc=$?
check "secrets: the lab placeholder can be replaced by a real token" bash -c "[[ $rc == 0 && \$(cat '$S/tunnel_token') == \$(cat '$SCRATCH/tok') ]]"
check "secrets: replaced token file is 0444" test "$(mode_of "$S/tunnel_token")" = 444
out=$(PLATFORM_ROOT=$R bash -c '. "$1/lib.sh"; printf "x" | inst_py secret-replace-placeholder "$2" tunnel_token lab-mode-placeholder-no-cloudflare-tunnel' _ "$INST" "$S" 2>&1); rc=$?
check "secrets: a real token is never replaced" test "$rc" = 3
chmod -R u+w "$S" && rm -rf "$S"

echo "# 7. secret list matches infra/compose.yml"
listed=$(bash -c '. "$1/lib.sh"; printf "%s\n" "${INST_HEX_SECRETS[@]}" "${INST_FERNET_SECRETS[@]}" "${INST_SPECIAL_SECRETS[@]}" | sort' _ "$INST")
if python3 -c 'import yaml' 2>/dev/null; then
    compose=$(python3 -c 'import sys,yaml; print("\n".join(sorted(yaml.safe_load(open(sys.argv[1]))["secrets"])))' "$REPO/infra/compose.yml")
else
    compose=$(awk '/^secrets:/{s=1; next} s && /^[a-z]/{s=0} s && /^  [a-z_]+:$/{sub(/:$/,""); gsub(/ /,""); print}' "$REPO/infra/compose.yml" | sort)
fi
check "secrets: installer list == compose top-level secrets" test "$listed" = "$compose"
svc_static=$(bash -c '. "$1/lib.sh"; printf "%s\n" "${INST_STATIC_SERVICES[@]}" | sort' _ "$INST")
if python3 -c 'import yaml' 2>/dev/null; then
    svc_compose=$(python3 -c 'import sys,yaml; print("\n".join(sorted(yaml.safe_load(open(sys.argv[1]))["services"])))' "$REPO/infra/compose.yml")
    check "up: dry-run service list == compose services" test "$svc_static" = "$svc_compose"
fi

echo "# 8. lab: platform phase and deploy ordering (fake docker)"
R=$(new_root)
: > "$FAKE_DOCKER_LOG"
printf 'HUB_TAG=local-abc\nWAF_TAG=local-abc\nPANEL_TAG=local-abc\n' > "$SCRATCH/tags"
mkdir -p "$R/var/lib/platform" && cp "$SCRATCH/tags" "$R/var/lib/platform/install.tags"
mkdir -p "$R/etc/platform" && printf 'INFRA_ALLOW_RESTARTS=0\nWG_ADDR=1.1.1.1\n' > "$R/etc/platform/platform.env"
out=$(drive "$R" --answers "$LAB" -- phase_platform 2>&1); rc=$?
P=$R/etc/platform/platform.env
check "platform: phase succeeds" test "$rc" = 0
check "platform: lab pins the local image tags" grep -qx 'HUB_TAG=local-abc' "$R/etc/platform/platform.env"
check "platform: platform.env mode 0600" test "$(mode_of "$P")" = 600
check "platform: tags from the images phase" grep -qx 'HUB_TAG=local-abc' "$P"
check "platform: answers win over stale values (WG_ADDR)" grep -qx 'WG_ADDR=127.0.0.1' "$P"
check "platform: owner's INFRA_ALLOW_RESTARTS kept" grep -qx 'INFRA_ALLOW_RESTARTS=0' "$P"
check "platform: only allow-listed keys" bash -c "! grep -vE '^(#.*|(HUB_TAG|WAF_TAG|PANEL_TAG|POSTGRES_DB|POSTGRES_USER|WAF_KEY_ID|WAF_MODE|WG_ADDR|PUBLIC_HOST|JOURNAL_GID|HUB_PG_VOLUME|HUB_BACKUPS_VOLUME|INFRA_ALLOW_RESTARTS|INFRA_RESTART_ALLOW)=.*)$' '$P'"
check "platform: lab external volumes created" bash -c "grep -q 'volume create --label platform.created-by=installer 5sim-api_lab_postgres_data' '$FAKE_DOCKER_LOG' && grep -q 'volume create --label platform.created-by=installer 5sim-api_lab_hub_backups' '$FAKE_DOCKER_LOG'"
check "platform: deploy.conf installed (0600) from the example" test "$(mode_of "$R/etc/platform/deploy.conf")" = 600
sed 's/^PUBLIC_HOST=.*/PUBLIC_HOST=shop.realdomain.pl/; s/^MODE=.*/MODE=tunnel/; s/^WG_ADDR=.*/WG_ADDR=10.66.0.1/' "$LAB" > "$SCRATCH/tunnel-custom-volumes.answers"
printf 'HUB_PG_VOLUME=custom-prod-db\nHUB_BACKUPS_VOLUME=custom-prod-backups\n' >> "$SCRATCH/tunnel-custom-volumes.answers"
R_CUSTOM=$(new_root)
: > "$FAKE_DOCKER_LOG"
out=$(drive "$R_CUSTOM" --answers "$SCRATCH/tunnel-custom-volumes.answers" -- phase_platform 2>&1); rc=$?
check "platform: tunnel refuses missing custom volumes before writing platform config" bash -c "[[ $rc == 3 && \$1 == *'custom production volume'* && ! -e '$R_CUSTOM/etc/platform/platform.env' ]] && ! grep -q 'volume create' '$FAKE_DOCKER_LOG'" _ "$out"
cp "$LAB" "$SCRATCH/tunnel-default-volumes.answers"
sed -i 's/^PUBLIC_HOST=.*/PUBLIC_HOST=shop.realdomain.pl/; s/^MODE=lab/MODE=tunnel/; s/^WG_ADDR=.*/WG_ADDR=10.66.0.1/' "$SCRATCH/tunnel-default-volumes.answers"
R_DEFAULT=$(new_root)
: > "$FAKE_DOCKER_LOG"
out=$(drive "$R_DEFAULT" --answers "$SCRATCH/tunnel-default-volumes.answers" -- phase_platform 2>&1); rc=$?
check "platform: clean production install creates only the canonical default volumes" bash -c "[[ $rc == 0 && -e '$R_DEFAULT/etc/platform/platform.env' ]] && grep -q 'volume create --label platform.created-by=installer 5sim-api_postgres_data' '$FAKE_DOCKER_LOG' && grep -q 'volume create --label platform.created-by=installer 5sim-api_hub_backups' '$FAKE_DOCKER_LOG'"
printf 'EVIL=1\n' >> "$P"
drive "$R" --answers "$LAB" -- phase_platform >/dev/null 2>&1; rc=$?
check "platform: unknown key in an existing platform.env refused" test "$rc" = 2
drive "$R" --answers "$LAB" -- render_platform_env >/dev/null 2>&1 || true
sed -i '/^EVIL=/d' "$P"

# up: needs the files it checks; create stand-ins in the fake repository (test data only)
mkdir -p "$FAKE/infra/secrets" "$FAKE/infra/mgmt/tls"
for n in waf_db_password waf_panel_db_password waf_publisher_db_password event_sink_db_password infra_admin_db_password \
         waf_redis_gateway_password waf_redis_mgmtgw_password waf_redis_publisher_password waf_redis_panel_password \
         waf_redis_sink_password waf_panel_secret_key infra_admin_secret_key infra_status_token waf_panel_fernet_key \
         infra_admin_fernet_key tunnel_token hub_db_password hub_redis_password waf_config_signing_key; do
    printf 'test-only-value' > "$FAKE/infra/secrets/$n"
done
for n in server.crt server.key client-ca.crt client-ca.crl; do printf 'test' > "$FAKE/infra/mgmt/tls/$n"; done
printf 'X=1\n' > "$FAKE/.env"
: > "$FAKE_DOCKER_LOG"
out=$(PLATFORM_HEALTH_TIMEOUT=5 drive "$R" --answers "$LAB" -- phase_deploy 2>&1); rc=$?
check "up: lab deploy phase succeeds against the fake docker" test "$rc" = 0
ups=$(grep -n ' up -d --no-build ' "$FAKE_DOCKER_LOG" | sed -E 's/.*up -d --no-build //')
check "up: data first" test "$(sed -n 1p <<< "$ups")" = "db redis waf-redis waf-db"
check "up: then migrate + panels-migrate" test "$(sed -n 2p <<< "$ups")" = "migrate panels-migrate"
check "up: then the applications" contains "$(sed -n 3p <<< "$ups")" "shop web worker worker-telegram scheduler event-sink waf-publisher waf-panel infra-admin infra-status socket-proxy"
check "up: gateways last; lab mode starts no cloudflared" test "$(sed -n 4p <<< "$ups")" = "waf-gateway mgmt-gateway"
check "up: compose project platform with /etc/platform/platform.env" grep -q -- "compose --progress plain -p platform --env-file $R/etc/platform/platform.env -f $FAKE/infra/compose.yml up" "$FAKE_DOCKER_LOG"
check "up: never down/rm/prune/volume rm" bash -c "! grep -qE '(^| )(down|rm|prune|kill)( |$)|volume rm' '$FAKE_DOCKER_LOG'"
rm -f "$FAKE/infra/gateway/apps.json"
out=$(PLATFORM_HEALTH_TIMEOUT=5 drive "$R" --answers "$LAB" -- phase_deploy 2>&1); rc=$?
check "up: refuses to start without apps.json (Docker would create a directory)" test "$rc" = 3
cp "$LAB" "$SCRATCH/lab-prod-volumes.answers"
printf 'HUB_PG_VOLUME=5sim-api_postgres_data\nHUB_BACKUPS_VOLUME=5sim-api_hub_backups\n' >> "$SCRATCH/lab-prod-volumes.answers"
: > "$FAKE_DOCKER_LOG"
out=$(drive "$R" --answers "$SCRATCH/lab-prod-volumes.answers" -- phase_deploy 2>&1); rc=$?
check "up: lab mode refuses production database volume defaults" bash -c "[[ $rc == 3 && \$1 == *'refuses the default production data volumes'* && ! -s '$FAKE_DOCKER_LOG' ]]" _ "$out"
rm -rf "$FAKE/infra/secrets" "$FAKE/infra/mgmt/tls" "$FAKE/.env"

echo "# 9. tunnel (D11): signing key setup, then pending-d11 for approved GitHub Actions deploy"
R=$(new_root)
: > "$FAKE_DOCKER_LOG"
mkdir -p "$FAKE/infra/secrets" && chmod 0700 "$FAKE/infra/secrets"
mv "$FAKE/infra/secrets" "$SCRATCH/real-secrets"
ln -s "$SCRATCH/real-secrets" "$FAKE/infra/secrets"
out=$(drive "$R" --answers "$SCRATCH/tun.answers" -- phase_images 2>&1); rc=$?
check "tunnel images: refuses a symlinked secrets directory" bash -c "[[ $rc == 3 && \$1 == *'refusing symlink in directory path'* ]]" _ "$out"
rm "$FAKE/infra/secrets"
mv "$SCRATCH/real-secrets" "$FAKE/infra/secrets"
ln -s "$SCRATCH/outside-key" "$FAKE/infra/secrets/waf_config_signing_key"
out=$(drive "$R" --answers "$SCRATCH/tun.answers" -- phase_images 2>&1); rc=$?
check "tunnel images: refuses a symlinked signing key" bash -c "[[ $rc == 3 && \$1 == *'refusing symlink at'* ]]" _ "$out"
rm "$FAKE/infra/secrets/waf_config_signing_key"
out=$(drive "$R" --answers "$SCRATCH/tun.answers" -- phase_images 2>&1); rc=$?
K=$FAKE/infra/secrets/waf_config_signing_key
PUB=$FAKE/waf/keys/test-key.pub
check "tunnel images: succeeds without Docker" test "$rc" = 0
check "tunnel images: no docker build (D11: release.yml builds the images)" bash -c "! grep -q build '$FAKE_DOCKER_LOG'"
check "tunnel images: private key 0444, unencrypted PKCS#8 PEM" bash -c "[[ \$(stat -c %a '$K') == 444 ]] && head -n 1 '$K' | grep -qx -- '-----BEGIN PRIVATE KEY-----'"
check "tunnel images: public key 0644, one line of 44 base64 characters" bash -c "[[ \$(stat -c %a '$PUB') == 644 && \$(wc -l < '$PUB') == 1 ]] && grep -qxE '[A-Za-z0-9+/]{43}=' '$PUB'"
check "tunnel images: tells the owner to commit the .pub and tag a release" contains "$out" "git add waf/keys/test-key.pub"
check "tunnel images: the private key never appears in the output" not_contains "$out" "PRIVATE KEY"
if [[ -x $REPO/.venv/bin/python ]] && "$REPO/.venv/bin/python" -c 'import cryptography' 2>/dev/null; then
    check "tunnel images: the panels code loads the key and derives the same .pub line" \
        env PYTHONPATH="$REPO" "$REPO/.venv/bin/python" -c '
import sys
from panels.waf_panel.snapshot import load_private_key, public_key_line, parse_public_key_line
key = load_private_key(open(sys.argv[1], "rb").read())
line = open(sys.argv[2]).read().strip()
parse_public_key_line(line)
assert public_key_line(key.public_key()) == line
' "$K" "$PUB"
fi
sum=$(sha256sum "$K" "$PUB")
drive "$R" --answers "$SCRATCH/tun.answers" -- phase_images >/dev/null 2>&1; rc=$?
check "tunnel images: re-run keeps the key pair unchanged" bash -c "[[ $rc == 0 && \"\$(sha256sum '$K' '$PUB')\" == \"\$1\" ]]" _ "$sum"
cp "$PUB" "$SCRATCH/pub.bak" && printf 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\n' > "$PUB"
drive "$R" --answers "$SCRATCH/tun.answers" -- phase_images >/dev/null 2>&1; rc=$?
check "tunnel images: a .pub that does not match the key stops the phase (exit 3)" test "$rc" = 3
cp "$SCRATCH/pub.bak" "$PUB"
out=$(drive "$R" --answers "$SCRATCH/tun.answers" -- render_platform_env 2>&1)
check "tunnel platform.env: no image tags (they come from the D11 release env)" not_contains "$out" "HUB_TAG="
check "tunnel platform.env: WAF_KEY_ID and PUBLIC_HOST set" bash -c "grep -qx 'WAF_KEY_ID=test-key' <<< \"\$1\" && grep -qx 'PUBLIC_HOST=shop.realdomain.pl' <<< \"\$1\"" _ "$out"

# D11 is an enforced GitHub Actions gate: no manifest or direct host deploy path exists.
d11() { drive "$R" --yes --answers "$SCRATCH/tun.answers" -- phase_deploy </dev/null; }
: > "$FAKE_DOCKER_LOG"
out=$(d11 2>&1); rc=$?
check "d11: tunnel phase succeeds as pending (exit 0)" test "$rc" = 0
check "d11: names the manually approved GitHub Actions workflow" contains "$out" "approve the production environment"
check "d11: state is pending-d11" test "$(grep -c 'PHASE_STATUS="pending-d11"' "$INST/install.sh")" = 1
check "d11: no direct deploy, Docker build or Compose up command runs"     bash -c "! grep -Eq '(^| )(docker build|deploy\.sh|compose .* up)( |$)' '$FAKE_DOCKER_LOG'"
out=$(drive "$R" --yes --answers "$SCRATCH/tun.answers" --manifest "$SCRATCH/ignored" -- phase_deploy 2>&1); rc=$?
check "d11: manifest-based direct deploy option is rejected (exit 2)" test "$rc" = 2
check "d11: no direct production deployment helper remains"     bash -c "! grep -Eq '^registry_token\(|^deploy_d11\(.*manifest' '$INST/install.sh'"
chmod -R u+w "$FAKE/infra/secrets" && rm -rf "$FAKE/infra/secrets" "$PUB"

echo "# 10. end-to-end --dry-run (real repository, read-only)"
R=$(new_root)
out=$(PLATFORM_ROOT=$R bash "$REPO/install.sh" --dry-run --mode lab --yes --answers "$INST/answers.example" 2>&1); rc=$?
check "dry-run: exit 0" test "$rc" = 0
all_ok=1
i=0
for p in preflight answers host secrets images registry pki platform deploy seed test owners summary; do
    i=$((i + 1))
    [[ $out == *"== phase $i/13: $p =="* ]] || all_ok=0
done
check "dry-run: plans all 13 phases in order" test "$all_ok" = 1
check "dry-run: plans the bootstrap with --apply" contains "$out" "infra/host/bootstrap-debian13.sh --apply"
check "dry-run: plans the gateway build after the signing key" bash -c "o=\$(cat); k=\${o%%would generate the Ed25519*}; g=\${o%%waf/docker/Dockerfile -t waf-gateway*}; (( \${#k} < \${#g} ))" <<< "$out"
check "dry-run: writes nothing under PLATFORM_ROOT" test -z "$(find "$R" -mindepth 1 -print -quit)"
check "dry-run: reports DRY RUN complete" contains "$out" "DRY RUN complete - nothing was changed."
check "dry-run lab: local compose up planned" contains "$out" "up -d --no-build db redis"
sed 's/^PUBLIC_HOST=.*/PUBLIC_HOST=shop.realdomain.pl/; s/^MODE=.*/MODE=tunnel/; s/^WG_ADDR=.*/WG_ADDR=/' "$INST/answers.example" > "$SCRATCH/tunex.answers"
out=$(PATH="$SCRATCH/bin:$PATH" PLATFORM_ROOT=$R bash "$REPO/install.sh" --dry-run --mode tunnel --yes --answers "$SCRATCH/tunex.answers" 2>&1 </dev/null); rc=$?
check "dry-run tunnel: exit 0" test "$rc" = 0
all_ok=1
i=0
for p in preflight answers host secrets images registry pki platform deploy seed test owners summary; do
    i=$((i + 1))
    [[ $out == *"== phase $i/13: $p =="* ]] || all_ok=0
done
check "dry-run tunnel: all 13 phases listed in order" test "$all_ok" = 1
check "dry-run tunnel: no docker build, no compose up" bash -c "[[ \$1 != *'docker build'* && \$1 != *'up -d --no-build'* ]]" _ "$out"
check "dry-run tunnel: signing key with openssl planned" contains "$out" "would generate the Ed25519 signing key"
check "dry-run tunnel: deploy recorded as pending-d11" contains "$out" "would record deploy=pending-d11"
check "dry-run tunnel: seed/owners skipped; isolated tests remain planned" bash -c "[[ \$(grep -c 'SKIPPED: the platform project is not running' <<< \"\$1\") == 2 && \"\$1\" == *'would run isolated full-stack tests'* ]]" _ "$out"
check "dry-run tunnel: the tunnel token is a listed blocker under --yes" contains "$out" "[secrets] tunnel mode needs the Cloudflare tunnel token"
check "dry-run tunnel: writes nothing under PLATFORM_ROOT" test -z "$(find "$R" -mindepth 1 -print -quit)"
out=$(PLATFORM_ROOT=$R bash "$REPO/install.sh" --dry-run --yes --answers "$SCRATCH/partial.answers" 2>&1 </dev/null); rc=$?
check "dry-run: --yes with missing answers still exits 2" test "$rc" = 2
out=$(PLATFORM_ROOT=$R bash "$REPO/install.sh" --dry-run --bogus 2>&1); rc=$?
check "cli: unknown option exits 2" test "$rc" = 2
out=$(PLATFORM_ROOT=$R bash "$REPO/install.sh" --help 2>&1); rc=$?
check "cli: --help lists the phases" bash -c "[[ $rc == 0 ]] && grep -q 'preflight  root, Debian 13' <<< \"\$1\"" _ "$out"
out=$(PLATFORM_ROOT=$R bash "$REPO/install.sh" --only secrets 2>&1); rc=$?
if [[ $EUID -ne 0 ]]; then check "cli: a real run as non-root is refused (exit 2)" test "$rc" = 2; fi
out=$(PLATFORM_ROOT=relative bash "$REPO/install.sh" --dry-run 2>&1); rc=$?
check "cli: relative PLATFORM_ROOT refused" test "$rc" = 2

GIT_AFTER=$(git -C "$REPO" status --porcelain --ignored -- "${INSTALL_PATHS[@]}" 2>/dev/null || true)
check "repository: installer target paths unchanged by the whole suite (git status --ignored)" test "$GIT_BEFORE" = "$GIT_AFTER"

printf '\n%s passed, %s failed\n' "$PASS" "$FAIL"
(( FAIL == 0 ))
