#!/bin/bash
# Stage 9: check the running desk's records every hour at 5 past (verify, audit, status), and replay its
# recorded inputs while the run is younger than 23 hours, before they are deleted at 24 hours (D11). The
# checks only read, so they are safe while the desk writes. Results go to data/stage9/checks.log.
# After a restart of the machine, start it again (it waits for the next check time):
#     setsid nohup scripts/stage9_checks.sh > /dev/null 2>&1 &
set -u
cd "$(dirname "$0")/.."
mkdir -p data/stage9
DB=data/stage9/stage9.db
[ -f data/stage9/started ] || date -u +%s > data/stage9/started  # when the run began (kept across restarts)
desk() { .venv/bin/python -m scheme1.desk.cli --db "$DB" "$@"; }
while true; do
  sleep $(( 3600 - $(date +%s) % 3600 + 300 ))
  hour=$(( ($(date +%s) - $(cat data/stage9/started)) / 3600 ))
  {
    echo "== $(date -u +%FT%TZ) hour $hour of the run"
    desk verify
    desk audit
    if [ "$hour" -lt 23 ]; then desk replay-check; fi
    desk status | sed -n 1,4p
  } >> data/stage9/checks.log 2>&1
done
