#!/usr/bin/env bash
# Production deploy (plan §9, F18, F23, F43): ./deploy.sh X.Y.Z, on the VPS, by the maintainer.
#
#   ./deploy.sh X.Y.Z [--confirm X.Y.Z] [--resume]
#
#   --confirm   non-interactive answer to the prompt of a release flagged irreversible
#   --resume    go on although an earlier deploy or recovery left the gates on (a fix-forward
#               release after a failure). Both gates stay on until this one's commit point.
#
#   1  lock                the same flock as recover.sh and the restore drill; then, read-only:
#                          cosign 3 or newer, the env files, backups/, flags/ and caddy/, the edge
#                          settings and their files, and under a rootless daemon a port driver
#                          that keeps the visitor's address
#   2  verify the release  signed manifest, signed images, both pulled by digest; any mismatch aborts
#   3  preflight           under a rootless daemon, ports it may publish; the third-party images
#                          pulled; Caddy validates its configuration with this installation's
#                          settings and files; with the new image, read-only: migrate-plan, check
#                          --deploy, the offsite repository answers; a flagged irreversible
#                          migration needs typing the version
#   4  gates on            flags/maintenance.on + flags/worker.paused; Caddy's volumes given to its
#                          uid, Caddy (re)started, and the tunnel's connector in that mode; 503
#                          confirmed from outside
#   5  stop the writers    web and worker; what the release changed in db or Caddy applies now
#   6  pre-deploy backup   dump + manifest + offsite copy; the dump id is recorded
#   7  migrate             with the new image, as the owner role
#   8  start               web, worker, backup on the new digests; traffic gated, worker paused
#   9  verify internally   verify-internal against web:8000, the paused worker's heartbeat
#   10 commit point        worker.paused off, then maintenance.on off; checked from outside
#   11 record              version, both digests, dump id, time in deployed.log
#
# Any failure before step 10 stops with both gates still on: no public write, no email. The
# script prints the matching row of the decision tree; the human decides, recover.sh executes.
set -Eeuo pipefail
umask 077
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
# shellcheck source=ops/common.sh
. ops/common.sh

usage() {
    sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//' >&2
    exit 64
}

VERSION=""
CONFIRM=""
RESUME=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --confirm)
            [ "$#" -ge 2 ] || usage
            CONFIRM="$2"
            shift 2
            ;;
        --resume)
            RESUME=1
            shift
            ;;
        -h | --help) usage ;;
        -*) usage ;;
        *)
            [ -z "$VERSION" ] || usage
            VERSION="$1"
            shift
            ;;
    esac
done
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z][0-9A-Za-z.-]*)?$ ]] || usage

step() { # step N TEXT
    state_set STEP "$1"
    say "step $1: $2"
}

decision_row() {
    local reached
    reached=$(reached_step)
    if [ "$reached" -lt 4 ]; then
        say "Stopped at step $reached, before the gates: nothing changed and the site stayed open."
        return 0
    fi
    say "Stopped at step $reached with both gates on: no public write and no email since step 5."
    say "./recover.sh status tells the rest. The matching row of the decision tree:"
    if [ "$reached" -lt 7 ]; then
        say "  failed before step 7:  ./recover.sh rollback (previous digests; no data loss)"
    elif [ "$reached" -lt 10 ]; then
        say "  failed at steps 7-9:   ./recover.sh migrate-back if the release is reversible,"
        say "                         else ./recover.sh restore-predeploy --operator EMAIL (no data loss)"
    else
        say "  at the commit point:   forward-fix first (./deploy.sh X.Y.Z+1 --resume);"
        say "                         ./recover.sh status lists the alternatives"
    fi
}

on_exit() {
    local status=$?
    registry_logout
    if [ "$status" -ne 0 ] && [ -f "$STATE_FILE" ] && [ "$(state_get STATUS)" = running ]; then
        state_set STATUS failed
        decision_row
    fi
    exit "$status"
}

refuse_unfinished() {
    [ "$RESUME" = 0 ] || return 0
    if [ -e "$FLAG_MAINTENANCE" ] || [ -e "$FLAG_WORKER" ] \
        || { [ "$(state_get STATUS)" = failed ] && [ "$(reached_step)" -ge 4 ]; }; then
        die "an earlier deploy or recovery did not finish (see ./recover.sh status); decide there, or pass --resume"
    fi
}

require_tools() {
    local tool
    for tool in docker curl flock timeout cosign python3 sha256sum; do
        command -v "$tool" >/dev/null || die "$tool is not installed"
    done
    docker compose version >/dev/null || die "the docker compose plugin is not installed"
}

# cosign 2 cannot read the signatures docker-publish makes with cosign 3: every release would be
# refused at step 2 as unsigned (M11). Said here, with the fix, before the release is fetched.
check_cosign() {
    local found
    found=$(timeout 30 cosign version 2>&1 | python3 ops/checks.py cosign-version - 2>&1) \
        || die "cosign 3 or newer is required (vps-setup.md §4.3): ${found:-cosign version failed}"
    say "cosign $found"
}

check_env_files() {
    local file
    for file in .env app.env; do
        [ -f "$file" ] || die "$file is missing (app.env.production.example, plan H8.6)"
        [ "$(stat -c %a "$file")" = 600 ] || die "$file must be mode 0600"
    done
    if [ -z "$(env_value RESTIC_REPOSITORY)" ] && [ "${DEPLOY_ALLOW_NO_OFFSITE:-0}" != 1 ]; then
        die "RESTIC_REPOSITORY is empty: the pre-deploy dump needs its offsite copy"
    fi
    # The admin is optional (ADR-0030): its allowlist is required, and never open, only while
    # DJANGO_ADMIN_ENABLED turns it on.
    python3 ops/checks.py admin-cidrs "$(env_value ADMIN_ALLOWED_CIDRS)" \
        --enabled "$(env_value DJANGO_ADMIN_ENABLED)" >/dev/null \
        || die "with DJANGO_ADMIN_ENABLED on, ADMIN_ALLOWED_CIDRS in .env names who may reach the admin (runbook vps-setup.md)"
}

# Read-only, before anything changes (ADR-0033): the backup container must be able to write
# backups/, or the pre-deploy dump fails at step 6 with the site closed, and the worker must be
# able to see flags/worker.paused. backups/ is the containers' uid's and 0700 as the helper sees it
# (deploy under a root daemon), or world-writable on a CI runner's root daemon (init.sh --ci).
check_host_directories() {
    require_flags_searchable
    detect_daemon
    local seen
    seen=$(backups_do stat) || die "backups/ cannot be read: run bash init.sh"
    case "$DAEMON_KIND $seen" in
        "root $CONTAINER_UID 700" | "rootless $CONTAINER_UID 700" | "root "*" 777") return 0 ;;
    esac
    local fix="run bash init.sh"
    # init.sh sets the owner only under a rootless daemon; under a root one it is this account's.
    [ "$DAEMON_KIND" = rootless ] || [ "${seen% *}" = "$CONTAINER_UID" ] \
        || fix="the containers write it as uid $CONTAINER_UID: sudo chown $CONTAINER_UID:$CONTAINER_GID backups && chmod 0700 backups"
    die "backups/ is uid ${seen% *} mode ${seen#* } as the $DAEMON_KIND daemon's containers see it, not uid $CONTAINER_UID mode 700: $fix"
}

# Caddy reads its configuration and the maintenance page as uid 1000 (ADR-0034 point 10), which
# under a rootless daemon is a shifted uid that only the "other" bits let in. A checkout made under
# a umask of 077 would stop Caddy at step 4, behind the gates. init.sh sets them; nothing here does.
check_caddy_files() {
    local closed
    closed=$(find caddy \( \( -type d ! -perm -o=rx \) -o \( -type f ! -perm -o=r \) \) \
        -print -quit 2>&1) || die "caddy/ cannot be read: $closed"
    [ -z "$closed" ] \
        || die "$closed is closed to the containers' uid $CONTAINER_UID, so Caddy could not read it: run bash init.sh"
}

# The edge settings (ADR-0034), read-only: a mode outside the allowlist, a trust wider than the
# connector's one address, a certificate that does not name the site or a host Django would refuse
# stops here, with the site open, not at step 4 behind the gates. Then the secret each mode needs:
# the containers' uid's and 0400, as the daemon's containers see it.
check_edge() {
    local found line dir
    # Bind mounts Docker does not create (create_host_path: false): tls/ in every mode, since Caddy
    # mounts it in each, and tunnel/ for the connector. A release before v0.4.0 had neither.
    for dir in tls tunnel; do
        [ "$dir" = tls ] || [ "$(edge_proxy)" = cloudflare ] || continue
        [ -d "$dir" ] && [ ! -L "$dir" ] || die "$dir/ is missing or not a directory: run bash init.sh"
    done
    found=$(python3 ops/checks.py edge --env .env --app-env app.env 2>&1) || die "$found"
    while IFS= read -r line; do say "$line"; done <<<"$found"
    [ "$(edge_tls)" != files ] || require_edge_secret tls/key.pem
    [ "$(edge_proxy)" != cloudflare ] || require_edge_secret tunnel/token
}

require_edge_secret() { # require_edge_secret FILE
    local seen fix="run bash init.sh"
    seen=$(edge_secret_do stat "$1") || die "$1 cannot be read: run bash init.sh"
    [ "$seen" != "$CONTAINER_UID 400" ] || return 0
    # init.sh gives it away only under a rootless daemon; under a root one that takes root.
    [ "$DAEMON_KIND" = rootless ] \
        || fix="sudo chown $CONTAINER_UID:$CONTAINER_GID $1 && sudo chmod 0400 $1"
    die "$1 is uid ${seen% *} mode ${seen#* } as the $DAEMON_KIND daemon's containers see it, not uid $CONTAINER_UID mode 400: $fix"
}

# Caddy itself, with the release's Caddyfile and this installation's settings and files, as it will
# start at step 4: what the check above cannot see (a key that does not match its certificate, a
# file uid 1000 cannot read, a network that clashes with this host's) stops here with the site
# open. Its storage goes to its tmpfs, so the volumes stay as the running Caddy has them.
validate_caddy() {
    local found
    found=$(compose run --rm --no-deps -T -e XDG_DATA_HOME=/tmp/data -e XDG_CONFIG_HOME=/tmp/config \
        caddy caddy validate --config /etc/caddy/Caddyfile </dev/null 2>&1) \
        || die "Caddy refuses this installation's settings or files: nothing changed, the site stays open. $(printf '%s' "$found" | tail -n 3)"
}

# Under a rootless daemon the port driver decides whether the containers see the visitor's address
# (ADR-0033 point 4). One that hides it is refused; one no source names is a warning, since
# a person can still check it from another machine.
check_port_driver() {
    [ "$DAEMON_KIND" = rootless ] || return 0
    _namespace_target
    local found code=0
    found=$(port_driver 2>&1) || code=$?
    case "$code" in
        0) say "port driver: $found" ;;
        3) say "WARNING: the rootless daemon's port driver cannot be read ($found): from another machine, check that /account/sessions/ shows that machine's own address (vps-setup.md §4)" ;;
        *) die "${found:-the port driver could not be checked}. Set DOCKERD_ROOTLESS_ROOTLESSKIT_NET=slirp4netns and DOCKERD_ROOTLESS_ROOTLESSKIT_PORT_DRIVER=slirp4netns in ~/.config/systemd/user/docker.service.d/override.conf, then systemctl --user daemon-reload && systemctl --user restart docker (vps-setup.md §4)" ;;
    esac
}

# Whoever is in the docker group is root on this host (ADR-0033): the runbook's host runs Docker
# rootless and nobody is in it. CI runners and developers' machines use the group, so it is a
# warning, never a refusal.
warn_docker_group() {
    local entry gid members me
    entry=$(getent group docker 2>/dev/null) || return 0
    IFS=: read -r _ _ gid members <<<"$entry"
    me=$(id -un)
    if [[ ",$members," == *",$me,"* ]] || [[ " $(id -G) " == *" $gid "* ]]; then
        say "WARNING: $me is in the docker group, which is root on this host: the runbook's host runs Docker rootless and nobody is in it (vps-setup.md §4, §8)"
    fi
}

# The compose files on this machine must be the release's own. Outside a git checkout (a
# rehearsal, an unpacked archive) there is nothing to compare.
check_checkout() {
    local head
    head=$(git rev-parse HEAD 2>/dev/null) || {
        say "not a git checkout: the compose files' version cannot be compared with the release"
        return 0
    }
    [ "$head" = "$RELEASE_COMMIT" ] || die \
        "this checkout is $head, the release is $RELEASE_COMMIT: git fetch --tags && git switch --detach v$VERSION"
}

# A release that follows a failed one (--resume) goes back to where the failed one started: the
# head saved before that migration and the dump taken before it. Whatever this one then does, even
# failing at its first step, the record keeps that a migration ran and whether it was reversible,
# so recover.sh never takes a resumed deploy for one that changed nothing.
begin_state() {
    local original="" ran=0 irreversible=0
    if [ "$RESUME" = 1 ] && [ "$(state_get STATUS)" != "done" ] && [ "$(reached_step)" -ge 7 ]; then
        ran=1
        original=$(state_get ORIGINAL_DUMP)
        original="${original:-$(state_get DUMP)}"
        [ "$(state_get IRREVERSIBLE)" != 1 ] || irreversible=1
    fi
    rm -f "$STATE_FILE"
    [ -z "$original" ] || state_set ORIGINAL_DUMP "$original"
    [ "$ran" = 0 ] || state_set MIGRATION_RAN 1
    [ "$irreversible" = 0 ] || state_set IRREVERSIBLE 1
    state_set TARGET_VERSION "$VERSION"
    state_set TARGET_APP_DIGEST "$RELEASE_APP_DIGEST"
    state_set TARGET_BACKUP_DIGEST "$RELEASE_BACKUP_DIGEST"
    state_set PREVIOUS_VERSION "$(last_deployed 2)"
    state_set PREVIOUS_APP_DIGEST "$(last_deployed 3)"
    state_set PREVIOUS_BACKUP_DIGEST "$(last_deployed 4)"
    state_set STARTED_AT "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    state_set STEP 2
    state_set STATUS running
}

# Before the gates: restic retries a repository that does not answer for about 15 minutes, which
# step 6 would spend with the site closed. A first deploy's backup creates the repository.
check_offsite() {
    [ -n "$(env_value RESTIC_REPOSITORY)" ] || return 0
    [ -n "$(last_deployed 2)" ] || return 0
    timeout 180 docker compose "${COMPOSE_ARGS[@]}" run --rm --no-deps -T --entrypoint restic \
        backup cat config </dev/null >/dev/null \
        || die "the offsite repository does not answer: nothing changed, the site stays open"
}

# A rootless daemon publishes no port below the kernel's floor for unprivileged ports, and with
# slirp4netns its refusal does not say why: Caddy would not start at step 4, behind the gates.
# Both of the runbook's ways pass (ADR-0033 point 3): the floor lowered to 80, or 80 and 443
# redirected to the unprivileged ports the overlay then publishes. Needs the release's digests.
check_published_ports() {
    [ "$DAEMON_KIND" = rootless ] || return 0
    local floor config found
    floor=$(cat -- "$PROC_ROOT/sys/net/ipv4/ip_unprivileged_port_start" 2>/dev/null) || floor=""
    [[ "$floor" =~ ^[0-9]{1,5}$ ]] \
        || die "net.ipv4.ip_unprivileged_port_start cannot be read: which ports the rootless daemon may publish is unknown"
    # It holds the env files' values: kept in memory and piped, never in a temporary file.
    config=$(compose config --format json) \
        || die "docker compose config failed: which ports the stack publishes is unknown"
    found=$(printf '%s' "$config" | python3 ops/checks.py published-ports - --floor "$floor" 2>&1) \
        || die "$found. Either lower it to 80 (net.ipv4.ip_unprivileged_port_start=80), or keep it, redirect 80 and 443 to 8080 and 8443 and publish those (PUBLISHED_HTTP_PORT and PUBLISHED_HTTPS_PORT in .env): vps-setup.md §4.1, point 3"
    say "published ports: $found"
}

# This process, not .env, carries the new digests until step 8: .env says what is running.
preflight() {
    export APP_DIGEST="$RELEASE_APP_DIGEST" BACKUP_DIGEST="$RELEASE_BACKUP_DIGEST"
    local images
    images=$(compose config --images)
    grep -qxF "$RELEASE_APP_REF" <<<"$images" \
        || die "the compose files do not run $RELEASE_APP_REF: refused"
    grep -qxF "$RELEASE_BACKUP_REF" <<<"$images" \
        || die "the compose files do not run $RELEASE_BACKUP_REF: refused"
    check_published_ports
    # The third-party images are on this machine before the gates: a registry that does not answer
    # must not stall a deploy with the site closed.
    compose pull --quiet caddy db clamd freshclam </dev/null \
        || die "the third-party images could not be pulled: nothing changed, the site stays open"
    if [ "$(edge_proxy)" = cloudflare ]; then
        compose pull --quiet cloudflared </dev/null \
            || die "the tunnel's connector could not be pulled: nothing changed, the site stays open"
    fi
    validate_caddy
    service_running db || compose up -d --no-deps --wait db
    compose run --rm --no-deps -T web migrate-plan </dev/null
    compose run --rm --no-deps -T web check </dev/null
    check_offsite
    # Set above if a migration of the failed release was flagged: this one cannot unflag it.
    [ "$(state_get IRREVERSIBLE)" = 1 ] || state_set IRREVERSIBLE 0
    if [ "$RELEASE_IRREVERSIBLE" = 1 ]; then
        state_set IRREVERSIBLE 1
        confirm_typed "$VERSION" "$CONFIRM" \
            "The manifest of $VERSION flags an irreversible migration: going back means restoring the dump."
    fi
}

backup_before_migrating() {
    local output dump
    output=$(compose run --rm --no-deps -T backup run --wait 1800 \
        --label "pre-deploy-$VERSION" </dev/null) || die "the pre-deploy backup failed"
    dump=$(printf '%s\n' "$output" | tail -n 1)
    # recover.sh restore-predeploy later reads backups/ under this name.
    dump_name_ok "$dump" || die "the backup named no dump"
    state_set DUMP "$dump"
    say "pre-deploy dump: $dump"
}

main() {
    trap on_exit EXIT
    take_lock
    refuse_unfinished
    require_tools
    check_cosign
    check_env_files
    check_host_directories
    check_caddy_files
    check_edge
    check_port_driver
    warn_docker_group

    say "step 2: verifying release $VERSION"
    verify_release "$VERSION" ".release/$VERSION"
    check_checkout
    begin_state

    step 3 "preflight with the new image (read-only)"
    preflight

    step 4 "gates on"
    gates_on
    # A release before v0.4.0 left Caddy's volumes to root; recreated as uid 1000, it reads them.
    start_caddy
    wait_public_status 503 /healthz/ 120 || die "the gate does not answer 503 from outside"

    step 5 "stopping the writers"
    stop_writers
    # What this release changed in the database or Caddy applies here, behind the gates. The
    # Caddyfile is a bind mount: only a restart reads it, and `up` does not see it changed.
    compose up -d --no-deps --wait db caddy
    compose restart caddy
    wait_public_status 503 /healthz/ 120 || die "the gate does not answer 503 after Caddy's restart"

    step 6 "pre-deploy backup"
    backup_before_migrating
    compose stop backup

    step 7 "migrate"
    state_set MIGRATION_RAN 1
    # Removed at every commit point, so one that is here belongs to an unfinished migration.
    [ -s deploy.head ] || migration_head >deploy.head
    compose run --rm --no-deps -T migrate </dev/null

    step 8 "starting the new digests; traffic gated, worker paused"
    use_digests "$VERSION" "$RELEASE_APP_DIGEST" "$RELEASE_BACKUP_DIGEST"
    start_services

    step 9 "verifying internally"
    verify_internal

    step 10 "commit point"
    commit_point

    step 11 "recording"
    record_deployed "$VERSION" "$RELEASE_APP_DIGEST" "$RELEASE_BACKUP_DIGEST" \
        "$(state_get DUMP)" deploy
    state_set STATUS "done"
    state_set DEPLOYED_AT "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    rm -f deploy.head
    say "deployed $VERSION"
}

main
