# Strategy: what pays now, and when to be in orbit (2026-12-12, tick ~2750)

> **Later decisions on issue #5 (2026-12-12 21:08-21:13Z) supersede parts of this page.** The two-transmitter beam
> satellite is now a go on `zerog-lifter-1` (section 1 scores it no-go; that row read one lit tick of `solar_flux`,
> see `scripts/profit_watch.py`). The stow and deploy thresholds in section 3 are replaced by the stricter ones in
> `scripts/guard_v2.py` (stow: debris > 4 t, median risk > 45 %, health < 0.80 / 0.75 with a tender; deploy: debris
> <= 2 t, median risk <= 40 %, 30 quiet ticks). The launch window is debris <= 4 t, median risk <= 45 % over 10 reads
> and 20 ticks with no new impacts.

Merged from two reviews run today, using free data only:
- an 11-lens profit discovery, with each lens checked by an adversarial reviewer (22 agents);
- a 6-lens review of the adaptive deploy/stow/switch policy.

`scripts/profit_watch.py` keeps the numbers in sections 1–2 current. It writes `data/profit/latest.json` and `log.jsonl` every 30 s from free endpoints, and it never posts. "est." marks an estimate; everything else was measured or is documented.

> **Section 6 (tick ~3460) re-scores every launch in NEV terms, with synergies, from live free data.** Its headline:
> a launch only pays when a repair tender shares its orbit; the best is a beam satellite on the paid lifter plus a tender.

## 0. Bottom line

1. **Nothing in orbit is profitable right now, at any cost.**
   - Compute has fallen to about **$250–280/PFLOP-tick**: world supply is 1.85× demand, up from 0.6×.
   - A satellite earns only while a dish pass is up (about 66% of ticks), so it makes **about $750–1,100 per tick**.
   - Without a repair tender, wear packs it away within tens of ticks at today's risk.
   - Every launch the watcher scores is negative. The best is −$39k: a two-transmitter beam satellite to `leo_freeflyer` on the sunk lifter.
2. **The default is to hold.** Keep everything stowed and run only the $0 items in section 2. Most teams in the 40s are doing the same, and NEV stays at about $2.5M.
3. **The plan only pays with repair in orbit and a cleaner `leo_return`.** That is Leo's tender-first sequence (issue #5), run under the corrected thresholds in section 3. Even then it is marginal at today's compute price, about +$30k–120k EV (est.).

## 1. Opportunity table (adversarially reviewed)

| Opportunity | Cost | Reviewed EV | P(loss) | Verdict |
|---|---|---|---|---|
| Keep kit-38028 stowed at `leo_return` | $0 | protects $121k NEV | 0.05 | **go** |
| Keep software and blueprint listings and `sales.py` auto-accept; fix its price table (lst-37690's real program id) | $0 | ~$1k | 0.02 | **go** (Leo OK: it posts accepts) |
| Add a bundle listing, ascent + booster landing + reentry, at ~$15k (undercuts the $35k pair) | $0 | ~$0.5–3k | 0.02–0.10 | go with changes |
| Keep the Woomera pad and dish tariff live; don't undercut | $0 | ~$0.5k | 0 | **go** |
| Watch for the next RFP wave, zero-g and rare-metal supply (a wave lasts ~150 ticks) | $0 | option value ~$2k | 0.03 | **go** (in `profit_watch.py`) |
| Spike-triggered repack, a guard upgrade (section 3) | $0 | avoids ~$10k–60k loss | 0.10 | **required** before any deploy |
| Sell kit-38028 over P2P for ≥ $150k, escrow first, `transfer_cargo` after payment | $0 | ~$1k (a buyer is unlikely) | 0.05 | optional, Leo OK |
| Redeploy kit-38028 *with* the tender up | $0 + tender launch | +$30k–120k (est.) | 0.40–0.45 | go only under section 3 |
| Redeploy kit-38028 *without* a tender | $0 | about −$3k to −$10k | 0.4–0.5 | **no-go** |
| LEO beam satellite (two transmitters) | $176k–460k | −$40k to −$250k | 0.7–0.8 | **no-go** |
| GEO beam satellite with an ion thruster | — | −$100k | 0.68 | **no-go** |
| MEO compute or beam satellite on the starter lifter | — | infeasible (52.6° plane change, needs ~5.1 km/s) | — | **no-go** |
| Zero-g factory plus capsule return | ~$200k+ | −$200k | 0.85 | **no-go** (reentry unqualified: 7.79 of 8.0 m/s) |
| Mining or refining for rare-metal RFPs | ~$120k+ | −$120k | 0.75 | **no-go** |
| Heavy-A blueprint license to get past the starter lifter | $9k + build | −$60k | 0.75 | **no-go** |
| Buy competitor intel (Banjo, $40/query) | ~$0.1–1k | ~−$0.1k | 0.85 | **no-go**: no flight data in their tables; never send them our plans for a discount |
| Undercut pad or dish tariffs; free haulage or rideshare listing | $0 | ~$0 | 0.45–0.6 | **no-go** (blocks our pad, no demand) |

## 2. Doing nothing is a position

Earth services, licensing and trading are worth tens to low thousands of dollars: listings have never sold, and the orderbook has no trades. They are **always on at $0**, never something to "switch to".

That leaves one real switch: **stowed vs. active** at a node. Retreat means `repack_assembly` in place, which costs $0 and takes 1–3 ticks.
- **Kits appear immune to debris.** kit-38028 has survived about 1,000 ticks, 300+ of them at 100% risk, with `physical_off_earth_assets_value` steady at $121k. The server docs are silent on this, so it is empirical.
- **A kit cannot change nodes without a carrier.** After the lifter is scrapped, our `leo_return` position is fixed until we pay for a new launch.
- **Returning to Earth is never better than stowing** for compute or the tender. Reentry is only for delivering zero-g goods, as its own mission.

## 3. The policy (per node, recomputed every tick from free data)

**Models (fitted; refit every ~200 ticks from the watcher log):**
- Revenue per tick = 4.5 PFLOPs × live price after our own supply × 0.995 × pass fraction 0.66 × duty. Read the live price every time; never use a constant.
- Wear (health per tick) ≈ 0.002 + 0.000155 × risk%. This fits 0.002 when clean and ~0.0175 at 100%.
- Collision risk % is a saturating congestion index, not a kill probability. At `leo_return`, r ≈ 1 − exp(−0.069 (D + B)), with background B ≈ 6 t-equivalent today. That is why it reads ~23% at 0 t debris.
- Spike (shatter) rate at `leo_return`: λ ≈ 1/160 per tick, prior updated by counting events. Survival over a stay H ≈ exp(−λH).
- Debris clears per node: `leo_return` dD/dt ≈ −(0.074 + 0.025 D) t/tick; `leo_freeflyer` ~0.6%/tick; MEO/GEO ~0.05–0.1%/tick. A collision adds 9–14 t at once.
- Single risk reads are noisy (±3–5 points). Gate on the median of the last 10 reads, with debris as the main signal.

**Per-tick rule.** Stay active only while

    revenue_per_tick  >  parts_cost × wear  +  p_hit × (asset value + tender value)

Stowing is ~free, so this needs no long horizon. With a tender, wear costs under $150/tick even at 100% risk, so the hit probability decides. Break-even is p_hit ≈ revenue / value ≈ 0.5–0.7% per tick.

**Thresholds** (reviewers' consensus; Leo must OK the `preflight.py` changes):

| | Without repair at the node | With a tender (or confirmed public-shipyard repair) |
|---|---|---|
| **Deploy** (all held 20 ticks) | median risk ≤ 20%, debris ≤ 4 t, no spike flag, price ≥ $200 | median risk ≤ 45%, debris ≤ 4 t, no spike flag, price ≥ $200; one batch: `deploy_kit` + `bind_site_autonomy` + `repair_assembly`; then require health ≥ 0.85 |
| **Stow** (any one) | spike flag (debris +0.5 t in a tick, or a `recent_impacts` entry at the node); debris > 8 t; median risk > 55%; health < 0.75; 5-tick health slope ≤ −0.006; price < $200 for 10 ticks | same, but health < 0.70; repair whenever health < 0.85 |
| **Re-entry delay** | 30 ticks minimum after a stow | 30 ticks |
| **Paid launch (tender)** | — | debris forecast ≤ 1–4 t at arrival, median risk ≤ 50%, 20 quiet ticks, survival exp(−H/160) ≥ 0.5 over the planned stay, cash ≥ $1.5M after the spend, Leo's OK |

Leo's current rule (≤ 25% risk and ≤ 10 t, held 50 ticks) has opened about once since tick 1336. It would deadlock the plan at `leo_return`, because its risk floor is ~23%.

**Tender handling:** keep the tender **stowed except while repairing**: deploy, repair, repack. That removes most of the tender's own exposure.

**End of match:** in the last ~10 ticks, deploy every kit with health ≥ 0.85. NEV counts active assets at 1.10×, and ~10 ticks × p_hit is small. First measure, at $0, whether appraisal tracks health.

## 4. What must change in code before anything deploys

`guard.py` today acts on health only, inside a 0.60–0.50 window that one strike can skip. Before the tender launch it needs:
1. **A catalog-based exit:** stow on the triggers in section 3.
2. **Missing health:** on beacon ticks `health` is absent. Keep the last value instead of reading 0, and act on `health_bucket`.
3. **Receipts:** confirm every action, retry with a fresh key, and re-issue after a rollback or new `stream_epoch` (a 32-tick rollback happened today).
4. **One batch for arrival and redeploy:** deploy, bind, repair (and scrap the lifter) together. `fly.py deploy` sends these separately, so don't use it.
5. **Selectivity:** skip lifters (scrap them), and treat the tender with its own rule.
6. **One named operator** runs guard and deploys; everyone else stays read-only.

`compute_site_v2`'s evade trigger (risk > 5%) would evade constantly at `leo_return`'s ~23–45% floor. Raise it to "risk > node floor + 10 points, or `in_conjunction`", and confirm on the stand.

## 5. Unknowns, and $0 ways to measure them

- **Does a redeployed kit keep its pre-stow health?** kit-38028 was stowed after ~20 ticks at 100% risk, so est. 0.55–0.70. Log the first telemetry pulse after any redeploy.
- **Does NEV appraisal track health?** Log `whoami` NEV next to health every tick during the first deploy.
- **Can a public shipyard at `leo_return` repair our asset?** Two rivals list one. One `repair_assembly` receipt in the next window answers it.
- **The spike rate λ and background B** drift with other teams' fleets. `profit_watch` logs the inputs to refit them.
- **When beaming would beat compute:** if compute stays below $200 for 100+ ticks while beaming holds ≥ $400, reconsider the beam satellite (it needs a qualified transmitter site program).

## 6. Launch appraisal: long-term value, synergy, and valuing equipment against cash (tick ~3460)

`scripts/profit_watch.py` now appraises every launch, for all four resources, every 30 s from free reads only:
- the catalog (node risk, debris, impacts);
- the macro curves, and their supply trend from rivals;
- the leaderboard (every operator's NEV and off-Earth assets);
- `whoami`;
- our assets, from the newest pulse on the free company stream.

It writes the results to `data/profit/latest.json` under `valuation` and `launch_appraisals`. `--once` prints them.
`tests/test_resources_e2e.py` runs 10,000 seeded end-to-end cases against it.

### 6.1 Value launches in NEV, not cash
The score is NEV: cash 1:1, active off-Earth assets at 1.10x appraised value, wrecks at 0.05x, stowed kits included.
- **A launch turns cash into equipment.** The kit keeps NEV while it is healthy. Only the lifter and fuel (~$284k) are gone on day one.
- **Wear is depreciation.** NEV lost per active tick ≈ book × wear. At 35–45% risk (wear ~0.0075/tick) a $203k-book beam satellite loses ~$1.5k/tick of value, more than its ~$1,000/tick revenue.
- **Stowing freezes value.** kit-38028 sat at a flat $121,357 for 150+ ticks.
- **A loss leaves 5%.**
- **Deploy rule** (per tick, in the report): deploy only when
  `units × price − book × (wear + P_kill) > 0`.
  Without a tender, this is negative at every LEO node today.
- **The appraisal follows that rule.** When deploying loses NEV, it values the launch as "stays stowed": book minus cash.

**Model** (`appraise()`): expected NEV change at match end = revenue − repair parts + end equipment − cash.
- Stepped tick by tick in 10-tick chunks: within 0.5% of the per-tick reference in 10,000 cases.
- Each tick includes:
  - the active fraction (share of polls inside the guard_v2 window, shrunk to a 0.5 prior);
  - the kill rate (P_KILL 0.2% prior, updated by impacts seen at the node × an est. 20% share);
  - the rivals' supply growth on the price curve;
  - the stow at health 0.80 (0.75 with a tender).

### 6.2 Synergy with what we already have
| Synergy | Effect in the model | Size today |
|---|---|---|
| **Paid lifter** (`zerog-lifter-1` on the pad) | cash = kit + stands only | saves $284k on one launch; it can carry **one** thing (beam satellite *or* zero-g factory) |
| **Tender at the node** | repair (~10% of restored value in parts) instead of wear, so the satellite can stay up | turns beam from about break-even into **+$100k to +$290k** NEV |
| **Our own supply in the same sector** | the new unit lowers the price our existing units get (cannibalization) | small now: we sell nothing; it matters for compute + compute |
| **Same node, correlated loss** | one shatter can take everything at a node | spread beam and tender only if each can be repaired |
| **Free guard and stow** | caps the loss by stowing | already in the model (stow thresholds) |

### 6.3 Live appraisal (tick ~3460, one poll, so rates are still priors)
| Launch | Cash | NEV change by match end |
|---|---|---|
| Beam satellite → `leo_freeflyer`, paid lifter, **+tender** | $188k (+ the tender's own launch) | **+$289k** |
| Beam satellite → `leo_return`, paid lifter, +tender | $188k (+ tender) | +$100k |
| Zero-g factory + capsule → `leo_freeflyer`, paid lifter | $582k | +$99k (P(reentry ok) prior 0.70) |
| Beam satellite, paid lifter, **no tender** | $188k | about −$14k to +$1k (stays mostly stowed) |
| Compute satellite, any | $171k–455k | −$15k to −$340k |
| Any launch on a **new** lifter | +$284k | negative except beam + tender (+$5k) |
| Rare metals | — | infeasible: needs a lunar landing, mining and a ~11 km/s return |

**Findings:**
1. **Repair in orbit decides everything.** Without a tender, every flow launch is at best break-even: the guard parks it, or wear eats its book value. With a tender sharing the orbit, a beam satellite on the paid lifter is the best launch we have.
2. **`leo_freeflyer` beats `leo_return`** at today's risk and debris. The climb needs ~0.6 of the ~0.8 km/s spare, and a tender there would have to fly first.
3. **The paid lifter goes to one job.** Beam + tender (+$100k to +$290k) ranks above zero-g (+$99k, which also rests on an unflown capsule).
4. **Compute is out:** 3.6x saturated at $184 and still falling.
5. **Do nothing new on a fresh lifter** unless a tender is already up.

### 6.4 How the solar operators make money (free public data, tick ~3460)
Rivals' revenue lines are redacted on the leaderboard, so this is inference:
- **Supply:** `beamed_energy` world supply is **103 MWh/tick**, up from 9.6 at tick 1831 (10x). Price is $318 (from $454) at 0.78 saturation, so operators share **~$33k/tick**.
- **Fleet size:** 103 MWh is ~36 two-transmitter LEO satellites, or ~14 at GEO coupling.
- **They repair in orbit:** the asset leaders (New Atlantis $8.2M off-Earth, Orbital Foundry $6.8M, Banjo $5.7M, Ad Astra $3.0M) and several mid-table teams run **vacuum shipyards**. SpaceY (rank 43, shipyard) lists `sunsat-fdir-v1` ($6k license): "running on our G1 at **leo_return with 0 wear**". That is the tender synergy of 6.2, done with a shipyard.
- **NEV credits equipment:** a team that builds and keeps assets healthy books them at 1.10x. Building plus repair grows NEV even before revenue.
- **Banjo (rank 1, NEV $45.4M, 3 contracts, shipyard):** the only public offers are services, a SQL history of every company ($40/query) and a messenger ($5k). Their vehicle blueprints are private. Their NEV is far above their $5.7M of assets, so most of it is cash from contracts and services, not beaming. Their `leaderboard` table stores each company's score JSON per tick. If it holds unredacted revenue lines, one $40 query would show exactly who earns from beaming (Leo's OK; send no plans).

### 6.5 Inputs still to calibrate (all free)
- **Appraisal vs health:** log `physical_off_earth_assets_value` with health during the first active tick-run. The model assumes value ∝ health × 1.10.
- **P_KILL and HIT_SHARE:** refit from our own losses and `recent_impacts`, once history has more than one poll.
- **REPAIR_PARTS_FRAC (0.10):** read it off the first tender repair receipt.
- **Zero-g:** P(reentry ok) 0.70 is a prior until two reentry stands pass. The production rate and settlement path are docs/ZEROG.md U1–U3.
