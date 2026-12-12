# ancientscience Space Race: plan (2026-12-12, tools down 15:00 PT, finals 16:30)

## Done
- [x] Contract, schema, oracle; four tracks merged (infra, gnc, agents, economy); macOS CI green
- [x] ascent_v1 qualified on the paid stand (179 x 212.5 km); twin within ~1 km of periapsis
- [x] First orbit (earth_orbit_achieved); lifter lost to overheating (no site program)
- [x] compute-sat-1 live at leo_return, selling orbital compute (~$1.8k/tick)

## Next (in priority order)
1. **More compute satellites.** Each ~$455k, pays back in ~30-40 min at today's price. Watch the clearing price
   (`GET /v1/market/macro`, free): each cluster adds ~4.5 PFLOP/tick of world supply. Stop when marginal price
   no longer pays back before the end of play.
2. **compute fleet pipeline in code.** Turn the manual build -> launch -> deploy steps (docs/qualification.md) into a
   mission in `missions.py` driven by `daemon.py`, verified by `action_receipt` / `event` packets; no state polling.
3. **Harden compute_site_v1.** React to anomalies seen in orbit: coolant Loop-A leak -> `coolant_loop=2`;
   cryo ullage on lifters -> `cryocooler_kw`; keep the compute junction under 335 K.
4. **Booster recovery.** A `booster_script` for RTLS/ASDS (touchdown <= 3.5 m/s, Max-Q <= 72 kPa) keeps Stage 1 and
   cuts the next lifter's Stage-1 build cost by 62%. Needs > 0.1 t S1 fuel at separation (ascent_v1 burns it to 0 today).
5. **Strategist live.** Run `strategist.propose` with Claude Fable 5.2 on the stream DB every N ticks: RFP bids
   (35-100% of ceiling), listings/tariffs, where to put the next satellite. Directives stay `proposed` until approved.
6. **Durable.** We have no Durable token/endpoint yet; ask organizers. Missions map 1:1 onto durable workflow steps.
7. **Demo at 15:00.** /status endpoint (status.status), decision log (decisions_log), this repo's docs, live leaderboard.

## Rules
- Every paid stand run is $2,000 (flight) / $750 (autonomy): fly the twin first.
- Never poll `GET /v1/company/state`; read the stream.
- Only `control.dispatch` (or a script with fixed idempotency keys) posts actions; one person fires at a time.

## Owners
Leo + Claude swarm (Shepherds T9281-T9284 on the swarm-hackathon billing org). Pramod, Alan: pick an item above,
say so in the team chat, push a branch.
