#!/bin/bash
# Stage 9 (simulation only): keep the paper desk running on live data, and start it again a minute after it
# stops (a crash, a network failure). Run from anywhere, and again after a restart of the machine:
#     setsid nohup scripts/stage9_watchdog.sh > /dev/null 2>&1 &
# Bot sleeve: the pools that passed the safety checks (holder rule b) on 2026-12-07. Copy sleeve: copy_traders.txt.
# Everything goes to data/stage9/ (git-ignored): the desk database and the run log.
# To stop the desk for a restart test: kill (SIGTERM) its python process; started in the background it ignores
# Ctrl-C (SIGINT). Each step is one database transaction, so nothing is left half-written.
set -u
cd "$(dirname "$0")/.."
mkdir -p data/stage9
[ -f data/stage9/started ] || date -u +%s > data/stage9/started  # when the run began (kept across restarts)
DB=data/stage9/stage9.db
POOLS="--pool Bzc9NZfMqkXR6fz1DBph7BDf9BroyEf6pnzESP7v5iiw --pool DSUvc5qf5LJHHV5e2tD184ixotSnCnwj7i4jJa4Xsrmt"  # Fartcoin, BOME
while true; do
  echo "$(date -u +%FT%TZ) watchdog: starting the desk" >> data/stage9/run.log
  .venv/bin/python -u -m scheme1.desk.cli --db "$DB" run $POOLS --traders copy_traders.txt >> data/stage9/run.log 2>&1
  rc=$?  # before anything else changes $?
  echo "$(date -u +%FT%TZ) watchdog: the desk stopped (exit $rc), starting it again in 60 s" >> data/stage9/run.log
  sleep 60
done
