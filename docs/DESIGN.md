# Design for today: ancientscience Space Race MVP (Sat 2026-12-12)

For team review. This is the design the build agents were given, written down where the whole team can
read it, plus the cost rules we agreed at the table around 11:20 PT. `CONTRACTS.md` stays the contract
the code is checked against; this file explains the plan around it. Comment on the pull request.

## 1. Where the instructions came from

There was no separate "beep" instruction. The original instruction to the build agents is:

- The study and design brief written before the event (Ref T9164 on our tracker): rules cheat sheet,
  strategy, architecture, flight software and the build plan. It lives in our private docs repo, so the
  parts the build uses are summarised here.
- `CONTRACTS.md` in this repo, seeded at 11:08 PT: the MVP goal, hard rules, DB tables and the exact
  interface each track must build.
- Four build agents, one per track, each started with one brief (T9281 infra, T9282 GNC, T9283 agents,
  T9284 economy): "build only against CONTRACTS.md, never edit it, done = `python3 check.py --track <t>`
  passes, never touch the network in tests, never POST /v1/company/actions while building, stop at 15:00".
- One steer, with the CI commit at 11:10 PT: the code must run on our MacBooks (macOS, Python 3.11+), CI runs every track
  oracle on `macos-latest` after each merge.

## 2. Goal and strategy

**MVP: first Earth orbit flown by our own daemon, then booster recovery.** After that, the brief ranks:

1. **A, LEO utility** (low risk): recovered boosters (-62% on the next Stage 1), a second pad, pad tariff
   and launch_rideshare listings. Opening rungs for us.
2. **B, compute and power first mover** (highest expected NEV): get to the orbital_compute / beamed
   energy curves before other teams push the price down. Active off-Earth assets appraise at 1.10x.
   Commit to B once A's first two rungs work.
3. **C, Moon and Lagrange**: only as a consortium leg with other teams.

Credit costs about 15% per sim year (simple interest per tick), so draw credit only for an asset that
earns, and repay early. Speed matters: teams that build infrastructure first lower their own costs and
take the first-mover price.

## 3. Architecture (what is in the repo)

```
match server --WS stream--> stream.py --> ingest.apply_packets --> SQLite (./data/spacerace.sqlite)
                                                                       |
            missions.advance (state machine, verified by stream packets)  |  strategist.propose (Claude)
            economy (fuel order, RFP bids, consortium shares)             |  -> directives (status 'proposed')
                                                                       v
                              a human or a rule approves a directive (status 'approved')
                                                                       v
          daemon.py, every 1 s --> control.dispatch (idempotency key, <= 64 actions) --> POST /v1/company/actions
```

| Track | Files | State at 11:31 PT |
|---|---|---|
| infra | ingest, control, status, client, stream, daemon | merged; live client, WS ingestor and 1 s daemon merged at 11:30 |
| gnc | vm_lint, twin (0.5 s RK4), astro, programs/ascent_v1.py | merged; ascent_v1 reached orbit on the paid stand |
| agents | missions, strategist | merged |
| economy | economy (fuel_order, fuel_cost, rfp_bid, consortium_shares) | merged |
| hand-written | scripts/first_launch.py | on main: buy fuel, load, upload + bind ascent_v1, launch to leo_return |

The only code that posts actions is `control.dispatch` (from the daemon) and `scripts/first_launch.py`,
whose idempotency keys are fixed so a re-run cannot double-buy or double-launch.

## 4. Plan for the rest of the day

| When (PT) | Step | Owner |
|---|---|---|
| now | Review this PR; agree the cost rules in section 5 | team |
| next | `first_launch.py prepare` then `launch`: first real orbit to leo_return | one person |
| then | Start the daemon (the one watcher) so the stream is persisted and directives execute | the watcher host |
| then | Booster recovery: booster_script for ascent_v1 (needs > 0.1 t S1 fuel at separation), twin first, then at most one paid stand run | GNC agent + one person |
| then | Second pad, pad tariff, rideshare listing (strategy A income) | economy |
| by 14:00 | Decide the strategy B shell from our corridor and start B | team |
| 15:00 | Judges: dashboard (`status.status`), daemon logs, flight code, the stand ledger | team |

## 5. Cost and run rules (enforced in the repo)

Agreed at the table: each paid flight stand run costs $2,000 of company cash (autonomy stand $750), our
agents had already run about a dozen, and the money should go to the business, not to repeated tests.

1. **Unit tests first.** No paid run unless `check.py` passes for every merged track and
   `python3 -m unittest discover -s tests` passes. Then the free local checks: flight VM lint, and for a
   Starter Lifter ascent the local twin must reach orbit (periapsis >= 145 km, ecc < 0.22, SECO,
   max Q <= 54 kPa). The twin is free; the stand is not.
2. **No duplicate test cases.** Every paid run is recorded in `docs/stand_runs.jsonl` with a hash of the
   exact request, script included. The same request is refused and its stored result is printed: trust
   the result we already paid for. A different seed or a changed script is a new request.
3. **Small cap, only after tests.** At most `DAILY_CAP = 3` charged stand runs per day, counted from the
   ledger (run #1 is already in it). Raising the cap is a commit someone reviews.
4. **One runner, one watcher.** Paid runs go through `scripts/stand.py` only, run by one person, and it
   holds a lock so two runs cannot overlap on a machine. Only one daemon (stream watcher) runs for the
   team, on one host; `python3 -m spacerace.daemon` takes `./data/daemon.lock` and a second copy exits.
   Agents never call /v1/company/test-stand directly.

Commit the ledger right after each run (`stand.py` prints the command) so the other laptop sees it.

```
python3 scripts/stand.py flight --body '{"blueprint_id":"bp_starter_lifter_mk1","phase":"ascent","launch_azimuth_deg":46.36,"dispersion_seed":7}' --script programs/ascent_v1.py --reason "why this run"          # dry run
... --pay   # pays, once
python3 scripts/stand.py ledger
```

## 6. Open for review

1. Is a cap of 3 charged stand runs per day right, or should it be per program version?
2. Which host is the one watcher (runs the daemon), and who is the one stand runner?
3. Strategy B shell: sso_polar or geo_ring from earth_woomera's corridor (-15 to 185 deg)?
4. Who approves directives during the match: a person, or a rule for low-risk kinds (refuel, repay)?
5. The dozen stand runs before the gate were not recorded; only run #1 is in the ledger. Anyone who has
   their results, add them so we do not pay for them again.
