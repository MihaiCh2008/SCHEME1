#!/bin/bash
# Stage 9: check the running desk's records every hour (verify, audit, status) and replay its recorded inputs
# at hour 20, before they are deleted at 24 hours (D11). Results go to data/stage9/checks.log.
#     setsid nohup scripts/stage9_checks.sh > /dev/null 2>&1 &
set -u
cd "$(dirname "$0")/.."
DB=data/stage9/stage9.db
desk() { .venv/bin/python -m scheme1.desk.cli --db "$DB" "$@"; }
for hour in $(seq 1 2000); do
  sleep 3600
  {
    echo "== $(date -u +%FT%TZ) hour $hour"
    desk verify
    desk audit
    if [ "$hour" -eq 20 ]; then desk replay-check; fi
    desk status | head -n 4
  } >> data/stage9/checks.log 2>&1
done
