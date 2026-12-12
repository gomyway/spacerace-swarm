# Autopilot: unattended operation, with a staged live test on sky (proposal)

Status: code and tests ready (`tests/test_autopilot.py` 19/19, `tests/test_resources_e2e.py` 10,000 cases). **Not run
live anywhere yet.** It is meant to run on sky, Leo's always-on host, not on a laptop. Every stage below needs Leo's
OK on issue #5. Stages 0-2 cost $0.

## What it does each poll (10 s, free reads only)
1. **Sense.** Free GETs only (`profit_watch.FREE`): catalog (node risk, debris, impacts), macro, leaderboard, RFPs,
   P2P, orderbook, and our own assets from the free company stream. It never calls `/telemetry`, `/state` or stands.
2. **Appraise** every launch option in NEV (PR #18 model). Honest costs:
   - a lifter-paid row gives up the lifter's book value (est. $217k, Q1);
   - a `+tender` row also pays the tender launch ($291k).
3. **Decide** the stance for each node.
   - `may_deploy` only when all of these hold:
     - the preflight window holds on history: median of 10 reads ≤ the break-even risk cap (≤ 45%), debris ≤ 4 t, no 3 t jump in 20 ticks;
     - mode is `normal`.
   - Modes: `defend` (NEV 10% below its peak), `endgame` (≤ 500 ticks before the score tick, default 10080 per
     `/v1/event`), `stopped` (`data/STOP` exists).
4. **Act ($0) through guard_v2 (`--guard`).**
   - The autopilot starts `scripts/guard_v2.py` as its child. That guard is the only sender of stow, repack, repair and deploy.
   - It is fed the live **beam break-even floor** at the beam's node: `book × (wear × 0.1 + kill rate) / units`, with a
     tender. That is about $185 at 25% risk and $200 at 40%.
   - A floor move of more than $10 restarts the guard with the new floor.
   - `--allow-deploy` is passed only while all of these hold: HOLD is off, mode is normal, there is no STOP, and
     `approvals.json` has `"deploy": true`.
   - A dead guard is restarted. A guard that dies at once, because another guard holds the lock, is retried after 60 s.
5. **Act (paid) only under a standing approval.** The best option that passes every gate runs only if all of these hold:
   - HOLD is off and `--auto-paid` is given;
   - `data/autopilot/approvals.json` (written by a human) grants that step, with `max_usd` and `until_tick`.

   Gates:
   - edge > $25k after the costs above;
   - per-tick deploy rule > 0 (price above break-even);
   - cash after ≥ $1.5M; spend ≤ 30% of cash; 10% drawdown → no new spend;
   - window open; ≥ 2,500 ticks before the score;
   - destination in `FLIGHT_NODES` (`leo_return`), or in the approval's `"flight_nodes"` once the ascent twin passes for it;
   - 120-tick cooldown; the tender goes first if one is needed.

   The mission runs the existing preflighted scripts. They refuse again under HOLD, and beam binds `--site-id` from the approval.
6. **Persist and alert.**
   - `data/autopilot/{state.json, policy.json, decisions.jsonl, heartbeat}`.
   - NEV peak and last-paid tick survive restarts, so a mission never re-fires.
   - Alerts on any change of mode, action, choice, open windows, or zero-g inputs coming up for sale.

## Live test on sky, in stages (each stage: run, check, post the result on issue #5)
| Stage | Command (on sky, repo at this PR) | Cost | Pass when |
|---|---|---|---|
| 0. Shadow | `SPACERACE_API_TOKEN=… scripts/autopilot.sh` | $0 | 30+ polls; `decisions.jsonl` has `action: hold` with the reasons; `policy.json` matches the status page's node risk; `heartbeat` advances; cash unchanged |
| 1. Shadow + guard dry | `scripts/autopilot.sh --guard --guard-arg=--dry --guard-arg=--kit=compute:leo_return:<edge-id>:0.65:<label>` | $0 | the guard log shows the decisions it *would* send; the floor in its args follows `policy.json`; killing the guard pid gets it restarted |
| 2. Guard live, no deploy | stop sky's existing guard service (one guard holds the lock), then `scripts/autopilot.sh --guard --guard-arg=--kit=…` | $0 actions only | a stow or repack receipt when the window closes (if an asset is ever active). `touch data/STOP` leaves the guard stowing and blocks everything else |
| 3. Paid, under approval | Leo writes `approvals.json` (below), commits `HOLD = False`, runs `scripts/autopilot.sh --guard --auto-paid --guard-arg=…` | ≤ `max_usd` per step | the mission runs only when every gate is green. One launch, then cooldown. Leo can stop it at any time with STOP or HOLD |

Example `data/autopilot/approvals.json` (Leo writes it; nothing else does):
```json
{"beamed_energy": {"max_usd": 200000, "by": "Leo", "until_tick": 7400, "site_id": "edge-42686"},
 "tender": {"max_usd": 300000, "by": "Leo", "until_tick": 7400},
 "deploy": true,
 "flight_nodes": []}
```
- Add `"leo_freeflyer"` to `flight_nodes` only after hack2's ascent twin for it passes.
- `until_tick` makes every grant expire on its own.

## Stopping it
- `touch data/STOP`: every node `stow`, nothing paid. The guard keeps stowing.
- `spacerace.HOLD = True`: every paid script refuses.
- Ctrl-C ends `autopilot.sh`, which also stops the child guard.

## Known limits
- Estimates are marked est. in `scripts/profit_watch.py`: lifter book $217k (Q1), kill rate 0.2%/tick prior, repair at 10% of the value it restores.
- Only one guard may run. Stage 2 replaces sky's guard service; it does not run alongside it.
- `fly.py` flies only to `leo_return` until `--dest` lands with hack2's ascent twin.
- Today (tick ~4600) every LEO node is at 100% risk (`leo_freeflyer` 249 t), and beam is at $165, under its floor.
  The expected stage-0 result is "hold".
