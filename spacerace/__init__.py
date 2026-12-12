"""ancientscience Space Race ground segment (Mountain View swarm hackathon, 2026-12-12)."""

import os as _os

# Team spending hold (Leo, issue #5). Every script that can spend refuses while HOLD is True: scripts/fly.py,
# scripts/tender_mission.py, scripts/meo_compute.py, and autopilot/guard_v2 paid or deploy steps.
# ON by default. After the 15:00 PT code freeze it is switched by environment only (Leo, 2026-12-12):
#   SPACERACE_HOLD=0  -> off, for that process and its children (the sky autopilot service sets it)
#   unset or anything else -> on
HOLD = _os.environ.get('SPACERACE_HOLD', '1').strip() != '0'
