# Autopilot: the operating plan for the Durable Intelligence live run (proposal)

Score = NEV at tick 10080 (`/v1/event`), 2.5 s/tick. Team ancientscience (co-36906), home `earth_woomera`.
Status (updated after Pramod's review and Leo's tiebreak, `3696aef`; the launch gate is the window alone): `tests/test_autopilot.py` 24/24. Only `--once` has run, locally at tick 4684 (shadow, no guard); it has not
run on sky. Every stage below needs Leo's OK on issue #5. Stages 0-2 cost $0. HOLD is on (`spacerace/__init__.py:5`).
In this file, **[exists]** means checked against the code at this commit. **[missing]** means proposed and not built.
Section 9 lists every missing piece. Numbers marked est. are estimates.

## 0. Where we stand (free catalog, tick 4847)
| Fact | Value | Consequence |
|---|---|---|
| LEO risk | leo_return, leo_freeflyer, leo_equatorial and sso_polar all at 100%. Debris 39 / 86 / 68 / 193 t | No window anywhere we can fly |
| geo_ring | 10% risk, 0.8 t debris | The starter lifter cannot reach it |
| Beam price | 480 / (1 + 0.65 × 575 / 137) ≈ **$129/MWh**. Supply stepped from ~400 to ~575 | Break-even with a tender is about $185 (est.); dead |
| Compute | about $82, 10x saturated | Dead |
| Zero-g inputs | `refined_rare` and `water_ice` not sold anywhere | No zero-g mission is possible |
| Cash / NEV / rank | about $1.997M / $2.50M / 69-70. Rank 69 is at about $2.66M | Losing about $1M of NEV would cost about 10 ranks |
| Ready on Earth | zerog-lifter-1 built and fuelled on the pad. Tender kit-38659 and its cargo bought. beam_site_v1b passed 4/4 stands (`edge-42686`) | Gives the beam pair a short path |
| In orbit | kit-38028 (compute) stowed at leo_return, about $121k of book | Keep it stowed and never deploy it (compute is dead) |

**Verdict: HOLD.** Every paid step fails the gates below. The expected result of stages 0-3 today is `action: hold`.

## 1. The poll loop (every 10 s, free reads only)
| Phase | Exists | Missing |
|---|---|---|
| **Sense** | `pw.snapshot` (profit_watch.py:330) reads the catalog (risk, debris, `recent_impacts`, macro), RFPs, P2P contracts, whoami and the leaderboard. `assets_from_stream` reads the newest `telemetry_pulse` on the free stream. The orderbook is read for zero-g inputs. `pw.get` refuses any path not in `FREE` | RFPs are fetched but never alerted on. There are no shipyard or tariff watches |
| **Appraise** | `pw.appraisals` gives an NEV delta to tick 10080 per resource × node × (lifter paid) × (+tender). `decide` subtracts `LIFTER_BOOK` $217k (est.) and `TENDER_LAUNCH` $291k (autopilot.py:140) | There is no stressed case (§5). Supply growth is measured first-to-last over up to 400 rows (profit_watch.py:187), which dilutes a step change |
| **Decide** | Mode, per-node stance and the window (median of 10 reads ≤ allowed, debris ≤ 4 t, no ≥ 3 t debris jump in 20 ticks; autopilot.py:84-97). Gates at autopilot.py:143-163 | Caution mode, the W/Kelly cap, the exposure cap and the impact-based quiet check (§4) |
| **Act $0** | `GuardSupervisor` runs `guard_v2.py` as its child with `--price-floor beam=<break-even>`. It restarts on a floor move > $10 or a deploy flip. `--allow-deploy` only when the approval has `deploy: true`, HOLD is off, there is no STOP and mode is normal | Guard args are fixed at startup, so new kits never reach the guard (gap G7) |
| **Act paid** | `act()` runs `MISSIONS[step]` through `subprocess.run(timeout=900)` only when there is no STOP, mode is normal, HOLD is off, `--auto-paid` is given and the approval covers the spend before `until_tick` | Steps are not recorded as done (G2). A mission blocks the poll loop for up to 900 s, so the guard is not re-stepped in that time (the child keeps running) |
| **Persist / alert** | `state.json` (peak, last_paid), `policy.json`, `decisions.jsonl` and `heartbeat`. An alert fires on a change of mode, action, choice, open windows or zero-g inputs (osascript or stderr) | The peak is not adjusted for spend (G1, which breaks every mission) |

## 2. Asset state machines
| Asset | Transition | Script (exists) | Cost | Trigger / guard |
|---|---|---|---|---|
| zerog-lifter-1 (on pad) | → beam kit built | `fly.py build --kit beam --lifter zerog-lifter-1 --tag ap1` | ~$190k | `beamed_energy` approval; preflight PASS **before** the build (today it runs after: G1b) |
| | → in transit | `fly.py launch … --site beam_site_v1b --site-id edge-42686`, which runs preflight (fly.py:171), fuelbind, then launch with up to 8 weather scrubs | ~$0 | Window open (§1). Fuelbind receipts are not checked (G5) |
| Spent lifter at the node | → stowed kit, else scrapped | `tender_mission` `stow` step only. `fly.py` has `scrap` but **no stow and no arrival wait** (G6) | $0 | Arrival seen in the pulse. guard_v2 never touches a healthy lifter |
| Tender kit-38659 (pad) | → flown on lifter-2 | `tender_mission.py --execute --ok --build-lifter` (fixed keys, resume file `data/tender_mission.json`) | ~$291k | `tender` approval, **after** the beam (Leo's order, preflight.py:37). The autopilot command lacks `--build-lifter` (G3) |
| Stowed kit in orbit | → active | guard_v2 `deploy_kit`, then bind + repair by asm-* id, D1-D6 (D2: debris ≤ 2 t, median ≤ 40%) | $0 | `--allow-deploy` and the kit listed in `--kit KIT:NODE:EDGE:HEALTH:LABEL`. Beam: tender at the node and price above the floor. **kit-38028 never** (the tender_mission handoff line at :173 lists it; drop it) |
| Active satellite | → stowed | guard_v2 R1-R10, same tick, one batch | $0 | Any trigger; STOP; endgame |
| | → repaired | guard_v2 R6 with a tender | parts | health < 0.90 |
| | → scrapped | guard_v2 W1 | $0 | health ≤ 0.05 on two reads |
| Tender | out only while it repairs (E4), then repacked | guard_v2 `--tender-parts-t 1.6` | parts | An asset at its node is below 0.90 |
| Zero-g / capsule | none | No flight script; `MISSIONS['zero_g_manufacturing'] = None` | n/a | Proposal only, until the inputs are on the orderbook |

## 3. Materials, task priority and mission sequencing
| Item | Rule |
|---|---|
| lox / lch4 / lh2 | Buy only inside an approved mission's build batch (tender `--build-lifter`; fly.py `build` without `--lifter`). Never stockpile (14% spot spread). zerog-lifter-1 is already fuelled. `fly.py launch` refuels it again from stock (fly.py:175) and tops off 2 t of each on an `insufficient` receipt (fly.py:192-194) |
| structural_parts | 1.6 t + 0.6 t avionics ride with the tender (tender_mission.py:43). Buy more only after the tender is up and parts are under 0.5 t |
| Feedstock / zero-g | Never, until the inputs show on the free orderbook (alert exists) |
| Selling | Nothing. Stowed kits keep their book in NEV. No round trips |

Priority each poll (first that applies wins):
1. **Protect.** STOP, HOLD, the guard's stows and scraps.
2. **Recover.** Resume a half-done mission from its state file (tender only; fly.py has none, G2). Stow the spent lifter.
3. **Earn.** Deploy the beam only with a tender at the node and price above floor × 1.0 (× 1.1 in caution).
4. **Expand.** Paid steps under approval and the §4-§5 gates. Order: beam (zerog-lifter-1), then tender (lifter-2), then the guard deploys.
5. **Endgame.** No paid step with fewer than 2,500 ticks left (after tick 7580). From tick 9580, stow everything.

Rocket control: ascent_v1 `gnc-37243`; site programs `beam_site_v1b` (`edge-42686`) and `compute_site_v2`
(`edge-41631`, on the tender's lifter). reentry_v1 is never flown. Confirmation comes only from `action_receipt` packets
and arrival in the pulse, never from `/telemetry` or `/state`. `fly.py` makes a new uuid key on every call
(fly.py:101), so a rerun can buy twice. Run each fly.py phase once and never retry it blindly.

**Cash for the beam pair:** $1.997M − $190k − $291k = **$1.516M**, which is $16k above the floor. One fuel top-off
(2 t × 3 fuels) or the preflight's double count (`check_cash` subtracts `COST_USD` again after the build has already
spent it; preflight.py:131) can trip the floor. Leo approves the pair as one budget, or accepts that the tender may refuse.

## 4. Ruin rules (no uncomebackable drawdown)
**Definition.** A loss L is uncomebackable when L > R_pess(t), the profit we can still earn under stressed inputs in the
ticks that are left. Today R_pess ≈ $0 (est.): beam at $200 and 50% active time earns only about $100k in 5,000 ticks.
So almost any realised loss is permanent. Losing the only lifter, or cash below one full mission (about $480k, est.),
sets R to 0 for good.

| Limit | Value | Status |
|---|---|---|
| Worst-case loss per step, W = spend − 0.05 × new book | ≤ min(10% NEV ≈ $250k, √(0.5 · edge_pess · NEV)) (half-Kelly) | [missing] (G3e). Today only `MAX_SPEND_FRAC` 0.30 of cash exists (≈ $600k) |
| Book at risk (active off-Earth + in flight) | ≤ 20% NEV ≈ $500k | [missing] (G4e) |
| Cash floor | $1.5M | [exists] autopilot.py:147, preflight.py:24 |
| Ticks left for a paid step | ≥ 2,500 | [exists] autopilot.py:153 |
| Cooldown | 120 ticks between paid steps | [exists] autopilot.py:160 |

**Conflict, flagged.** The beam pair has W ≈ $680k (est.: tender $291k + lifter book $217k + beam kit + stands). It fails
the W cap even at a good price. The mission plan (§3) and the ruin rule disagree. **The ruin rule wins.** The pair
runs only if Leo writes an explicit `"max_w_usd"` override into approvals.json ([missing]: nothing reads such a key yet).

| Mode | Trigger | Forbids | Status |
|---|---|---|---|
| stopped | `data/STOP` exists | every paid step; all nodes stow (the guard keeps stowing) | [exists] |
| defend | drawdown from peak ≥ 10% | all spend; stance stow; guard deploy off | [exists]. [missing]: an NEV < $2.25M trigger |
| caution | drawdown 5-10% | new paid launches; deploy only at price ≥ floor × 1.1 | [missing] (G5e) |
| endgame | ≤ 500 ticks left | everything except stow | [exists]. The 2,500-tick paid cut-off is a separate gate |

**Bug G1 (blocks every mission).** `decide()` sets `peak = max(peak, nev)` (autopilot.py:111). An approved paid step
lowers NEV right away: cash goes out, and a kit on the pad is not off-Earth equipment. The pair is about $480k (19%).
So the autopilot's own mission trips `defend` (10%). Defend turns guard deploy off and stows the stance, so the mission
can never pay back. **Fixed:** `act()` lowers the peak by the approved spend before running the mission.

## 5. Robust profit gate
A paid step passes only if **all** of these hold:

| Gate | Exists |
|---|---|
| edge_mean > $25k after lifter book and tender launch | **advisory** since `3696aef` (Leo's tiebreak): logged and alerted, not a gate |
| per-tick deploy rule > 0 (price above break-even) | **advisory** since `3696aef`; the guard still deploys only above its floor unless approvals.json sets `beam_floor` |
| **edge_pess > 0** under stress (below) | **missing** (G2e) |
| W ≤ W_max; exposure after the step ≤ 20% NEV | **missing** (G3e, G4e) |
| **launch window (Leo's rule):** 10-read median ≤ 50 %, debris ≤ 4 t, 20 quiet ticks; destination in `FLIGHT_NODES` (`leo_return`) or the approval's `flight_nodes` | yes (`LAUNCH_WINDOW_RISK`, `3696aef`) |
| no lifter or kit from a human-fired mission on the pad (no `ap1` tag) | yes (`pad_foreign`, `3696aef`) |
| last mission not `mission_unknown` (timeout or failure is never retried) | yes (`3696aef`) |
| cash floor; spend ≤ 30% of cash; mode normal; ≥ 2,500 ticks left; cooldown | yes |

Stressed inputs (proposed, est.):
- kill rate λ × 2;
- supply growth = 2 × max(long-run slope, last-20-read slope), plus one more supply step (+37%);
- active fraction × 0.7;
- full lifter book and full tender launch;
- launch success 0.95;
- zero-g priced at the macro base of $175k, not the $241.8k biopharma spot (profit_watch.py:140).

| Resource | Break-even with tender (est.) | Without | Now |
|---|---|---|---|
| Beam | ~$185/MWh at 25% risk, ~$200 at 40% | ~$560 | $129: dead |
| Compute | ~$161/PFLOP | ~$490 | ~$82: dead |
| Zero-g (one lump) | ≥ ~$205k/t | — | +$128k at $241.8k, −$56k at $175k (est.). No inputs for sale |

## 6. Environment handling
| Event | Response | Status |
|---|---|---|
| Debris jump / new impact at the node | Guard stows the same tick (R1 ≥ 0.5 t, R2 any impact) | [exists] guard_v2 |
| Any impact at the node < 20 ticks old | No launch | [exists] in preflight (preflight.py:68). [missing] in `window()`, which only sees ≥ 3 t jumps. The 1.8 t strike at tick 4766 passed it (G6e) |
| Kessler collision anywhere in LEO | Close all LEO nodes for 20 ticks | [missing] |
| Supply +10% within 20 reads | Treat as a regime change: block paid steps for 100 ticks | [missing] (G7e, slope) |
| RFP with `bid_deadline_tick` > now | Alert; proposal only | [missing] in autopilot. `pw.evaluate` lists it, but the autopilot never calls it |
| Rival public shipyard (Bluehats `leo_shipyard_1`, leo_return) | Alert only. `commission_shipyard_build` (actions.md:153) *fabricates* with our own co-located parts for a $/t fee; that it can replace the tender's repair role is **unverified** | [missing] |
| Hull insurance (`insured?` on `build_assembly`, +8%, 45% RUD payout) | **Not a ruin hedge for orbital kills.** It pays only on a flight RUD; our two orbital losses left `rud_count` at 0 (BEAM.md:17, JUDGES.md:80). The economics planner's "+EV for every LEO beam" is rejected. It is a flight-failure hedge at most, and needs Leo's OK | n/a |
| Zero-g inputs for sale | Alert | [exists] |
| Server rollback / lost packets | Guard re-sends stows (R10) | [exists] |

## 7. Live test on sky, in stages (each stage: run, check, post the result on issue #5)
| Stage | Command (on sky, repo at this PR) | Cost | Pass when |
|---|---|---|---|
| 0. Shadow | `SPACERACE_API_TOKEN=… scripts/autopilot.sh` | $0 | 30+ polls; `decisions.jsonl` has `action: hold` with the reasons; `policy.json` matches the status page's node risk; `heartbeat` advances; cash unchanged |
| 1. Shadow + guard dry | `scripts/autopilot.sh --guard --guard-arg=--dry --guard-arg=--kit=compute:leo_return:<edge-id>:0.65:<label>` | $0 | The guard log shows the decisions it *would* send; the floor in its args follows `policy.json`; killing the guard pid gets it restarted |
| 2. Guard live, no deploy | Stop sky's existing guard service (one guard holds the lock), then `scripts/autopilot.sh --guard --guard-arg=--kit=…` | $0 actions only | A stow or repack receipt when the window closes (if an asset is ever active). `touch data/STOP` leaves the guard stowing and blocks everything else |
| 3. Paid, under approval | **Only after G1, G1b, G2, G3 and G5 land.** Leo writes `approvals.json`, commits `HOLD = False`, runs `scripts/autopilot.sh --guard --auto-paid --guard-arg=…` | ≤ `max_usd` per step | The mission runs only when every gate is green. One launch, then cooldown. Leo can stop it at any time with STOP or HOLD |

Example `data/autopilot/approvals.json` (Leo writes it; nothing else does):
```json
{"beamed_energy": {"max_usd": 200000, "by": "Leo", "until_tick": 7400, "site_id": "edge-42686"},
 "tender": {"max_usd": 300000, "by": "Leo", "until_tick": 7400},
 "deploy": true,
 "flight_nodes": []}
```
- `approved()` (autopilot.py:255) checks `max_usd` ≥ the step's spend and `tick ≤ until_tick`. `until_tick` makes every grant expire on its own.
- The beam step refuses without an `edge-*` `site_id` (autopilot.py:274).
- Add `"leo_freeflyer"` to `flight_nodes` only after hack2's ascent twin for it passes.
- `fly.py --dest leo_freeflyer` exists (az 90°, twin 20/20) but has **never been flown**.

## 8. Stopping it
- `touch data/STOP`: every node `stow`, nothing paid. The guard keeps stowing.
- `spacerace.HOLD = True`: every paid script refuses (fly.py:249, tender_mission.py:211), and guard deploys stop.
- Ctrl-C ends `autopilot.sh`, which also stops the child guard.
- A mission that has already started runs to the end of its current subprocess (up to 900 s). STOP is checked only between polls.

## 9. What exists vs what is missing
G = mission and operations planner; Ge = economics planner. All line numbers were checked at this commit.

| # | Where | Problem (verified) | Smallest fix | Owner (suggested) |
|---|---|---|---|---|
| **G1** | autopilot.py:111, :277 | The peak is not adjusted for spend, so an approved mission trips `defend` against itself (§4) | In `act()`: `state['peak'] -= max(0, spend - pw.RESOURCES.get(step,{}).get('kit',0)*pw.APPRAISE)` (also for the tender) | Alan |
| **G1b** | autopilot.py:76-77, fly.py:171 | The beam `build` (paid, ~$190k) runs before preflight, which runs inside `launch`. A FAIL leaves a kit built on the pad with no launch | Make the first beam step `python3 scripts/preflight.py --kit beam --dest leo_return --site beam_site_v1b` (it exits 1 on FAIL, so `act()` stops) | Alan |
| **G2** | autopilot.py:160/277, fly.py:101 | Only a 120-tick cooldown protects against a re-fire. fly.py keys are uuid, so a re-fire or rerun builds a second kit | Record `state['missions'][step]='done'` and skip done steps; or deterministic keys in fly.py (`spacerace.control.idempotency_key`, as tender_mission uses) | Alan |
| **G3** | autopilot.py:75 | The tender command lacks `--build-lifter`. lifter-2 does not exist, so fuelbind fails | Add `'--build-lifter'` | Alan |
| **G4** | autopilot.py:139-165 | A `+tender` option is blocked with "tender first" and the tender is chosen first. The beam alone fails its deploy rule (~$560 floor without a tender), so the autopilot can only ever pick tender-then-beam, the reverse of Leo's order | One `beam_pair` mission: preflight, beam build, launch, tender. Spend = both; one approval | Alan |
| **G5** | fly.py:175-178 | Fuelbind receipts are ignored, so it can launch with no site program bound (the craft cooks) or with no refuel | `if not all(x.get('ok') for x in r): sys.exit(...)` | Pramod |
| **G6** | fly.py:187 | No arrival wait and no stow of the spent zerog-lifter-1 (fly.py has only `scrap`). The guard never touches a healthy lifter | Reuse `tender_mission.wait_arrival` + a `repack_assembly` batch (scrap if refused) | Pramod |
| **G7** | autopilot.py:188, :320 | Guard `extra` args are fixed at startup. The new `beam-kit-ap1` kit and `--tender-parts-t` never reach the guard, so the beam is never deployed | After a mission: `sup.extra += ['--kit=beam-kit-ap1:leo_return:edge-42686:1.0:beam-ap1', '--tender-parts-t=1.6']`; `sup._stop()` so the next step restarts it | Alan |
| G8 | tender_mission.py:110 | Receipts are matched by position ("the next N"), so a guard stow sent in the same window is taken as a mission receipt | Match by action kind (guard_v2 `_fits` does this); the docstring already warns (:24-25) | hack2 |
| G9 | autopilot.py:237, profit_watch.py:288 | `tenders_at` needs "tender" in a pulse label off Earth. Whether a stowed `kit-38659` shows up that way is **unverified**. If it does not, the tender is invisible and gets proposed again | Also count `data/tender_mission.json` `done` ⊇ `stow` as a tender at `leo_return` | Alan |
| G10 | autopilot.py:280 | 900 s cannot cover preflight (~25 s) + 8 scrubs × (90 s receipt + 12 s) + a 600 s arrival wait | Raise it to 1800 s; the tender resume file covers the rest. fly.py has no resume (G2) | Alan |
| G2e | profit_watch.py:216, autopilot.py:143 | No stressed case; the gate checks the mean only | `appraise(..., stress=1.0)`: `lam*=stress; grow*=stress; a/=stress`. Zero-g price = `min(price, base)` when stress > 1. Gate on `edge_pess > 0` | Alan |
| G3e | autopilot.py:149 | No W / half-Kelly cap; `MAX_SPEND_FRAC` (≈ $600k) is looser than ruin allows | `W = spend - pw.WRECK*book; if W > min(0.10*nev, (0.5*max(edge_pess,0)*nev)**.5): why.append('W>Kelly')`, unless approvals has `max_w_usd` ≥ W | Alan |
| G4e | — | No exposure cap. `pw.valuation` (profit_watch.py:306) gives only total `equipment_usd`, not active vs stowed | Block if `whoami.physical_off_earth_assets_value` + new book > 0.2 × NEV (conservative: counts stowed kits too) | Alan |
| G5e | autopilot.py:114 | No caution mode and no absolute NEV floor | Add `nev < 2_250_000` to defend and a 5-10% `caution` (`act()` already refuses any mode except normal) | Alan |
| G6e | autopilot.py:94-97 | The quiet check sees only ≥ 3 t jumps (preflight sees any impact) | `and not any(nid == node and t is not None and now - t <= QUIET_TICKS for _, nid, t in hist.impacts)` | Alan |
| G7e | profit_watch.py:184-189 | `slope` runs first-to-last over ≤ 400 rows and dilutes supply steps | `slope(key, sector, n=None)` using `rows[-n]`. `grow = max(0, slope(), slope(n=20))` | Alan |
| G8e | autopilot.py:331-334 | RFPs, public shipyards and Kessler collisions in LEO are never alerted | An `rfps_open` alert next to `inputs_for_sale` from `snap['rfps']` (already fetched, $0) | Alan |
| G9e | autopilot.py:279 | A mission blocks the loop; no STOP check between mission commands | Check `os.path.exists(STOP)` before each `cmd` | Alan |

**Order of work:** G1, G1b, G3, G5 and G2 make a paid run safe. G4, G6, G7 and G10 make it complete. G2e-G7e make the gate robust.
Until G1, G1b, G2, G3 and G5 land, stage 3 stays closed even with approvals.json written.

## 10. Known limits
- Estimates (est.) live in `scripts/profit_watch.py`: lifter book $217k (Q1), kill rate 0.2%/tick prior, repair at 10% of
  the value it restores, kit-38028 health 0.65.
- Only one guard may run (`data/guard.lock`). Stage 2 replaces sky's guard service; it does not run alongside it.
- The free pulse does not show node inventory, so the tender's parts (`--tender-parts-t`) are the operator's word.
- `FLIGHT_NODES = {'leo_return'}`. The starter lifter does not reach geo_ring, the only clean node.
- Today every LEO node is at 100% risk and beam is at $129. The expected stage 0-3 result is "hold, every paid step blocked".
