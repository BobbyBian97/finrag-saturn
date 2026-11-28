#!/usr/bin/env bash
# FinRAG-Saturn T1-4 middleware backup: PG / Qdrant / Meili / Valkey + .env.
# Runs INSIDE WSL Ubuntu-22.04 (default user root). Stages plaintext
# artifacts + a manifest into finrag-saturn-local/backups on D: (never C:).
# Encryption, plaintext wipe and the off-machine approval log are done
# afterwards on the Windows side by deploy/backup/encrypt-backups.ps1.
#
# Usage (from the repo root; WSL inherits the Windows cwd as /mnt/<drive>/...):
#   wsl.exe -d Ubuntu-22.04 bash deploy/backup/backup-middleware.sh
# Overridable env vars:
#   FINRAG_BACKUP_STAGING  staging dir   (default <local>/backups/t1/staging)
#   FINRAG_SECRETS_FILE    secrets env   (default <local>/secrets/middleware/finrag-secrets.env,
#                                         falling back to /root/finrag-secrets.env)
#   FINRAG_ENV_SRC         config env    (default <local>/config/.env)
#   FINRAG_QDRANT_URL      (default http://127.0.0.1:6333)
#   FINRAG_MEILI_URL       (default http://127.0.0.1:7700)
#
# Empty-state policy: PG dumps even when empty (valid restore base); Qdrant
# with 0 collections and Meili with 0 indexes emit an "empty" marker file
# instead of a payload (business data only appears after T2); Valkey always
# has its dump.rdb. Secret values are never printed and never passed on a
# command line (Meili and Qdrant auth headers go through curl -K - on
# stdin, Valkey via the in-container secret file, mirroring the Quadlet
# HealthCmd pattern).
#
# WP-3 3a/3b linkage: the repo .env (FINRAG_TOTP_ENC_KEY / Qdrant API key /
# PG DSN ...) is staged as env-<ts>.env and rides the same age chain. Since
# Qdrant enforces its API key (3b), all Qdrant calls here must present it;
# without it the backup dies closed rather than silently producing 401s.
# QDRANT_API_KEY therefore became a REQUIRED secrets-file entry.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
LOCAL_DIR="${FINRAG_LOCAL_DIR:-$REPO_ROOT/../finrag-saturn-local}"
if [ -n "${FINRAG_SECRETS_FILE:-}" ]; then
  SECRETS_FILE="$FINRAG_SECRETS_FILE"
elif [ -r "$LOCAL_DIR/secrets/middleware/finrag-secrets.env" ]; then
  SECRETS_FILE="$LOCAL_DIR/secrets/middleware/finrag-secrets.env"
else
  SECRETS_FILE=/root/finrag-secrets.env
fi
ENV_SRC="${FINRAG_ENV_SRC:-$LOCAL_DIR/config/.env}"
STAGING="${FINRAG_BACKUP_STAGING:-$LOCAL_DIR/backups/t1/staging}"
QDRANT_URL="${FINRAG_QDRANT_URL:-http://127.0.0.1:6333}"
MEILI_URL="${FINRAG_MEILI_URL:-http://127.0.0.1:7700}"
TS="$(date +%Y%m%d-%H%M%S)"
PRODUCED=()

step()  { printf '[backup %s] %s\n' "$TS" "$*"; }
die()   { printf '[backup %s] FATAL: %s\n' "$TS" "$*" >&2; exit 1; }

# --- load secrets (values stay in the process env, never echoed) ----------
[ -r "$SECRETS_FILE" ] || die "secrets file not readable: $SECRETS_FILE"
set -a
# shellcheck disable=SC1090
. "$SECRETS_FILE"
set +a
[ -n "${MEILI_MASTER_KEY:-}" ] || die "MEILI_MASTER_KEY missing from $SECRETS_FILE"
[ -n "${QDRANT_API_KEY:-}" ] || die "QDRANT_API_KEY missing from $SECRETS_FILE (WP-3 3b: Qdrant enforces auth; the backup must present the key)"

mkdir -p "$STAGING"
step "staging dir: $STAGING"

# --- repo .env: app master keys ride the backup chain (WP-3 3a) -----------
# .env holds FINRAG_TOTP_ENC_KEY (AES-GCM master key for TOTP secrets).
# Lose it and every restored TOTP binding is permanently unusable: the
# enc:v1: ciphertexts in the restored PG cannot be decrypted, so all
# users would have to re-enroll. Staged here, age-encrypted by
# encrypt-backups.ps1 together with the rest (never left in plaintext
# staging long-term, never printed).
[ -r "$ENV_SRC" ] \
  || die "config .env not readable: $ENV_SRC (TOTP enc key must ride the backup chain)"
cp "$ENV_SRC" "$STAGING/env-$TS.env"
PRODUCED+=("$STAGING/env-$TS.env")
step "config .env staged: env-$TS.env ($(stat -c '%s' "$ENV_SRC") bytes)"

# Middleware credentials (PG/Valkey/Meili/Qdrant) must ride the same
# encrypted chain; without them a restored stack cannot authenticate.
if [ -r "$SECRETS_FILE" ]; then
  install -m 600 "$SECRETS_FILE" "$STAGING/secrets-$TS.env"
  PRODUCED+=("$STAGING/secrets-$TS.env")
  step "middleware secrets staged: secrets-$TS.env"
fi

# --- MinIO: object data first ("objects before database") ------------------
# Volume export is a filesystem-level copy; run during a quiet window for
# strict consistency. It is still far better than restoring PG pointers to
# objects that were never backed up.
step "MinIO: export volume minio-data"
if podman volume export minio-data -o "$STAGING/minio-$TS.tar"; then
  PRODUCED+=("$STAGING/minio-$TS.tar")
  step "MinIO volume staged: minio-$TS.tar"
else
  die "minio-data volume export failed (is finrag-minio/minio-data present?)"
fi

# --- PostgreSQL: custom-format dump of the finrag database ----------------
# Local unix-socket auth inside the container is trust, no password needed.
step "PG: pg_dump -U finrag -d finrag -Fc"
if podman exec finrag-pg pg_dump -U finrag -d finrag -Fc > "$STAGING/pg-$TS.dump" \
     2> "$STAGING/pg-$TS.stderr.log"; then
  PRODUCED+=("$STAGING/pg-$TS.dump")
  rm -f "$STAGING/pg-$TS.stderr.log"
else
  die "pg_dump failed, see $STAGING/pg-$TS.stderr.log"
fi

# --- Qdrant: snapshot per collection, or an empty marker ------------------
# WP-3 3b: Qdrant enforces the API key, so every call here must carry it.
# The key never appears in curl's argv (visible via ps): the header is fed
# on stdin as a curl config (-K -), one process per call, mirroring the
# Meili pattern below.
qdrant_curl() {
  printf 'header = "api-key: %s"\n' "$QDRANT_API_KEY" \
    | curl -sf -K - "$@"
}
# GET /collections returns objects ({"name": ...}); only the plain name may
# go into a URL. Printing the dict (the pre-fix bug) produced broken
# ".../collections/{'name': 'x'}/snapshots" URLs once real collections exist.
step "Qdrant: enumerate collections"
COLLECTIONS="$(qdrant_curl "$QDRANT_URL/collections" \
  | python3 -c 'import sys,json
for c in json.load(sys.stdin)["result"]["collections"]:
    print(c["name"])' || die 'GET /collections failed (Qdrant auth? QDRANT_API_KEY in secrets file)')"
if [ -z "$COLLECTIONS" ]; then
  note="$STAGING/qdrant-empty-$TS.txt"
  cat > "$note" <<EOF
FinRAG-Saturn Qdrant backup - EMPTY STATE
run: $TS
The Qdrant instance reported 0 collections at backup time (business
collections are created in T2). To restore: deploy the stack, then let the
application (or T2 restore drill) re-create collections/indexes from source
data; there is no vector payload to restore in this run.
EOF
  PRODUCED+=("$note")
  step "Qdrant: 0 collections -> $(basename "$note")"
else
  while IFS= read -r c; do
    [ -n "$c" ] || continue
    step "Qdrant: snapshot collection '$c'"
    snap_name="$(qdrant_curl -X POST "$QDRANT_URL/collections/$c/snapshots" \
      | python3 -c 'import sys,json; print(json.load(sys.stdin)["result"]["name"])' \
      || die "snapshot create failed for $c")"
    qdrant_curl "$QDRANT_URL/collections/$c/snapshots/$snap_name" \
      -o "$STAGING/qdrant-${c}-${TS}.snapshot" \
      || die "snapshot download failed for $c ($snap_name)"
    PRODUCED+=("$STAGING/qdrant-${c}-${TS}.snapshot")
  done <<< "$COLLECTIONS"
fi

# --- Meilisearch: dump task, poll, copy from volume; or an empty marker ---
# The master key never appears in curl's argv (visible via ps): the header
# is fed on stdin as a curl config (-K -), one process per call.
meili_curl() {
  printf 'header = "Authorization: Bearer %s"\n' "$MEILI_MASTER_KEY" \
    | curl -sf -K - "$@"
}
step "Meili: count indexes"
N_INDEXES="$(meili_curl "$MEILI_URL/indexes?limit=1" \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["total"])' \
  || die 'GET /indexes failed (auth?)')"
if [ "$N_INDEXES" = "0" ]; then
  note="$STAGING/meili-empty-$TS.txt"
  cat > "$note" <<EOF
FinRAG-Saturn Meilisearch backup - EMPTY STATE
run: $TS
The Meilisearch instance reported 0 indexes at backup time (business
indexes are created in T2). To restore: deploy the stack, then let the
application (or T2 restore drill) re-create settings/documents from source
data; there is no index payload to restore in this run.
EOF
  PRODUCED+=("$note")
  step "Meili: 0 indexes -> $(basename "$note")"
else
  step "Meili: POST /dumps ($N_INDEXES index(es))"
  task_uid="$(meili_curl -X POST "$MEILI_URL/dumps" \
    | python3 -c 'import sys,json; print(json.load(sys.stdin)["taskUid"])' \
    || die 'POST /dumps failed')"
  dump_uid=""
  for _ in $(seq 1 60); do   # poll up to ~120s
    task_json="$(meili_curl "$MEILI_URL/tasks/$task_uid")"
    status="$(printf '%s' "$task_json" \
      | python3 -c 'import sys,json; print(json.load(sys.stdin)["status"])')"
    case "$status" in
      succeeded)
        # Meili task shape: dumpCreation tasks carry details.dumpUid
        # ("content" does not exist; the old key only ever failed silently
        # because pre-T2 the instance had 0 indexes and this path was dead).
        dump_uid="$(printf '%s' "$task_json" \
          | python3 -c 'import sys,json; print(json.load(sys.stdin)["details"]["dumpUid"])')"
        break ;;
      failed) die "Meili dump task $task_uid failed" ;;
      *) sleep 2 ;;
    esac
  done
  [ -n "$dump_uid" ] || die "Meili dump task $task_uid did not finish in time"
  # meilisearch v1.15 no longer serves GET /dumps/<uid> (empirically 404 even
  # while /meili_data/dumps/<uid>.dump exists) - copy the finished dump out
  # of the container volume instead, same pattern as the Valkey dump.rdb.
  step "Meili: copy dump $dump_uid out of the container"
  podman cp "finrag-meili:/meili_data/dumps/$dump_uid.dump" \
    "$STAGING/meili-dump-$TS.dump" || die "dump copy failed"
  PRODUCED+=("$STAGING/meili-dump-$TS.dump")
fi

# --- Valkey: BGSAVE into the /data volume, then copy dump.rdb out ---------
# Password stays off every command line: the container reads it from the
# secret file mounted at /run/secrets/valkey_password (HealthCmd pattern).
# NOTE: `dir` is a *protected* config in valkey 8 - CONFIG SET dir /data is
# rejected at runtime ("can't set protected config"). The deployment already
# runs the server with dir=/data (the finrag-valkey-data volume), so we only
# VERIFY it here and then BGSAVE into it.
step "Valkey: verify dir=/data + BGSAVE"
VK_SH='REDISCLI_AUTH=$(cat /run/secrets/valkey_password) valkey-cli'
cur_dir="$(podman exec finrag-valkey sh -c "$VK_SH CONFIG GET dir" \
  | tr -d '\r' | tail -n 1)" || die 'valkey CONFIG GET failed (auth?)'
[ "$cur_dir" = "/data" ] \
  || die "valkey dir is '$cur_dir', expected /data (protected, cannot CONFIG SET)"
podman exec finrag-valkey sh -c "$VK_SH BGSAVE" | grep -q . \
  || die 'valkey BGSAVE failed'
for _ in $(seq 1 30); do   # poll up to ~60s for the background save
  in_prog="$(podman exec finrag-valkey sh -c \
    "$VK_SH INFO persistence" | tr -d '\r' \
    | sed -n 's/^rdb_bgsave_in_progress:\([0-9]*\)$/\1/p')"
  [ "$in_prog" = "0" ] && break
  sleep 2
done
[ "${in_prog:-1}" = "0" ] || die 'valkey BGSAVE did not complete in time'
podman cp finrag-valkey:/data/dump.rdb "$STAGING/valkey-$TS.rdb" \
  || die 'podman cp dump.rdb failed'
PRODUCED+=("$STAGING/valkey-$TS.rdb")

# --- manifest: filename / sha256 / bytes for everything this run ----------
MANIFEST="$STAGING/manifest-$TS.txt"
{
  echo "# FinRAG-Saturn middleware backup manifest"
  echo "# run: $TS   host: $(uname -n)   staging: $STAGING"
  echo "# columns: filename<TAB>sha256<TAB>bytes"
  for f in "${PRODUCED[@]}"; do
    printf '%s\t%s\t%s\n' \
      "$(basename "$f")" \
      "$(sha256sum "$f" | awk '{print $1}')" \
      "$(stat -c '%s' "$f")"
  done
} > "$MANIFEST"
PRODUCED+=("$MANIFEST")

step "manifest written: $(basename "$MANIFEST")"
step "done. artifacts this run:"
for f in "${PRODUCED[@]}"; do
  printf '    %10s bytes  %s\n' "$(stat -c '%s' "$f")" "$(basename "$f")"
done
