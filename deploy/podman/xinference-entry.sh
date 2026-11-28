#!/bin/sh
# FinRAG-Saturn WP-4 fix F1 (2026-11-21) - Xinference staggered start + I/O de-prioritization.
#
# Motivation: WP-4 real-reboot drill record, 2026-11-21, section 5.4-F1
# (docs dir, Chinese filename, not committed to git). The drill (A-clock
# 1153s, FAIL) showed Xinference's
# cold start (torch + ~5GB model reads) saturating the 5400rpm D: HDD for
# ~12 minutes, which starved the API/worker/Streamlit imports (PageIn stalls
# for 16 minutes) and the embedding warm-up. Two best-effort mitigations:
#   1. Stagger: when the WSL VM just booted (/proc/uptime < 900s), sleep
#      300s first so torch/model cold reads do not compete with the boot
#      chain's own cold reads on the same spinning disk. Late restarts
#      (uptime >= 900s, e.g. controlled service restarts) skip the delay.
#   2. ionice: run xinference-local at best-effort idle I/O priority
#      (class 2, level 7) when ionice exists in the image; if absent,
#      start plainly. Best-effort by design: on schedulers that ignore
#      ioprio this is a no-op, never a failure.
#
# /proc/uptime inside the container is the WSL VM kernel uptime (containers
# share the host kernel) - the boot clock that matters for the stagger.
#
# Invoked as "/bin/sh /usr/local/bin/finrag-xinference-entry.sh" by the
# Quadlet unit deploy/podman/finrag-xinference.container. The script file
# is ro-bind-mounted from /mnt/d (drvfs carries no Unix exec bit), which is
# exactly why the unit invokes it through /bin/sh instead of directly.

UP_SECONDS=$(cut -d. -f1 /proc/uptime 2>/dev/null || echo 999999)
case "$UP_SECONDS" in
    ''|*[!0-9]*) UP_SECONDS=999999 ;;
esac
if [ "$UP_SECONDS" -lt 900 ]; then
    echo "xinference-entry: uptime ${UP_SECONDS}s < 900s; sleeping 300s before start (boot stagger, WP-4 F1)"
    sleep 300
else
    echo "xinference-entry: uptime ${UP_SECONDS}s >= 900s; no stagger delay"
fi

# Fresh-volume bootstrap: xinference v4 does not relaunch models from plain
# launch history, and the autostart registry lives in XINFERENCE_HOME. On a
# brand-new volume nobody has registered the reranker, so /v1/rerank would
# 404 forever. Register it once the server answers; duplicate registrations
# are harmless (logged, not fatal). Runs in the background so a slow model
# download never blocks the supervisor's startup probe.
(
    i=0
    while [ "$i" -lt 150 ]; do
        if curl -sf http://127.0.0.1:9997/v1/models >/dev/null 2>&1; then
            curl -sf -X POST http://127.0.0.1:9997/v1/autostart/models \
                -H 'Content-Type: application/json' \
                -d '{"model_name":"bge-reranker-v2-m3","model_uid":"bge-reranker-v2-m3","model_type":"rerank","enabled":true,"priority":100,"max_retries":20,"retry_interval_seconds":30}' \
                && echo "xinference-entry: autostart registered bge-reranker-v2-m3" \
                || echo "xinference-entry: autostart registration returned non-2xx (already registered?)"
            exit 0
        fi
        i=$((i + 1))
        sleep 2
    done
    echo "xinference-entry: server did not answer within 300s; autostart not registered" >&2
) &

if command -v ionice >/dev/null 2>&1; then
    exec ionice -c2 -n7 xinference-local -H 0.0.0.0 -p 9997
fi
exec xinference-local -H 0.0.0.0 -p 9997
