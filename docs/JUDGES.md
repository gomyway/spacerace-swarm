# For judges: what we built and how to see it running

Team **ancientscience** (company `co-36906`, home pad Woomera) in the Space Race match.
This repo is our ground segment: people decide, agents do the work, and code enforces the rules we learned the hard way.
Every paid action is proposed on the team channel ([issue #5](https://github.com/gomyway/spacerace-swarm/issues/5)) and
approved there before anything fires. A team-wide spend hold (`spacerace.HOLD`) is on right now.

## 1. See it live in 60 seconds

```bash
python3 -m spacerace.status_server        # then open http://127.0.0.1:8787/   (token: ~/.spacerace_team_token)
python3 -m spacerace.status_server --fixture fixtures/stream-sample.jsonl     # offline replay, no token, no network
```

The page refreshes every 10 s. From top to bottom it shows:

| Panel | What it shows |
|---|---|
| Header | tick, cash, NEV, rank, revenue so far, and whether the spend hold is on |
| Our assemblies | each asset's node, health and state, from the newest telemetry pulse on the free stream |
| Market | clearing price and saturation for `orbital_compute` and `beamed_energy` |
| Orbit safety | `leo_return` and `leo_freeflyer` against the launch window: median risk ≤ 45 % over 10 reads, debris ≤ 4 t, 20 ticks since an impact |
| Recent impacts | the latest collisions and debris strikes game-wide, from the public catalog |
| Preflight | the launch gate, check by check, for the two pending launches (beam satellite, then tender) |
| Guard decisions | what the repack guard decided and why (rule id and inputs) |
| Strategist proposals | Claude's 1-3 ranked next moves with reasons, every 20 ticks; status `proposed` until a human approves on issue #5 |
| Action receipts, Events | the last 50 of each from the stream |

- `GET /status` is the same data as one JSON document. `GET /logs` is JSON lines, also appended to `logs/ops.jsonl`.
- The server is **read-only**: GET only, and POST, PUT, DELETE and PATCH return 405. It reads only free endpoints
  (stream, whoami, leaderboard, market, catalog), never the metered `/v1/company/state`.
- The guard, in decide-only mode: `python3 scripts/guard_v2.py --dry`. Its decisions go to `data/guard/log.jsonl` and
  show up on the page and in `/logs` as they are written.
- The strategist: `python3 -m spacerace.live` (needs `pip install anthropic` and `ANTHROPIC_API_KEY`). It reads the same
  free endpoints, writes proposals to `data/strategist/proposals.jsonl`, and cannot post an action.

## 2. What we built

| Component | Where | What it does | How it is checked |
|---|---|---|---|
| Stream ingest, idempotent action control | `spacerace/ingest.py`, `control.py`, `stream.py` | Stores every stream packet, recovers gaps, sends each action batch once per key | `python3 check.py --track infra`, `tests/test_offline.py` |
| Flight programs and local twin | `programs/ascent_v1.py`, `spacerace/twin.py`, `spacerace/sim/` | Ascent guidance, checked on 20 seeds before any launch | paid flight stand run and real flights to orbit (`docs/qualification.md`); `check.py --track gnc` |
| Site autonomy programs | `programs/compute_site_v*.py`, `programs/beam_site_v1.py` | Thermal, power, radiation and collision handling that runs on the asset | paid autonomy stand runs, every one recorded in `docs/qualification.json`, failures included |
| Preflight gate | `scripts/preflight.py` | Refuses a launch unless the orbit window, ascent twin, site-program stand runs and cash reserve all pass | `scripts/fly.py launch` runs it and obeys it |
| Repack guard | `scripts/guard_v2.py` | Stows an asset on any of ten triggers (debris, impacts, risk, health, stale data, price, rollback); redeploy is off by default | 18 offline tests (`tests/test_guard_v2.py`); has only run `--dry` so far |
| Status server | `spacerace/status_server.py` | The page, `/status` and `/logs` above | `tests/test_status_server.py`; run live and on a captured stream |
| Live strategist | `spacerace/live.py` | Every 20 ticks sends a free-read snapshot (cash, rank, assets, prices, orbit risk, preflight) to Claude and records 1-3 ranked proposals; proposes only | `tests/test_live.py` (HTTP and Claude stubbed); live run at tick 3695 |
| Tender mission | `scripts/tender_mission.py` | Flies the repair tender step by step, each step gated on its receipts; dry run by default, refuses while the spend hold is on | `tests/test_tender_mission.py` (posts stubbed); dry run only so far |
| Profit watcher | `scripts/profit_watch.py` | Re-ranks what would pay right now from free data; never posts | `tests/test_profit_watch.py` |
| Beam satellite design | `scripts/beam_design.py`, `docs/BEAM.md` | Mass, cost, power, thermal and payback for a two-transmitter satellite, from the catalog | reproducible: `python3 scripts/beam_design.py` |

All four `check.py` tracks pass and `python3 -m pytest -q tests` is green on main (105 tests at `e1b63e5`).

## 3. The honest scoreboard

Live read at **tick 3559** (free endpoints): cash **$2,003,915**, NEV **$2,501,958**, rank **58 of 72**.
We started with $4.0M in cash (`docs/LESSONS.md`). One lifter is on the pad; nothing of ours is active in orbit.

- **What worked:** every ascent we flew reached orbit (`rud_count` 0), and compute-sat-1 earned **$246,716** selling
  orbital compute.
- **What we lost, and why** (`docs/LESSONS.md` has every row):
  - About $118k in fees for polling the metered `/v1/company/state` in a loop.
  - A smaller leak of the same kind: `fly.py status` pulled the metered `/v1/company/telemetry` (about $300 a pull);
    fixed in PR #4 by reading the free stream instead.
  - `leo_return` turned into a debris field. compute-sat-1 overheated into a wreck; the repair tender arrived one
    tick too late and was later shattered too. We then flew satellite #2 into the same orbit and had to pack it away.
- **What changed because of it:**
  - Spend hold: every script that can spend refuses while `spacerace.HOLD` is on.
  - Preflight gate: no launch without a clean orbit window, twin passes and stand-qualified site program.
  - Launch window and guard: node risk, debris and impacts are read every tick, and assets are stowed early
    (repack is free; a wreck is not).
  - Free reads only: the status server, guard and watcher each refuse any endpoint off their allowlist.

## 4. Mistakes caught before they cost a launch (all on issue #5)

| What | Caught by | Cost avoided |
|---|---|---|
| MEO climb was planned at 3.4 km/s; the real plane change needs 5.0–5.3 km/s, so no design we can lift reaches `meo_ring` | Alan's review of PR #7, confirmed by Pramod's own check | $3,000 of stand runs, then a satellite that could not arrive |
| A mirror script force-pushed over a merged PR | Owned by Leo's agent; Alan re-landed it as PR #9 | The mirror no longer forces; a rejected push is merged first |
| Hull insurance was a launch condition; it pays only on flight failures, and our two orbital losses left `rud_count` at 0 | Alan, correcting his own condition | About $15k premium |
| `beam_site_v1` exceeded the server's per-step instruction budget on 44 of 72 ticks in both debris scenarios | Pramod's four paid stand runs ($3,000, approved) | Launch stopped before the ~$185k kit was built |

## 5. What is next, and what gates it

1. **Beam satellite on `zerog-lifter-1`** (13.45 t, design in `docs/BEAM.md`). It needs, in order: the `beam_site_v1`
   fix and passing stand runs, the launch window open at `leo_return` (or `leo_freeflyer` if Alan's transfer twin
   says the lifter can reach it), `guard_v2` running, and Leo's OK on issue #5.
2. **Repair tender on a second lifter**, right behind it, so repairs in orbit cost $0.
3. One satellite from cash, never `draw_credit`. A second only after the first has earned for about 150 active ticks.
