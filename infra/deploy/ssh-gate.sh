#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/operations/deploy-and-rollback.md ("Deploy user").
#
# SSH forced command of the `deploy` user (installed as /usr/local/sbin/platform-deploy-gate,
# root:root 0755, by infra/host/bootstrap-debian13.sh). sshd runs it for every connection of that
# user whatever command the client asked for (authorized_keys `restrict,command=...` and the sshd
# `Match User deploy` ForceCommand). The requested command arrives in SSH_ORIGINAL_COMMAND and must
# be exactly one of:
#
#   deploy <tag>        manifest on stdin  -> sudo deploy.sh <tag> --manifest -
#   rollback previous                      -> sudo rollback.sh previous
#   rollback <tag>                         -> sudo rollback.sh <tag>
#   status                                 -> sudo status.sh
#
# Anything else is refused (exit 2). The sudo rule (infra/host/sudoers-platform-deploy) allows only
# these root-owned scripts with these argument shapes; the scripts validate their arguments again.
set -Eeuo pipefail
umask 077

readonly LIB=/usr/local/lib/platform-deploy
readonly TAG_RE='^v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(-[0-9A-Za-z][0-9A-Za-z.-]{0,39})?$'

cmd=${SSH_ORIGINAL_COMMAND:-}
peer=${SSH_CONNECTION:-}
peer=${peer%% *}
log() { logger -t platform-deploy-gate -- "$*" 2>/dev/null || true; printf 'platform-deploy-gate: %s\n' "$*" >&2; }

# Only printable ASCII, bounded length, no shell metacharacters reach the matching below.
if [[ ${#cmd} -gt 80 || ! $cmd =~ ^[A-Za-z0-9\ .-]*$ ]]; then
    log "refused command from ${peer:-unknown} (invalid characters or length)"
    exit 2
fi

read -r verb arg extra <<< "$cmd"
if [[ -n ${extra:-} ]]; then
    log "refused command from ${peer:-unknown} (too many arguments)"
    exit 2
fi

case ${verb:-} in
    deploy)
        [[ ${arg:-} =~ $TAG_RE ]] || { log "refused deploy: invalid tag"; exit 2; }
        log "deploy $arg requested from ${peer:-unknown}"
        exec sudo -n "$LIB/deploy.sh" "$arg" --manifest -
        ;;
    rollback)
        [[ ${arg:-} == previous || ${arg:-} =~ $TAG_RE ]] || { log "refused rollback: invalid target"; exit 2; }
        log "rollback $arg requested from ${peer:-unknown}"
        exec sudo -n "$LIB/rollback.sh" "$arg" < /dev/null
        ;;
    status)
        [[ -z ${arg:-} ]] || { log "refused status: unexpected argument"; exit 2; }
        exec sudo -n "$LIB/status.sh" < /dev/null
        ;;
    *)
        log "refused command from ${peer:-unknown}"
        exit 2
        ;;
esac
