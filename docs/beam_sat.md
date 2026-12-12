# Beam satellite (solar_power_transmitter) at leo_return

Owner: builder `beam`. Files: `programs/beam_site_v1.py`, `spacerace/sim/beam_site.py`, `tests/test_beam_site.py`.
Test: `python3 -m unittest discover -s tests -p test_beam_site.py -v` (offline, stdlib only).

## 1. How beaming earns (from the docs)

The catalog has two different beaming modules. Only one of them earns macro revenue:

| Module | What it is | How it is paid |
|---|---|---|
| `solar_power_transmitter` (SPT, Sensors/Comms/**Macro Infrastructure**, 3.8 t, 420 kW gen, $68k) | Space solar and a phased-array microwave link to Earth | Sells **into Earth's `beamed_energy` macro curve**. physics.md §5: "continuous power beaming (`MWh/tick`) scaled by orbital coupling (`geo_ring 1.00`, `meo_ring`/`sso_polar 0.88`, LEO `0.62`) × geometric eclipse flux". §6: `beamed_energy` is $480/MWh base on `P = P_base/(1+0.65 Q/Q_cap)`. |
| `power_beamer` (Power & Thermal, 140 kW `beam_capacity_kw`) | Wireless power utility for other assemblies | P2P only: `set_utility_tariff`, and the buyer calls `subscribe_power_grid`. Steered with `set_policy.power_beam_target_node/_company` or the step_site key `power_beam_target_node`. |

**Answer: an SPT needs no buyer, subscriber or `power_beam_target_node`.** It sells to Earth's macro curve on its own, exactly as
`compute_cluster` sells `orbital_compute` (our compute-sat-1 earns with no buyer). The evidence: `beamed_power_revenue_usd` is a
company macro revenue counter in `whoami` and `telemetry_pulse`, next to `orbital_compute_revenue_usd`. Macro `tick_world_supply`
for `beamed_energy` is non-zero (~0.25 saturation today) with no power_beamer subscriptions visible. `power_beam_target_node` is
the `power_beamer` P2P steering. So `beam_site_v1` never sets it (leave the default = Earth).

**Coupling at leo_return: 0.62** (LEO), times the eclipse flux (orbit-average sunlit ~0.66 in LEO). GEO would be 1.00 × ~0.98,
about 2.4x per module, but the Starter Lifter only reaches LEO.

Not stated in the docs (to verify on the first beam sat from `telemetry_pulse.beamed_power_revenue_usd` deltas, never `/company/state`):
whether `processes.physics.power_beam_efficiency = 0.82` also applies to SPTs, whether "eclipse flux" means 0.66 × flux or the node
`solar_flux` (~0.95), and whether `duty_cycle` above 1.0 (overdrive) scales MWh. The surrogate has knobs for each (`beam_eff`,
`sunlit_frac`, program `MAX_DUTY`).

## 2. Blueprint `ancientscience-beam-1`

```json
{"kind": "register_blueprint", "name": "ancientscience-beam-1", "frame": "frame_orbital",
 "modules": ["solar_power_transmitter", "solar_power_transmitter", "radiator", "radiator", "solar_array"]}
```

| Budget | Value |
|---|---|
| Mass | 3.0 + 2×3.8 + 2×1.0 + 0.85 = **13.45 t** (cargo limit 13.5 t; 3 SPTs = 14.4 t does not fit) |
| Kit cost (import × 0.91 Woomera) | (34k + 2×68k + 2×9k + 15k) × 0.91 = **~$184.7k** (compute kit $168.4k) |
| Heat in at duty 1 | SPT 2×68 + frame 3 + ROSA 4 + ~8 solar absorption = ~151 kW |
| Heat reject cap | 2×180 radiators + 2×36 SPT + 6 frame = 438 kW → bus ~290 K nominal, ~332 K in `high_heat` (one radiator would sit at ~338-345 K in high_heat, on the throttle edge) |
| Bus power | frame 4 + radiator pumps 3 + SPT 2×12 = 31 kW. The 120 kW ROSA (~79 kW orbit average) carries the bus **even if all SPT power goes into the beam**. Without it the surrogate browns out and beams nothing in that worst case. Storage 170 kWh (frame 50 + 2×60 SPT), no battery_bank (2 t does not fit). |

## 3. Expected revenue vs compute

Per tick at leo_return, 2 SPTs: 0.84 MW × 8.64 h × 0.62 × 0.66 × ~0.98 duty ≈ **2.9 MWh/tick** (2.4 if the 0.82 efficiency applies).
At today's ~$405/MWh that is **~$950-1,180/tick**. Our 2.9 MWh adds ~0.02 saturation, so the price drops ~1 %.

A compute sat gives 4.5 PFLOP × ~$210 (market ~3x saturated) ≈ **$945/tick**, and each new cluster pushes that price down further.
The beam sat earns about the same or more, costs ~$16k more, and sells into the unsaturated market. **Recommendation:** build the next
satellite as `ancientscience-beam-1` as a probe. If `beamed_power_revenue_usd` rises by ≥ $800/tick, alternate beam and compute
sats, or go beam-only while compute stays above ~2x saturation. If it rises by < $600/tick (some coupling or efficiency we
did not model), go back to compute. Either way each sat repays its ~$470k (lifter + fuel + kit) in ~500 ticks, against ~8,700 left.

Deploy as usual (`docs/qualification.md`, `scripts/first_launch.py`): `upload_site_autonomy` beam_site_v1 and bind it **before leaving the pad**,
launch_transit leo_return az 46.36 with the kit, `deploy_kit`, `bind_site_autonomy`, then `set_policy {duty_cycle: 1.0, enabled: true}` (no beam target).

## 4. step_site: `programs/beam_site_v1.py`

Ops ~900-910/tick in `vmcheck` (limit 2,400; our cap 1,500). Every telem read tolerates missing or `None` keys.
- **SEL latched** → `avionics_power_cycle`, duty 0, nothing else.
- **Flare / CME ≤ 1 tick** → duty ≤ 0.2; **SEU** ≥ 10 (≥ 2 in a storm) → `edac_scrub`.
- **Conjunction** → `evade_conjunction` only while `in_conjunction`. Node-level `collision_risk_pct` is 8-40 % in LEO at all times,
  so a `risk > 5` rule would evade forever at half duty. Note: `programs/compute_site_v1.py` has that rule (not my file).
- **Coolant leak** → pressure < 180 kPa or falling > 5 kPa/tick latches the loop as bad; switch to the healthy loop and derate the thermal ceiling to 75 %.
- **Health** < 0.9 or an active fault → `auto_repair` at 15 kW.
- **Thermal** → feedforward radiator capacity at 325 K plus P+I; zero duty above 345 K. Below 255 K: hold beam duty ≥ 0.5 as a heater, then `heater_kw`.
- **Power** → cut duty only if bus loads exceed the solar plus a battery allowance.
- `MAX_DUTY = 1.0`. Overdrive 1.5 gives +48 % MWh in the surrogate (still thermally safe), at ~2.25x SPT heat and 2.9x wear. Raise it only after the live revenue check shows MWh scale with duty.

## 5. Surrogate results (`spacerace/sim/beam_site.py`, 400 ticks, seeds 1-3)

| Scenario | Success | MWh/tick | Delivered duty | Bus T range (K) |
|---|---|---|---|---|
| nominal | 3/3 | 2.88-2.93 | 0.97-0.99 | 273-290 |
| cme_storm | 3/3 | 2.65-2.72 | 0.89-0.92 | 270-290 |
| high_heat | 3/3 | 3.01-3.02 | 0.96-0.97 | 290-333 |
| kessler_debris | 3/3 | 2.88-2.92 | 0.97-0.98 | 271-290 |
| orbital_conjunction | 3/3 | 2.68-2.74 | 0.90-0.92 | 271-290 |
| coolant_leak | 3/3 | 2.88-2.93 | 0.97-0.99 | 277-298 |
| cold (sun 0.35, 195 K sink, start 230 K) | 3/3 | 1.52-1.55 | 0.97-0.99 | 230-281 |

Hazard semantics (SEL/SEU rates, MMOD, leak model, thermal mass 30 kWh/K) are guesses, made at least as harsh as the server's.
Calibrate with one $750 autonomy stand run (`high_heat`) before relying on the numbers.
