# ancientscience Space Race: design

Team ancientscience (co-36906), home spaceport earth_woomera (lat -30.955, azimuth corridor -15..185 deg).
Goal: grow net economic value (NEV) by putting revenue-earning assets in orbit, operated by a swarm of agents.
Review welcome: open a PR or push a branch.

## 1. Shape

```
match server ──WS /ws/company/stream──▶ stream.py ──▶ ingest.apply_packets ──▶ SQLite (./data/spacerace.sqlite)
     ▲                                                                              │
     │ POST /v1/company/actions (idempotent)                                        ▼
control.dispatch ◀── daemon.py (1 s loop) ◀── directives (approved) ◀── strategist.propose (Claude Fable 5.2)
                                                   ▲                         missions.advance (state machine)
                                         economy.py calculators         twin.py / vm_lint.py (GNC, $0)
```

- **One writer.** Only `control.dispatch` posts actions, with a deterministic idempotency key per
  (ref_id, step, target_tick), so a retry never double-buys or double-launches.
- **Stream, not polling.** All state comes from the company stream (`telemetry_pulse`, `action_receipt`, `event`).
  `GET /v1/company/state` is a metered cold-recovery resync (1 free per 32 ticks, DSN fee after). Polling it cost us ~$118k.
- **Agents propose, the daemon executes.** The strategist only writes `directives` rows (status `proposed`); nothing
  LLM-generated reaches the match server without passing through a directive and `control.dispatch`.
- **Contracts and oracle.** `CONTRACTS.md` fixes each track's interface; `check.py --track <t>` gates every merge;
  GitHub Actions runs every oracle on macos-latest (Python 3.11 and 3.13) after each push.

## 2. Tracks (all merged on main)

| Track | Modules | What it does |
|---|---|---|
| infra | `ingest`, `control`, `status`, `client`, `stream`, `daemon` | WS ingest with epoch/gap backfill, idempotent dispatch, REST client (429 Retry-After), 1 s daemon |
| gnc | `vm_lint`, `twin`, `astro`, `programs/ascent_v1.py` | VM grammar linter, 0.5 s polar RK4 twin of /docs/physics, launch azimuth, ascent program |
| agents | `missions`, `strategist` | mission state machine verified by stream packets; Claude strategist writing directives |
| economy | `economy` | fuel order and cost, RFP bid band, consortium shares, tariff/listing/consortium directive builders |

## 3. Flight and orbit software

- `programs/ascent_v1.py`: S1 gravity turn with Q governor; S2 minimum-effort radial guidance to ~200 km; SECO from vis-viva.
  Paid stand run: orbit 179.0 x 212.5 km, Max-Q 29.6 kPa; twin predicted 179.8 x 201.2 km. Holds with 13.5 t payload in the twin.
- `programs/compute_site_v1.py`: `step_site` for every off-Earth assembly: duty cycle by battery and bus temperature,
  dual coolant loop, heater when cold, EDAC scrub, SEL power cycle, conjunction evasion. Autonomy stand (high_heat): survived, health 1.0.
- **Rule:** bind a site program to every assembly before it leaves the pad. The first lifter had none and cooked in orbit.

## 4. Revenue engine: orbital compute

Blueprint `ancientscience-compute-1` (bp-37404): frame_orbital + compute_cluster (180 kWe, 4.5 PFLOPs) + 3 solar arrays
(360 kW peak, ~238 kW LEO average) + battery (850 kWh) + 2 radiators (360 kW). 11.9 t packed, fits the Starter Lifter (13.5 t cargo).

Pipeline per satellite (~$455k, ~6 minutes wall clock): build lifter ($181k) + fuel ($103k) + packed kit ($168k)
→ bind ascent_v1 + compute_site_v1 → launch_transit to leo_return (az 46.36) with the kit → deploy_kit + bind_site_autonomy.
compute-sat-1 earns ~$1.8k/tick (~8 s/tick) at the 2026-12-12 clearing price ($442/PFLOP-tick, saturation 0.62).

## 5. Secrets and portability

Space Race token from `SPACERACE_API_TOKEN` or `~/.spacerace_team_token`; Claude key from `ANTHROPIC_API_KEY`
(Console org Ancient Science, model claude-fable-5-2). Nothing secret in git. Standard library except `requests`/`websockets`;
runs on macOS (see README).
