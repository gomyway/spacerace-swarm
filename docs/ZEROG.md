# Zero-g biopharma: business plan (team ancientscience, home earth_woomera)

Status: code ready, **$0 spent**. Every paid step needs Leo's OK (team HOLD) and must pass the gates below.
Facts as of tick ~4100 (free reads plus docs). Figures marked est. are estimates.

## 1. Decision
**Conditional GO, in two stages.** L1 (~$155k) runs only after the three free checks in section 7 pass. L2 (~$431k) runs only if L1 shows a rate (U1) and an output location (U2) that work, and cash is at least $1.931M. Stop after L2.
- **Why zero-g:** it is the only sector with no rivals (world supply 0). Beam has crashed to ~$210 and is 2x saturated.
- **Why it is conditional:** the EV is positive only if the factory's residual value counts, and only if the lifter's book value is not already in NEV (section 4).

## 2. Design
| Asset | Blueprint | Mass | Kit | Notes |
|---|---|---|---|---|
| Factory `ancientscience-zerog-1` | frame_orbital + shipyard_core + solar_array + radiator (no battery) | 9.05 t | ~$100.1k | Power margin 1.92 and heat closes. A battery would cost one batch of room (only 1 batch fits). Site program `programs/zerog_site_v1.py`. |
| Return capsule | `design_parametric_vehicle`: frame_orbital + heatshield {4.5 m, ablator 0.25 t, L/D 0.3, chutes} + small deorbit stage | ~6.1 t + 3.6 t product = 9.7 t at entry (est.) | ~$61.3k + 8% insurance (~$4.9k) | Chute-only limit 14 t; touchdown limit 8.0 m/s. Insurance pays 45% of the hull on RUD; cargo is not covered. |

- **Node:** leo_freeflyer. Median risk 34.5%, debris ~0 t, inclination 28.5 deg. Launching due east from Woomera needs a 2.46 deg plane change, which passes preflight. leo_return is out (median 71%).
- **Recipe:** `zero_g_biopharma`, 0.25 refined_rare + 0.2 silicon + 0.8 water_ice (1.25 t, $16.09k) -> 0.45 t of product. Energy x1.4, heat x1.15, vibration_sensitive.
- **Selling:** landing does not settle the product. We must `spot_trade` it (delta_tonnes < 0) at an Earth spaceport. Base price $241.8k/t; fills may come at bid ~x0.93 (est.); fee 0.5%; impact P = P_base/(1+0.65*Q/126.9).

## 3. Staged flow and cash (floor $1.5M; one paid step <= 30% of cash)
| Step | Carries | Cost | Cash before -> after | Gate |
|---|---|---|---|---|
| L1 (existing `zerog-lifter-1`) | factory kit + 3 batches of inputs (3.75 t) = 12.8 t | ~$155k (factory + inputs + stands) | $1.998M -> ~$1.843M | free checks, launch window, preflight `--kit zerog` |
| Production | 3 batches -> 1.35 t | $0 | - | U1/U2 answered after batch 1, else abort |
| L2 (new lifter + fuel $284.6k) | capsule + 5 batches of inputs (6.25 t) | ~$431k incl. premium | needs >= **$1.931M** -> >= $1.5M | `staging()`, paid-step gate, preflight `--kit capsule` |
| Return | 8 batches -> 3.6 t | $0 | - | reentry gate |
| Sell | lots of <= 0.9 t | 0.5% fee | + ~$0.76-0.82M | stop on any lot under $205.5k/t |

After L1, cash is ~$1.843M. L2 waits until cash recovers to $1.931M, or it does not fly. At $1.92M the gate fails.

## 4. Economics (`python3 -m spacerace.zerog_plan`)
Total cash in: $581.4k (plan A), or $586.3k with the capsule premium (the default). EV = 3.6 t x price x 0.982 (impact) x 0.995 (fee) x 0.962 P(factory survives) x p_ok - cash. "With res." adds the factory's residual value (~$106k at 1.10x).

| p_ok | $175k/t (with res. / without) | $241.8k/t base | $224.9k/t (bid x0.93, est.) |
|---|---|---|---|
| 0.60 | -$125k / -$231k | +$11k / -$95k | -$46k / -$152k (est.) |
| 0.70 | -$66k / -$172k | **+$92k / -$14k** | +$53k / -$53k (est.) |
| 0.80 | -$7k / -$113k | +$174k / +$68k | +$129k / +$23k (est.) |
| 0.95 | +$82k / -$24k | +$297k / +$191k | +$243k / +$137k (est.) |

| Sensitivity | Value |
|---|---|
| Break-even p_ok at base price (with res. / without) | 0.587 / 0.717 (plan A without premium: 0.581 / 0.711) |
| Break-even p_ok at bid x0.93 | ~0.63 / ~0.77 (est.) |
| Lifter book value `lifter_book_usd` = $217k (Q1) | EV at p_ok 0.70, base price, with res.: +$92k -> **-$125k** |

The reentry sim gives p_ok of about 1.0 at our mass and shear up to 6.16 m/s (section 6). Our real p_ok is set by the stands and by shear on the day.

## 5. Risk profile mapped to rules
| Risk | Rule / code | Threshold |
|---|---|---|
| Launch into bad conditions | `zerog_gate.launch_window`, preflight | median of >= 10 risk reads <= 45%, debris <= 4 t, 20 quiet ticks |
| Factory wear over its life | `zerog_gate.lump_exposure`, preflight lump gate | cumulative wear <= 0.15 and P(kill) <= 5%. At 34.5% risk that is 0.00735 wear/tick, so **about 20 active ticks** (P(kill) 3.9%) |
| Node turns bad | guard R4, site program pause/evade | median > 45%, or debris > 4 t (evade) / > 2 t (abort) |
| Factory idle | guard **Z1** (new) | duty 0, flare or conjunction for 2 ticks and no batch in progress -> stow |
| Health | `zerog_gate.factory_action` | stow at < 0.80 (0.75 with a tender) or slope <= -0.006; write off at < 0.50 without a tender |
| Reentry | `zerog_gate.reentry_gate`, `zerog_capsule.py reentry` | FPA within -2..-7 (plan -4.0), home_weather clear, insured, shear <= stand case (hold above 13 m/s) |
| Capsule qualification | preflight `--kit capsule` | 2 passing atmospheric_reentry stand rows at >= 9.7 t. **Fails today:** the only row is at 8.5 t |
| Cash | `zerog_plan.staging`, `zerog_gate.paid_step_gate` | floor $1.5M, step <= 30% of cash, no paid step at >= 10% NEV drawdown, appraisal edge must be > $25k |

## 6. Worst cases and kill criteria
| Worst case | Loss | Response |
|---|---|---|
| Factory killed before L2 | ~$155k (L1) | stop the program; L2 is never bought |
| U1 or U2 unknown after batch 1 | ~$155k less residual | abort; repack the factory |
| Capsule burns through or lands hard | ~$431k + 3.6 t of product; hull 45% insured | hold if weather/FPA/shear/insurance fail |
| Shear >= 26 m/s on reentry | hard landing in the sim at every mass | hold reentry above 13 m/s |
| Price falls to $175k/t, or fills only at bid | EV negative unless p_ok >= 0.8 | sell floor $205.5k/t; hold unsold lots |
| Lifter book already in NEV | EV -$125k | decide at the free check Q1 |

**Kill:** appraisal edge <= $25k. freeflyer median > 45%, debris > 2 t, or a new impact at the node -> stow/abort. Health < 0.80 or slope <= -0.006 -> stow. Health < 0.50 without a tender -> write off. U1/U2 unknown after the first batch -> abort. Reentry held if weather fails, FPA is outside -2..-7, or insurance is missing. NEV drawdown 10% -> no new paid step.

## 7. Free checks first ($0; free reads only, never `/v1/company/telemetry` or `/state`)
| Id | Question | How | If it fails |
|---|---|---|---|
| Q1 | Is the lifter's ~$217k book value already in NEV? | NEV before and after, from the free stream | re-run EV with `lifter_book_usd=217000`; likely NO-GO |
| U1 | How many runs per tick is `fab_rate 1.0`? | catalog `processes`; first pulse after L1 | 8 batches in ~20 active ticks needs >= 0.4 runs/tick; below that, cut batches |
| U2 | Does the output go to node inventory or the factory hold? | catalog/docs; first batch after L1 | capsule cannot load it -> abort L2 |

## 8. Runbook (dry-run by default; `--execute` is refused while `spacerace.HOLD` is True)
| # | Command | Cost | Approver |
|---|---|---|---|
| 0 | `PYTHONPATH=. python3 -m spacerace.zerog_plan` | $0 | - |
| 1 | `python3 scripts/preflight.py --kit zerog --ticks 20` | $0 | - |
| 2 | `python3 scripts/zerog_factory.py build --batches 3` (then `--execute`) | ~$100k kit + ~$48k inputs | Leo |
| 3 | `python3 scripts/zerog_factory.py launch --lifter asm-N` | $0 (lifter paid) | Leo |
| 4 | `python3 scripts/zerog_factory.py deploy --lifter asm-N` | $0 | lead |
| 5 | Watch U1/U2 after batch 1; guard_v2 runs Z1/R4 | $0 | lead |
| 6 | `python3 scripts/preflight.py --kit capsule --entry-mass 9.7` (needs 2 stands at >= 9.7 t, ~$2k each) | ~$4k | Leo |
| 7 | `python3 scripts/zerog_capsule.py build --cash <cash>` | ~$431k | Leo |
| 8 | `python3 scripts/zerog_capsule.py launch` / `deploy` | $0 | lead |
| 9 | `python3 scripts/zerog_capsule.py reentry --fpa -4.0 --weather clear --wind-shear-ms <s> --insured --product-t 3.6` | $0 | Leo |
| 10 | `python3 scripts/zerog_capsule.py sell --tonnes 3.6 --bid-usd-per-t <bid>` | 0.5% fee | lead |

## 9. Measured sim results
**Reentry** (`scripts/reentry_sweep.py`, programs/reentry_v1.py on spacerace/sim/reentry.py; wind uses the physics.md:108 shear formula). Cells give P(ok) / touchdown p50 / touchdown max in m/s; the limit is 8.0 m/s. Results were the same at FPA -3.5, -4.0 and -5.0; peak g was 4.8 / 4.8 / 7.0.

| Mass | shear 0 | 6.16 | 13 | 26 | 52 |
|---|---|---|---|---|---|
| 9.7 t (plan) | 1.00 / 6.27 / 6.31 | 1.00 / 6.61 / 6.68 | 1.00 / 7.74 / 7.90 | 0 / 11.05 / 11.46 | 0 / 19.3 / 20.2 |
| 13.4 t | 1.00 / 7.36 / 7.41 | 1.00 / 7.65 / 7.72 | 0 / 8.65 / 8.80 | 0 | 0 |
| 10.7 t (1 t fuel) | 1.00 / 6.58 / 6.63 | 1.00 / 6.91 / 6.97 | ~0.5 / 8.00 / 8.15 | 0 | 0 |

**Factory** (`tests/test_zerog_sim.py`, spacerace/sim/site.py, 6 scenarios x 5 seeds x 120 ticks): **4 of 6 checks pass, 2 fail.**

| Scenario | Tmax K | ops/step | productive ticks | min health |
|---|---|---|---|---|
| nominal | 290 | 313-329 | 84-96 | 0.23-0.36 |
| high_heat | 322 | 313-329 | 85-96 | 0.20-0.36 |
| kessler_debris | 290 | 307-339 | 0 | 0.74-0.80 |
| orbital_conjunction | 290 | 313-329 | 73-81 | 0.34-0.45 |
| cme_storm | 290 | 313-334 | 75-90 | 0.29-0.44 |
| coolant_leak | 290 | 321-327 | 86-97 | 0.25-0.33 |

- **Pass:** no thermal runaway, no VM faults, duty 0 in every hazard tick, and the factory produces in nominal.
- **Fail:** the program has no health/wear stow and no input gating, so health falls to about 0.2. Ops run 307-339 against our 300 budget (the VM allows 2400). `tests/test_zerog_site.py` counts a worst case of 293 ops, so the two counts disagree.

## 10. Open issues (block L1 until fixed)
1. The site program needs a health/wear stop (< 0.80, or 0.15 cumulative wear) and input gating; guard Z1/`factory_action` cover this from the ground only.
2. Ops count: 293 in the site test vs 307-339 in the sim; settle it under 300.
3. Guard Z1 field names (`duty_cycle`, `flare_active`, `in_conjunction`, `batch_in_progress`) are assumed. If the live pulse lacks them, Z1 never fires.
4. `spacerace/reentry_design.py` (and so `reentry_twin` imports) is broken against `spacerace.twin`. The capsule and sweep scripts hard-code a 6.1 t dry mass (est.).
5. `spot_trade` has no limit price, so the $205.5k/t sell floor is checked by the script, not by the server.
6. The capsule stand record has only an 8.5 t row; we need 2 rows at >= 9.7 t.
