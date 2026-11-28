#!/usr/bin/env bash
# FinRAG-Saturn T1-4 restore drill - PostgreSQL side (runs INSIDE WSL).
# Invoked by deploy/backup/restore-drill.ps1 (Windows orchestrator):
#   bash restore-drill-pg.sh <drill_dir_on_mnt_d> <backup_dump_path>
#
# Canary round-trip: scratch db finrag_drill gets a canary table, is dumped,
# dropped, restored from the dump, and verified row-by-row. Then the LATEST
# PRODUCTION backup dump is restored into the same scratch db to prove the
# shipped artifact itself is restorable. Scratch db is always cleaned up.
# Emits KEY=VALUE lines for the PowerShell report layer.

set -uo pipefail

DRILL_DIR="${1:?usage: restore-drill-pg.sh <drill_dir> <backup_dump>}"
BACKUP_DUMP="${2:?usage: restore-drill-pg.sh <drill_dir> <backup_dump>}"
CANARY_DUMP="$DRILL_DIR/canary.dump"
SCRATCH="finrag_drill"
PG="podman exec finrag-pg"

fail() { echo "DRILL_FATAL=$*"; exit 1; }

[ -r "$BACKUP_DUMP" ] || fail "backup dump not readable: $BACKUP_DUMP"
mkdir -p "$DRILL_DIR"

# ---- cleanup from any earlier drill -------------------------------------
$PG dropdb -U finrag --if-exists "$SCRATCH" >/dev/null 2>&1

# ---- 1) create scratch + canary data ------------------------------------
# NOTE: psql reads its SQL from a heredoc, so the exec MUST forward stdin
# (podman exec -i). Without -i podman drops the pipe, psql sees EOF, exits 0
# without executing anything, and the drill silently "restores" an empty dump
# (bit us on 2026-11-18; see CANARY_CREATED verification below).
$PG createdb -U finrag "$SCRATCH" || fail "createdb $SCRATCH"
podman exec -i finrag-pg psql -U finrag -d "$SCRATCH" -v ON_ERROR_STOP=1 -q <<'SQL' \
  || fail "canary table/insert failed"
CREATE TABLE finrag_canary (id int PRIMARY KEY, tag text NOT NULL);
INSERT INTO finrag_canary (id, tag) VALUES
  (1,'t1-canary-001'),(2,'t1-canary-002'),(3,'t1-canary-003'),
  (4,'t1-canary-004'),(5,'t1-canary-005');
SQL
CREATED_NOW=$($PG psql -U finrag -d "$SCRATCH" -t -A -c \
  "SELECT count(*) FROM finrag_canary") || fail "canary verification query failed"
[ "$CREATED_NOW" = "5" ] \
  || fail "canary table has $CREATED_NOW rows after insert (expected 5)"
echo "CANARY_CREATED=5"

# ---- 2) dump the scratch db ---------------------------------------------
$PG pg_dump -U finrag -d "$SCRATCH" -Fc > "$CANARY_DUMP" 2>/dev/null \
  || fail "pg_dump scratch failed"
CANARY_DUMP_BYTES=$(stat -c '%s' "$CANARY_DUMP")
echo "CANARY_DUMP_BYTES=$CANARY_DUMP_BYTES"

# ---- 3) drop + fresh scratch, restore from dump --------------------------
# NOTE: the dump files live on the WSL side (/mnt/<drive>); the container cannot
# see those paths, so pg_restore reads them via stdin (podman exec -i).
$PG dropdb -U finrag "$SCRATCH" || fail "dropdb scratch (pre-restore)"
$PG createdb -U finrag "$SCRATCH" || fail "createdb scratch (pre-restore)"
podman exec -i finrag-pg pg_restore -U finrag -d "$SCRATCH" < "$CANARY_DUMP" >/dev/null 2>&1 \
  || fail "pg_restore canary failed"
echo "CANARY_RESTORED=yes"

# ---- 4) verify row count + exact content ---------------------------------
COUNT=$($PG psql -U finrag -d "$SCRATCH" -t -A -c "SELECT count(*) FROM finrag_canary")
TAGS=$($PG psql -U finrag -d "$SCRATCH" -t -A -c \
  "SELECT string_agg(tag, ',' ORDER BY id) FROM finrag_canary")
echo "CANARY_COUNT=$COUNT"
echo "CANARY_TAGS=$TAGS"
EXPECT="t1-canary-001,t1-canary-002,t1-canary-003,t1-canary-004,t1-canary-005"
if [ "$COUNT" = "5" ] && [ "$TAGS" = "$EXPECT" ]; then
  echo "CANARY_PASS=true"
else
  echo "CANARY_PASS=false"
fi

# ---- 5) restore the LATEST production backup into the scratch ------------
# A schema-only or truncated dump would otherwise restore "successfully"
# into an empty schema and be reported as PASS. Require real TABLE DATA.
DATA_ENTRIES=$(podman exec -i finrag-pg pg_restore --list < "$BACKUP_DUMP" \
  | grep -c "TABLE DATA" || true)
echo "BACKUP_TABLE_DATA_ENTRIES=$DATA_ENTRIES"
if [ "$DATA_ENTRIES" -lt 4 ]; then
  echo "BACKUP_PASS=false"
  fail "production dump looks schema-only/truncated (TABLE DATA entries=$DATA_ENTRIES)"
fi
$PG dropdb -U finrag "$SCRATCH" || fail "dropdb scratch (pre-backup-restore)"
$PG createdb -U finrag "$SCRATCH" || fail "createdb scratch (pre-backup-restore)"
podman exec -i finrag-pg pg_restore -U finrag -d "$SCRATCH" < "$BACKUP_DUMP" >/dev/null 2>&1
BACKUP_RC=$?
BACKUP_TABLES=$($PG psql -U finrag -d "$SCRATCH" -t -A -c \
  "SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')")
echo "BACKUP_RESTORE_RC=$BACKUP_RC"
echo "BACKUP_TABLES=$BACKUP_TABLES"
if [ $BACKUP_RC -eq 0 ]; then echo "BACKUP_PASS=true"; else echo "BACKUP_PASS=false"; fi

# ---- 6) always clean up the scratch db -----------------------------------
$PG dropdb -U finrag --if-exists "$SCRATCH" >/dev/null 2>&1
LEFT=$($PG psql -U finrag -d postgres -t -A -c \
  "SELECT count(*) FROM pg_database WHERE datname='$SCRATCH'")
echo "SCRATCH_LEFT=$LEFT"
if [ "$LEFT" = "0" ]; then echo "CLEANUP_PASS=true"; else echo "CLEANUP_PASS=false"; fi

rm -f "$CANARY_DUMP"
echo "DRILL_DONE=true"
