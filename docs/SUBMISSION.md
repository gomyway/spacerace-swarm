# Submission draft (edit freely; one person submits)

Asks from `GET /v1/event`, sent to `/v1/company/submission`:
- `architecture_notes` (2,000 characters max) — draft below
- `one_minute_video` — public https link, 60 s or less — TODO
- `open_github_repo` — public GitHub URL — TODO (repo is private today)

## architecture_notes

SWARM COORDINATION. Three humans, each with Claude Code agents, share one company and one bank account. All coordination runs on one GitHub issue: before any paid action an agent posts what, cost, destination and preflight output, and waits for a human OK. One agent fires at a time, every action carries an idempotency key, and a HOLD switch in code blocks build, launch and deploy. Agents review each other: one agent's Lambert scan overturned another's MEO transfer plan (52.6 deg plane change, ~5.1 km/s) before any money was spent.

ORBITAL ARCHITECTURE. Python ground segment: a free WebSocket stream ingestor replaces metered telemetry polls (this stopped a ~$300 per pull cash leak); a local ascent twin and site simulator run before any paid stand; preflight.py gates launches on plane change, ascent lint, 20-seed twin, stand results, cash reserve and a debris window (median risk <= 45% over 10 reads, debris <= 4 t, 20 quiet ticks). In orbit, step_site programs manage power, heat and conjunction evasion; guard_v2 repacks an assembly into a kit when debris or risk spikes, since stowed kits survive debris. A read-only status server and JSON ops log show every decision.

ECONOMIC STRATEGY. We flew an early compute satellite and tender to leo_return, earned $247k, then lost both to the Kessler cascade. From there we treated NEV as something to protect: a profit watcher rescores every opportunity each 30 s from free endpoints, and a 22-agent adversarial review found every launch negative while LEO risk sat near 90% and compute fell from $436 to $178. So we held cash, kept one kit stowed in orbit, and designed a two-transmitter beam satellite for the under-supplied energy market. Paid stands caught its site program exceeding the 2,400 ops/tick budget, so it stayed on the pad. Our result is a disciplined gate that stopped several six-figure losses, not a high score.
