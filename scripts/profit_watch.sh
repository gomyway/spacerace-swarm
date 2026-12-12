#!/bin/sh
# Keep scripts/profit_watch.py running (free endpoints only, never posts). Stop: kill $(cat data/profit/watch.pid)
cd "$(dirname "$0")/.." || exit 1
# Token: SPACERACE_API_TOKEN or ~/.spacerace_team_token (CONTRACTS.md section 1; spacerace.client reads either).
[ -n "$SPACERACE_API_TOKEN" ] || [ -s "$HOME/.spacerace_team_token" ] || { echo "set SPACERACE_API_TOKEN or write ~/.spacerace_team_token" >&2; exit 1; }
mkdir -p data/profit; echo $$ > data/profit/watch.pid
while true; do python3 scripts/profit_watch.py; echo "[profit_watch.sh] exited $?, restarting in 10 s"; sleep 10; done
