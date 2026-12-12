# Beam satellite: two transmitters at `leo_return`

**Status: skeleton (hack2, 2026-12-12).** Nothing here has been built, posted or spent. Sections marked **TODO** belong
to the named owner: Pramod (`phassans`) and Alan (`alcheny`), please edit this file rather than start another.
Every number in sections 2 to 5 comes from `python3 scripts/beam_design.py` (free: public catalog + local sim).
Live run used below: **catalog tick 3263**, 6,817 ticks left of 10,080, `beamed_energy` **$360/MWh**
(world supply 66.6 of 130 MWh/tick).

## 1. Decision so far (Leo, issue #5, 21:12Z)

- The beam satellite flies on **`zerog-lifter-1`** (asm-38074, lifter and fuel already paid) **instead of the tender**.
  `tender-kit-2` (kit-38659) stays at Woomera and must **not** be in the launch `kits` list.
- **One satellite, from cash. Never `draw_credit`.** A second one only under Alan's scale rule: the first shows
  ≥ $900/tick net for ~150 active ticks, zero destructive hits, and the beam price is ≥ $330.
- Four conditions before it flies:

| # | Condition | Owner | State |
|---|---|---|---|
| 1 | Alan's design (section 2) and `beam_site_v1` + `spacerace/sim/beam_site.py` + tests on main | Alan | TODO |
| 2 | Four paid stands for `beam_site_v1` ($3,000, approved): each health ≥ 0.95, 0 overheat ticks | Pramod | TODO |
| 3 | `scripts/guard_v2.py` on main and running before anything deploys | hack2, Alan reviews | in progress |
| 4 | Preflight PASS under the amended window (debris ≤ 4 t, median risk ≤ 45 % over 10 reads, 20 ticks with no new impacts), ascent twin at the real 13.45 t, kit insured. **The launch itself needs Leo's OK.** | Pramod / Alan | TODO |

## 2. Design (catalog, tick 3263)

**To fly: `beam-2T-2R-1S`** (Alan): `frame_orbital` + 2 × `solar_power_transmitter` + 2 × `radiator` + 1 × `solar_array`.

| Module | Mass t | Import cost | Gen kW | Draw kW | Heat kW | Reject kW | Storage kWh |
|---|---|---|---|---|---|---|---|
| `frame_orbital` | 3.00 | $34,000 | 0 | 4.0 | 3 | 6 | 50 |
| `solar_power_transmitter` × 2 | 3.80 each | $68,000 each | 420 each | 12.0 each | 68 each | 36 each | 60 each |
| `radiator` × 2 | 1.00 each | $9,000 each | 0 | 1.5 each | 0 | 180 each | 0 |
| `solar_array` | 0.85 | $15,000 | 120 | 0 | 4 | 0 | 0 |
| **Total** | **13.45** | **$203,000** | 960 | 31.0 | 143 | 438 | 170 |

- Kit cost at Woomera (× 0.91): **$184,730**. Insured (+8 %): **$199,508**. Slots 5 of 8.
- The lifter carries 13.5 t, so **0.05 t spare: no parts or avionics cargo on this flight.**
- There is **no battery bank**: storage is the 170 kWh built into the frame and the transmitters.

| Variant | Modules | Mass | Kit | Reject cap | high_heat peak (our sim) | Note |
|---|---|---|---|---|---|---|
| `beam-2T-2R-1S` (fly) | 2 SPT, 2 radiators, 1 solar_array | 13.45 t | $184,730 | 438 kW | 335 K | bus has its own 120 kW |
| `beam-2T-1R` (Pramod's first) | 2 SPT, 1 radiator | 11.60 t | $162,890 | 258 kW | 346 K (throttle edge) | 1.9 t spare for parts; browns out in Alan's surrogate |

## 3. Power and thermal

**What this is:** `spacerace/sim/site.py`, the compute surrogate, with the transmitter pair as the duty-scaled load
(24 kW draw, 136 kW heat), the bus powered by the `solar_array` only (120 kW; the conservative reading of "all
transmitter output goes into the beam"), and the live LEO light cycle (below). 72 ticks × 5 seeds per scenario,
site program `compute_site_v2` because it is the only one on main. **Alan's `spacerace/sim/beam_site.py` is the
authority once it lands** (his result: 2.65–3.02 MWh/tick, bus ≤ 333 K, across six scenarios × 3 seeds).

| Scenario | Min health | Bus K | Mean lit duty | Battery-empty ticks |
|---|---|---|---|---|
| nominal | 0.98 | 268–302 | 0.64 | 1 / 360 |
| cme_storm | 0.95 | 268–302 | 0.61 | 4 / 360 |
| high_heat | 0.94 | 290–335 | 0.62 | 1 / 360 |
| kessler_debris | 0.84 | 268–302 | 0.64 | 13 / 360 |
| orbital_conjunction | 1.00 | 268–302 | 0.59 | 8 / 360 |
| coolant_leak | 0.95 | 268–311 | 0.63 | 3 / 360 |

**Finding to keep: LEO is not a smooth 0.66 of sunlight.** The live catalog (ticks 3078–3090) shows `solar_flux`
at `leo_return` and `leo_freeflyer` on a 6-tick cycle: **1.03, 1.03, 0.95, 0.95, 0.0, 0.0**. Mean 0.66, but as
**two fully dark ticks (17.3 h) in every six**. So:

- The bus rides 17.3 h on **170 kWh**: mean draw in the dark must stay **under ~9.8 kW**. With the transmitters off
  the bus draws 7.0 kW (121 kWh, 71 % of storage). Repair (15 kW) or an evasion (40 kWh) in the dark empties it.
- Revenue arrives in 4 ticks of 6, zero in the other two. Read `beamed_power_revenue_usd` over a whole cycle.
- Probably also behind the 140 brownout ticks on our leaderboard row (compute-sat-1); not checked.

## 4. Earnings (tick 3263)

`MWh/tick = 2 × 420 kW × 8.64 h × 0.62 (LEO coupling) × mean lit duty (0.64 in the sim) = 2.86`, less the 0.5 % clearing fee.

| Beam price | $/tick | Payback, new money $202,508 | Payback, all-in $476,679 |
|---|---|---|---|
| **today, $360/MWh** | **$1,024** | **198 ticks** | 465 ticks |
| **half, $180/MWh** | **$512** | **395 ticks** | 931 ticks |

- **New money** = insured kit $199,508 + stands $3,000 (the lifter and fuel are sunk). **All-in** adds a lifter
  ($181,171) and fuel (~$93,000): what a second satellite would cost.
- Our own 2.86 MWh moves the price $360 → $356 (`P = 480 / (1 + 0.65 Q / Q_cap)`, Q 66.6, Q_cap 130).
- These are **per active tick**. Alan expects the guard to keep it stowed 40–60 % of the time at `leo_return`, so
  halve the $/tick and double the payback for a planning number: ~400 ticks on new money today, ~800 at half price,
  against 6,817 ticks left.
- Alan's range is $950–1,180/tick. If an 0.82 beam-efficiency factor applies (unverified), 2.86 MWh becomes ~2.35 MWh
  and today's figure ~$840/tick.
- Beam supply went 11 → 40 → 67 MWh/tick in ~1,100 ticks. The half-price row is a real case, not a stress test.

## 5. Site program

**Is `compute_site_v2` usable on a transmitter-only bus? It survives in our sim (table above), but do not fly it.**

- It evades whenever `collision_risk_pct > 5 %`. At `leo_return`'s 23–45 % floor that is permanent evasion at half
  duty (Alan). Our sim does not show this because its ambient risk is 0.01–0.3 %.
- It keeps repair and evasion loads on through the dark ticks: the battery-empty ticks in section 3.
- **Fly `beam_site_v1` (Alan):** evades only while `in_conjunction`, plus SEL power-cycle, EDAC, flare/CME derate,
  leak isolation, thermal PI, heat-by-beaming when cold. Rerun: `python3 scripts/beam_design.py --site beam_site_v1`.
- **No `power_beam_target_node` is needed.** That field steers the separate `power_beamer` module (P2P utility). A
  `solar_power_transmitter` sells into Earth's `beamed_energy` curve by itself, like a compute cluster
  (physics.md §5–6). Verify after deploy from `beamed_power_revenue_usd` deltas on the free stream.

## 6. The batch — NOT POSTED (needs Leo's OK on issue #5)

```json
[{"kind": "register_blueprint", "name": "beam-2T-2R-1S", "frame": "frame_orbital",
  "modules": ["solar_power_transmitter", "solar_power_transmitter", "radiator", "radiator", "solar_array"]}]
```
$0. The receipt's `created_id` is the blueprint id (`bp-…`). Then, only after conditions 1–3:

```json
[{"kind": "build_assembly", "blueprint_id": "<bp from the receipt>", "node_id": "earth_woomera",
  "packed": true, "insured": true, "label": "beam-kit-1"}]
```
~$199,508. `insured` can only be set at build. Then the launch, only after condition 4 and Leo's OK:

```json
[{"kind": "refuel_assembly", "assembly_id": "asm-38074", "lox_tonnes": 414.0, "lch4_tonnes": 90.2, "lh2_tonnes": 15.7},
 {"kind": "bind_flight_software", "assembly_id": "asm-38074", "phase": "ascent", "program_id": "gnc-37243"},
 {"kind": "bind_site_autonomy", "assembly_id": "asm-38074", "program_id": "<beam_site_v1 edge id>"},
 {"kind": "launch_transit", "assembly_id": "asm-38074", "destination_node": "leo_return", "launch_azimuth_deg": 46.36,
  "kits": ["beam-kit-1"], "weather_override": false}]
```
- No `cargo` (0.05 t spare). **kit-38659 is not in `kits`.** Never `weather_override`.
- On arrival: scrap the lifter. The kit stays **stowed**.
- Deploy + bind + repair go out **only through `scripts/guard_v2.py`** (`--allow-deploy`, Leo's OK), in one batch.

## 7. Blueprint id, stand runs, insurance — TODO (Pramod)

- Blueprint id: `bp-…` **TODO**
- `beam_site_v1` edge id: `edge-…` **TODO**
- Insurance: set at build **TODO** (premium paid: $…)

| Stand scenario | Final health | Overheat ticks | Duty not 0? | Pass (≥ 0.95, 0 overheat) |
|---|---|---|---|---|
| kessler_debris | TODO | TODO | TODO | TODO |
| orbital_conjunction | TODO | TODO | TODO | TODO |
| cme_storm | TODO | TODO | TODO | TODO |
| high_heat | TODO | TODO | TODO | TODO |

Record each run in `docs/qualification.json` (`known_bug` for any duty-0 run).

## 8. `beam_site_v1` and the beam surrogate (Alan, PR #14)

> **Reworked after the paid stands (issue #5):** `kessler_debris` and `orbital_conjunction` faulted at the server's
> 2,400 ops/tick limit on 44 of 72 ticks (the local counter read 915 and undercounts by at least 2.6x), and `high_heat` ran at duty 0.
> The rework is `compute_site_v1e`-sized: **292 local ops/tick** on every scenario and seed, down from 915, and
> `tests/test_beam_site.py::test_op_budget` keeps it at or under 300.
> - The program uses straight-line `x or default` reads with no helpers, and decides `evade_conjunction` first.
> - It uses v1e's thermal ramp (325/335/350/375 K → 0.8/0.55/0.3/0.05), so `high_heat` at 338 K holds 0.55 duty.
> - Dark is detected from `solar_flux` (< 0.05), with transmitters off. Coolant isolation uses v1e's 200 kPa rule.
>
> Surrogate output is unchanged (2.65–3.02 MWh/tick; high_heat 2.84–2.88). Leo's site sim: battery-empty ticks 1–8/360 (kessler 40).
> **The tables below are from the pre-rework program.** Re-run the stands: kessler_debris, orbital_conjunction, high_heat,
> and cme_storm too, because the flare/CME path was rewritten ($3,000).

- **PR #14** (`alan-beam`): `programs/beam_site_v1.py`, `spacerace/sim/beam_site.py`, `tests/test_beam_site.py`. VM-clean, ≤ 997 ops/tick.
- **Dark tick (fixed after section 3's finding).** Before the fix, the power cap `1 + budget/full_kw` still allowed ~0.8 duty with no sun, and "beam as a heater" held 0.5 when cold, so the transmitters drained the battery. In `scripts/beam_design.py` that was **~117 of 360 ticks battery-empty**. Now, when `solar_gen_kw + nuclear_gen_kw < 1`:
  - `duty_cycle 0` and `enabled false` (nothing to beam without sun);
  - no beam-as-heater; `heater_kw` only while the battery is above 2%;
  - `auto_repair` only below health 0.75 (lit: below 0.90) or on an active fault;
  - evasion stays on (safety over battery: 40 kWh).
  - Lit duty is capped at the power actually there (`budget / full_kw`).
  - That leaves the 7.0 kW transmitters-off bus: 121 kWh over 17.3 h, inside the 170 kWh.
- **`scripts/beam_design.py --site beam_site_v1`** (Leo's site sim, real 4 lit / 2 dark cycle, 13.45 t design):

| Scenario | Min health | Bus T (K) | Lit duty | Battery-empty ticks (before → after) |
|---|---|---|---|---|
| nominal | 0.93 | 268–299 | 0.64 | 117 → **1** /360 |
| cme_storm | 0.95 | 268–299 | 0.61 | 115 → **4** |
| high_heat | 0.89 | 289–330 | 0.60 | 116 → **3** |
| kessler_debris | 0.78 | 268–301 | 0.64 | 116 → **38** (dark-tick evasions, 40 kWh each) |
| orbital_conjunction | 0.97 | 268–299 | 0.59 | 117 → **8** |
| coolant_leak | 0.93 | 268–307 | 0.63 | 118 → **3** |

  Earnings at tick 3389 ($358/MWh): 2.86 MWh/tick, **$1,020/tick**, payback 199 ticks on new money ($202.5k), 467 all-in. At half price: $510/tick, 397 / 935 ticks.
- **`spacerace/sim/beam_site.py`** (Alan's surrogate, 400 ticks × seeds 1–3, all 3/3 OK):

| Scenario | MWh/tick | Bus T (K) | Min health |
|---|---|---|---|
| nominal | 2.88–2.93 | 273–290 | 0.84 |
| cme_storm | 2.65–2.72 | 270–290 | 0.82 |
| high_heat | 3.01–3.02 | 290–333 | 0.84 |
| kessler_debris | 2.88–2.92 | 271–290 | 0.62 |
| orbital_conjunction | 2.68–2.74 | 271–290 | 0.79 |
| coolant_leak | 2.88–2.93 | 277–298 | 0.94 |
| cold | 1.52–1.55 | 230–281 | 0.84 (battery reaches 0%) |

- **Agreement with section 3:** MWh agree (2.86 vs 2.65–3.02). My surrogate averages sunlight (0.66) instead of discrete dark ticks, so **its battery numbers don't test the 4/2 cycle**: use the site-sim column above for that. Open question 1 (does a disabled transmitter still draw 12 kW?) stays open. If it does, the dark bus is 31 kW, the battery empties every dark tick, and only a lighter bus or a `battery_bank` (2 t, does not fit) fixes it. Check it on the first pulse.

## 9. Ascent twin at 13.45 t (Alan)

`run_ascent(ascent_v1, payload_t=13.45)`, 20 seeds: **20/20 orbit_achieved**.
- Periapsis 175.7–185.6 km; eccentricity ≤ 0.0022.
- Max Q ≤ 31.8 kPa (limit 52; 54 with the fairing check); peak 4.8 g.
- Propellant left 13.6–14.15 t.
- `twin.simulate_ascent` now takes `payload_t` (PR #14). Preflight should pass 13.5 (one line in PR #13's `check_ascent`).

## 10. Preflight PASS output — TODO (Pramod)

Paste the full output here and on issue #5 before asking Leo for the launch. **TODO**

## 11. Open questions

1. Does the transmitter's 12 kW draw stop when it is disabled in the dark? If not, the bus draws 31 kW for 17.3 h
   (536 kWh against 170 kWh) and browns out every cycle whatever the site program does.
2. Does a debris wreck count as an RUD for the insurance payout? The first wreck's `rud_count` will tell.
3. Real MWh/tick against the 2.86 arithmetic (coupling, the 0.82 efficiency factor, pass gating). One full 6-tick
   cycle of `beamed_power_revenue_usd` after deploy answers it.
4. `leo_freeflyer` read 9.8 % / 0.95 t at tick 3090 (inside even the old 25 % gate) with the same 0.62 coupling. But
   the raise plus plane change is ~0.6 km/s of the lifter's ~0.8 km/s spare, untwinned, and it is away from where the
   tender will be. `leo_return` for the first one (Alan).
