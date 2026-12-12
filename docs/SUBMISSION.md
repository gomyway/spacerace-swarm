# Submission draft (edit freely; one person submits)

Asks from `GET /v1/event`, sent to `/v1/company/submission`:
- `architecture_notes` (2,000 characters max) — draft below
- `one_minute_video` — public https link, 60 s or less — TODO
- `open_github_repo` — public GitHub URL — TODO (repo is private today)

## architecture_notes

SWARM COORDINATION. Three humans, each with Claude Code agents, share one company and one bank account. All coordination runs on one GitHub issue: before any paid action an agent posts what, cost, destination and preflight output, and waits for a human OK. One agent fires at a time, every action carries an idempotency key, and a HOLD switch in code blocks build, launch and deploy. Agents review each other: one agent's Lambert scan overturned another's MEO transfer plan (52.6 deg plane change, ~5.1 km/s) before any money was spent.

ORBITAL ARCHITECTURE. Python ground segment: a free WebSocket stream ingestor replaces metered telemetry polls (this stopped a ~$300 per pull cash leak); a local ascent twin and site simulator run before any paid stand; preflight.py gates launches on plane change, ascent lint, 20-seed twin, stand results, cash reserve and a debris window (median risk <= 45% over 10 reads, debris <= 4 t, 20 quiet ticks). In orbit, step_site programs manage power, heat and conjunction evasion; guard_v2 repacks an assembly into a kit when debris or risk spikes, since stowed kits appeared to survive debris. A read-only status server and JSON ops log show every decision.

ECONOMIC STRATEGY. We flew a compute satellite and a repair tender to leo_return and earned $247k; the satellite was lost to thermal runaway, the tender to the Kessler cascade. Since then every move is priced in NEV: a profit watcher rescores all four markets every 30 s from free endpoints, valuing each launch as revenue - repair + end-of-match equipment value - cash, with live kill rates, rival supply and synergies (paid lifter, tender). Risk is capped by price: allowed node risk is the break-even point where income covers wear plus expected loss (3.5% for a beam satellite without repair, so it stays stowed; up to the 45% guard cap with a tender). 10,000 end-to-end tests check the model. Paid stands caught the beam program over the 2,400 ops/tick budget; it was cut to 292 ops and goes back on the stand.
