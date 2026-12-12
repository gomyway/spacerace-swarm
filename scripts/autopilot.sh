#!/bin/sh
# Keep the autopilot running unattended: restart 2 s after any exit, keep the Mac awake. Stop with Ctrl-C, or
# `touch data/STOP` to freeze every paid step (the loop keeps watching and stowing). Args pass through, e.g.
#   SPACERACE_API_TOKEN=... scripts/autopilot.sh --score-tick 7900          (add --auto-paid only with approvals.json)
cd "$(dirname "$0")/.." || exit 1
while true; do
  caffeinate -i python3 scripts/autopilot.py "$@"
  echo "[autopilot.sh] exited $?; restarting in 2 s" >&2
  sleep 2
done
