# Swarm contract (read before writing code)

Goal: a working Python ground-segment that (1) launches our Starter Lifter from home pad
`earth_woomera` (lat -30.955, elev 167 m, azimuth corridor [-15, 185]) to LEO, (2) operates a
`compute_cluster` payload in orbit to sell `orbital_compute`, (3) returns hardware safely
(booster_landing for Stage 1, atmospheric_reentry for anything coming home).

## HARD RULES
- **NEVER launch or spend money.** No POST to `/v1/company/actions`, no `/v1/company/test-stand/*`,
  no `draw_credit`, no `spot_trade`. Only `$0` GETs (`/v1/catalog`, `/v1/company/whoami`,
  `/v1/market/*`, `/v1/event`, `/v1/rfps`, the docs). The user must approve any live action.
- Any code that can submit live actions defaults to dry-run and requires `--execute` plus
  an interactive `yes` confirmation.
- Token: read from env `SPACERACE_API_TOKEN` (never hard-code it). Base URL
  `https://space-race.durableintel.com`.
- Python 3 stdlib only (+ `websockets` is OK for the ingestor). No other deps.
- Stay in your own files. Do not edit other agents' files.
- Every module leaves a runnable check: `python3 -m tests.test_<module>` (plain asserts, exit 0 = pass).

## Docs (already local)
`docs/skill.md protocol.md actions.md physics.md flight-vm.md schema-openapi.json schema-actions.json
catalog.json whoami.json macro.json`. physics.md §4 = ascent/landing/reentry equations; flight-vm.md = the
onboard VM grammar (no `is`, `try`, `lambda`, `class`, `//=`, `%=`, `**=`; 4000 ops/step).

## Layout / interfaces
- `sr/client.py`            — `Client(token).get(path)`, `.post_actions(actions, execute=False)`; idempotency keys.
- `sr/ingest.py`            — WS stream ingestor -> sqlite `data/stream.db` keyed (stream_epoch, seq).
- `sr/vmcheck.py`           — `check(source:str, entry:str) -> list[str]` errors (grammar + rough op count).
- `sim/flight.py`           — shared-signature local sims: `run_ascent(step, vehicle, pad, azimuth_deg, payload_t, seed=None) -> dict`,
                              `run_booster_landing(step, vehicle, **init)`, `run_reentry(step, capsule, entry_speed_ms, entry_fpa_deg, seed=None)`.
                              Each returns `{"success": bool, "reason": str, "trace": [...], "final": {...}}`.
                              (Ascent agent owns ascent parts, landing agent owns landing parts, reentry agent owns reentry parts —
                              put your part in `sim/ascent.py`, `sim/landing.py`, `sim/reentry.py`; `sim/flight.py` just re-exports.)
- `gnc/ascent.py`, `gnc/booster_landing.py`, `gnc/reentry.py` — each a VM-legal file defining `def step(telem, mem)`.
- `gnc/compute_site.py`     — VM-legal `def step_site(telem, mem)` for the compute cluster.
- `design/vehicle.py`       — prints the blueprint / payload action JSON + mass & delta-v budget.
- `mission/plan.py`         — builds the ordered action list for the whole mission; dry-run by default.
- `mission/daemon.py`       — 1 s fast loop reacting to stream packets (orbit ops, selling compute).
- `sim_ref/`                — independent reference sim for cross-checking.
- `tests/`                  — one test file per module; `tests/run_all.py` runs everything.

Vehicle facts: read `docs/catalog.json` (`modules`, starter lifter `bp_starter_lifter_mk1`, `earth_spaceports`).
Controllers must read everything from `telem` (no hard-coded vehicle mass) so they work for any payload.
