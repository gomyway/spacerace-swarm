#!/bin/sh
# Entry point. SPACERACE_API_TOKEN comes from a Container Apps secret / Key Vault reference, never the image.
set -eu
mkdir -p /app/data/autopilot
[ -n "${SPACERACE_API_TOKEN:-}" ] || { echo "SPACERACE_API_TOKEN not set"; exit 2; }
# Only ONE live autopilot per company: state.json is local to each host, so two would double-fire paid steps.
# ARM=1 is set only after the other host (sky) is stopped.
if [ "${ARM:-0}" != "1" ]; then touch /app/data/STOP; echo "not armed: data/STOP set (free reads + guard stow only)"; fi
cp -n /app/deploy/azure/approvals.example.json /app/data/approvals.json 2>/dev/null || true
exec python3 scripts/autopilot.py --leo-rule --guard ${AUTO_PAID:+--auto-paid} ${AUTOPILOT_ARGS:-}
