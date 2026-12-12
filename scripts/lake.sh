#!/bin/sh
# Keep the $0 data lake running: restart on any exit, stop the Mac from idle-sleeping. Needs SPACERACE_API_TOKEN.
#   SPACERACE_API_TOKEN=... nohup scripts/lake.sh >> data/lake.log 2>&1 &      stop: kill the pid in data/lake.pid
cd "$(dirname "$0")/.." || exit 1
: "${SPACERACE_API_TOKEN:?set SPACERACE_API_TOKEN}"
mkdir -p data
echo $$ > data/lake.pid
while true; do
  caffeinate -i python3 -m sr.lake
  echo "[lake.sh] exited $?, restarting in 5 s"; sleep 5
done
