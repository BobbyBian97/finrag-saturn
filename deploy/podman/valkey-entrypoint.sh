#!/bin/sh
# FinRAG-Saturn: Valkey entrypoint wrapper (installed to /etc/finrag/).
#
# Reads requirepass from the Podman secret, writes it into a 0600 config
# file owned by the image's unprivileged "valkey" user, then execs
# valkey-server with dropped privileges (same mechanism as the image's
# own docker-entrypoint.sh, i.e. setpriv).
#
# Why not `valkey-server --requirepass "$(cat ...)"`: that would put the
# password in the process arguments, visible to `ps` inside the container
# and in `podman inspect`. The config-file route keeps it out of the
# process list; the file is root+valkey readable only (umask 077 + chown).
#
# The file lives in the container's /tmp, which is ephemeral (recreated
# on every container start), so the secret is never persisted to disk in
# plaintext on the host volume.
set -eu

SECRET_FILE="${VALKEY_SECRET_FILE:-/run/secrets/valkey_password}"
if [ ! -r "$SECRET_FILE" ]; then
    echo "finrag-valkey: secret file $SECRET_FILE missing or unreadable" >&2
    exit 1
fi

CONF=/tmp/finrag-valkey.conf
umask 077
printf 'requirepass %s\n' "$(cat "$SECRET_FILE")" > "$CONF"
chown valkey:valkey "$CONF"

exec setpriv --reuid=valkey --regid=valkey --clear-groups \
    -- valkey-server "$CONF" --appendonly yes
