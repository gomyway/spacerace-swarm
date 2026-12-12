#!/bin/sh
# Keep sr.sales (free license auto-accept) running. Needs SPACERACE_API_TOKEN. Stop: kill $(cat data/sales.pid)
cd "$(dirname "$0")/.." || exit 1
: "${SPACERACE_API_TOKEN:?set SPACERACE_API_TOKEN}"
mkdir -p data; echo $$ > data/sales.pid
while true; do python3 -m sr.sales; echo "[sales.sh] exited $?, restarting in 10 s"; sleep 10; done
