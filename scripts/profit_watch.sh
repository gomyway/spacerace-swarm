#!/bin/sh
# Keep scripts/profit_watch.py running (free endpoints only, never posts). Stop: kill $(cat data/profit/watch.pid)
cd "$(dirname "$0")/.." || exit 1
: "${SPACERACE_API_TOKEN:?set SPACERACE_API_TOKEN}"
mkdir -p data/profit; echo $$ > data/profit/watch.pid
while true; do python3 scripts/profit_watch.py; echo "[profit_watch.sh] exited $?, restarting in 10 s"; sleep 10; done
