#!/usr/bin/env bash
# The whole demo end-to-end test, as CI runs it. Run from the repository root. Needs Docker with Compose v2 and python3.
#   deploy/demo_ci/run.sh          # up, check, web restart test, nightly reset test, down -v
# Stops the stack and deletes its data when it ends, also after a failure (the logs are printed first).
set -uo pipefail
compose=(docker compose -p demo-ci -f demo/compose.yml -f deploy/demo_ci/compose.override.yml)
reset=("${compose[@]}" -f deploy/demo_ci/compose.reset.yml)
status=0
trap '[ "$status" = 0 ] || "${compose[@]}" logs --no-color --tail 200; "${compose[@]}" down -v --remove-orphans' EXIT

[ "$status" = 0 ] && { "${compose[@]}" up -d --build || status=1; }
[ "$status" = 0 ] && { python3 deploy/demo_ci/e2e.py check || status=1; }
[ "$status" = 0 ] && { "${compose[@]}" restart web || status=1; }
[ "$status" = 0 ] && { python3 deploy/demo_ci/e2e.py web-restart || status=1; }
[ "$status" = 0 ] && { log="$("${compose[@]}" logs web)"; grep -q "open ask jobs of the last web server" <<<"$log" || { echo "FAIL web did not read the open ask jobs"; status=1; }; }
[ "$status" = 0 ] && { "${reset[@]}" up -d core || status=1; }
[ "$status" = 0 ] && { python3 deploy/demo_ci/e2e.py reset || status=1; }
[ "$status" = 0 ] && { log="$("${compose[@]}" logs core)"; grep -q "nightly reset" <<<"$log" || { echo "FAIL core did not log the nightly reset"; status=1; }; }
exit "$status"
