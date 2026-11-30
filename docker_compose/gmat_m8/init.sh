#!/usr/bin/env bash
# Prepares the gmat-m8 compose stack (plan §7.3).
#
#   bash init.sh                    create .env and app.env from the *.example templates,
#                                   generate every secret, set mode 0600, create backups/ and flags/;
#                                   existing env files get only the keys a later release added
#   bash init.sh --ci               the same, for a CI runner: backups/ is world-writable so the
#                                   container user (uid 1000) can write whatever uid the runner has;
#                                   refused on a rootless daemon
#   bash init.sh --reset-db [--yes] stop the stack and DELETE the database volume (asks first)
#
# Existing env files are never overwritten, and never get back COMPOSE_FILE or
# COMPOSE_PATH_SEPARATOR (Mailpit), which a server deletes. Secrets come from /dev/urandom and
# are written only to the env files; this script prints no secret. backups/ belongs to the
# containers' uid 1000 as the daemon sees it: under a rootless daemon that is a shifted uid, set
# through the helper of ops/common.sh (ADR-0033); run init.sh again whenever the daemon changes.
# So do the edge's secrets once they are in place (tls/key.pem, tunnel/token: ADR-0034), and the
# edge settings are checked last (ops/checks.py edge): run init.sh again after changing them.
set -euo pipefail
umask 077
cd "$(dirname "${BASH_SOURCE[0]}")"
# shellcheck source=ops/common.sh
. ops/common.sh

ci=0
reset_db=0
assume_yes=0
for arg in "$@"; do
    case "$arg" in
        --ci) ci=1 ;;
        --reset-db) reset_db=1 ;;
        --yes) assume_yes=1 ;;
        -h | --help)
            sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            echo "init.sh: unknown option '$arg' (try --help)" >&2
            exit 64
            ;;
    esac
done

# Random material --------------------------------------------------------------------------
# $1 = number of random bytes; URL-safe base64, no padding.
random_b64url() {
    head -c "$1" /dev/urandom | base64 | tr -d '\n=' | tr '+/' '-_'
}

# Passwords and keys are redrawn until they avoid the markers the application and the role
# bootstrap refuse as "placeholders" (a random value can contain one by chance).
looks_like_placeholder() {
    printf '%s' "$1" | tr '[:upper:]' '[:lower:]' | grep -qE \
        'change|placeholder|example|password|secret|replace|xxxx|dev-|test-|build-|insecure|^your-'
}

generate() {
    local kind="$1" value
    while :; do
        case "$kind" in
            __GENERATE_SECRET__) value=$(random_b64url 48) ;;
            __GENERATE_PASSWORD__) value=$(random_b64url 24) ;;
            # A Fernet key is the URL-safe base64 of 32 random bytes, padding included.
            __GENERATE_FERNET__) value=$(head -c 32 /dev/urandom | base64 | tr -d '\n' | tr '+/' '-_') ;;
            *)
                echo "init.sh: unknown generator '$kind'" >&2
                exit 1
                ;;
        esac
        looks_like_placeholder "$value" || break
    done
    printf '%s' "$value"
}

# Replaces every __GENERATE_*__ value of a file in place, one fresh value per occurrence.
fill_generated() {
    local file="$1" tmp line key value
    tmp=$(mktemp "${file}.XXXXXX")
    while IFS= read -r line || [ -n "$line" ]; do
        if [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(__GENERATE_[A-Z]+__)$ ]]; then
            key="${BASH_REMATCH[1]}"
            value=$(generate "${BASH_REMATCH[2]}")
            printf '%s=%s\n' "$key" "$value"
        else
            printf '%s\n' "$line"
        fi
    done <"$file" >"$tmp"
    mv "$tmp" "$file"
}

# Keys a new env file gets but an existing one never gets back: Mailpit for a local stack,
# which a server's .env deletes (vps-setup.md), so a later init.sh must not add them again.
LOCAL_ONLY_KEYS=" COMPOSE_PATH_SEPARATOR COMPOSE_FILE "

# Appends to an existing env file each key of its template that it lacks (introduced by a
# later release): __GENERATE_*__ values are generated, others copied. Prints key names only.
add_missing_keys() { # add_missing_keys FILE TEMPLATE
    local file="$1" template="$2" line key value added=()
    while IFS= read -r line || [ -n "$line" ]; do
        [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || continue
        key="${BASH_REMATCH[1]}"
        value="${BASH_REMATCH[2]}"
        if grep -q "^${key}=" "$file" || [[ "$value" == __FROM_ENV_* ]] \
            || [[ "$LOCAL_ONLY_KEYS" == *" $key "* ]]; then
            continue
        fi
        if [[ "$value" =~ ^__GENERATE_[A-Z]+__$ ]]; then
            value=$(generate "$value")
        fi
        printf '%s=%s\n' "$key" "$value" >>"$file"
        added+=("$key")
    done <"$template"
    if [ "${#added[@]}" -gt 0 ]; then
        echo "init.sh: added to $file: ${added[*]}"
    fi
}

first_value() { # first_value FILE KEY
    sed -n "s/^$2=//p" "$1" | head -n 1
}

# --reset-db ------------------------------------------------------------------------------
if [ "$reset_db" = 1 ]; then
    if [ ! -f .env ]; then
        echo "init.sh: no .env here; nothing to reset" >&2
        exit 1
    fi
    project="gmat-m8"
    if [ "$assume_yes" != 1 ]; then
        printf 'This DELETES the database volume of project "%s" (all data). Type the project name to continue: ' "$project"
        read -r answer
        [ "$answer" = "$project" ] || { echo "init.sh: aborted" >&2; exit 1; }
    fi
    docker compose down --remove-orphans
    docker volume rm "${project}_pg_data" >/dev/null 2>&1 || true
    echo "init.sh: database volume removed; run 'docker compose up -d --build --wait' to start fresh"
    exit 0
fi

# Env files ---------------------------------------------------------------------------------
created=()
if [ ! -f .env ]; then
    cp .env.example .env
    fill_generated .env
    created+=(.env)
else
    add_missing_keys .env .env.example
fi

if [ ! -f app.env ]; then
    cp app.env.example app.env
    fill_generated app.env
    domain=$(first_value .env APP_DOMAIN)
    https_port=$(first_value .env HTTPS_PORT)
    origin="https://${domain:-localhost}"
    if [ -n "${https_port:-}" ] && [ "$https_port" != "443" ]; then
        origin="${origin}:${https_port}"
    fi
    sed -i "s|^DJANGO_ALLOWED_HOSTS=__FROM_ENV_HOSTS__$|DJANGO_ALLOWED_HOSTS=${domain:-localhost}|" app.env
    sed -i "s|^DJANGO_CSRF_TRUSTED_ORIGINS=__FROM_ENV_ORIGINS__$|DJANGO_CSRF_TRUSTED_ORIGINS=${origin}|" app.env
    created+=(app.env)
else
    add_missing_keys app.env app.env.example
fi

if cat .env app.env | grep -vE '^[[:space:]]*#' | grep -qE '__(GENERATE|FROM_ENV)_'; then
    echo "init.sh: an env file still contains an unfilled template value" >&2
    exit 1
fi
chmod 0600 .env app.env

# Directories -------------------------------------------------------------------------------
# flags/ is read by Caddy and the worker (a shifted uid under a rootless daemon): deploy's, 0755.
mkdir -p flags
chmod 0755 flags
# The edge's files (ADR-0034): tls/ for Caddy alone, tunnel/ for cloudflared alone, this account's
# and searchable by the containers' uid, which only "other" lets in under a rootless daemon. Their
# certificates are public; their secrets are given to that uid below, mode 0400.
for dir in tls tunnel; do
    [ ! -L "$dir" ] || die "$dir/ is a symbolic link: make it a directory"
    mkdir -p "$dir"
    chmod 0755 "$dir"
done
for public in tls/cert.pem tunnel/ca.pem; do
    if [ -f "$public" ] && [ ! -L "$public" ] && [ -O "$public" ]; then
        chmod 0644 "$public"
    fi
done

# Each secret in place becomes the containers' uid's, 0400: under a rootless daemon through the
# helper; under a root daemon only root can, so this says how (deploy.sh refuses it otherwise).
give_edge_secrets() {
    local secret seen
    for secret in tls/key.pem tunnel/token; do
        [ -e "$secret" ] || [ -L "$secret" ] || continue
        edge_secret_do give "$secret"
        seen=$(edge_secret_do stat "$secret")
        [ "$seen" = "$CONTAINER_UID 400" ] \
            || say "$secret is uid ${seen% *} mode ${seen#* }: the containers read it as uid $CONTAINER_UID, so give it to them: sudo chown $CONTAINER_UID:$CONTAINER_GID $secret && sudo chmod 0400 $secret"
    done
}

# backups/ is written by the backup container (uid 1000): theirs as the daemon sees it, 0700.
if docker info >/dev/null 2>&1; then
    detect_daemon
    [ "$ci" = 0 ] || [ "$DAEMON_KIND" = root ] \
        || die "--ci is for a CI runner's root daemon: a rootless host never makes backups/ world-writable"
    backups_do prepare
    give_edge_secrets
else
    # Without the daemon no one can tell a CI runner's root daemon from a rootless host.
    [ "$ci" = 0 ] || die "--ci needs the Docker daemon to answer (docker info)"
    # Widens nothing: on a rootless host the backup container cannot write a new one yet, and
    # deploy.sh refuses to start until init.sh has run with the daemon up. An existing one is left
    # as it is: on a rootless host it is the containers' by now, and not this account's to change.
    say "the Docker daemon does not answer: a missing backups/ is created as $(id -un), mode 0700, and the edge's secrets are left as they are. On a rootless host, run init.sh again once the daemon runs (docs/rootless-host.md)"
    [ -e backups ] || [ -L backups ] || mkdir -m 0700 backups
fi
# Read by the scanner's containers, the database and Caddy under their own uid, whatever the
# checkout's umask was (deploy.sh refuses a caddy/ they could not read).
chmod 0644 clamav/clamd.conf clamav/freshclam.conf
chmod -R a+rX ../../docker/postgres/initdb caddy
if [ "$ci" = 1 ]; then
    # A CI runner is not uid 1000; the data is throwaway. Only on a root daemon (above).
    chmod 0777 backups
fi

if [ "${#created[@]}" -gt 0 ]; then
    echo "init.sh: created ${created[*]} (mode 0600, generated secrets; never commit them)"
else
    echo "init.sh: env files already exist and were kept"
fi

# The edge settings, last: what deploy.sh would refuse is said now (ADR-0034).
if ! edge=$(python3 ops/checks.py edge --env .env --app-env app.env 2>&1); then
    echo "init.sh: $edge" >&2
    exit 1
fi
while IFS= read -r line; do echo "init.sh: $line"; done <<<"$edge"
cat <<'EOF'

Next:
  docker compose up -d --build --wait        # https://localhost:8443
  (development)  docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
EOF
