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
