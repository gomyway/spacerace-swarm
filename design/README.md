# design/ — compute-cluster station

`python3 -m design.vehicle` prints the budget plus the action JSON. It never submits anything. `--json` prints the action JSON only.
Check: `python3 -m tests.test_vehicle`. It checks the JSON against `docs/schema-actions.json` (required and unknown fields, enums) and runs the physics sanity asserts.

## Decisions
- **Packed kit on the starter lifter.** The station is a separate `register_blueprint`, built with `packed: true` and flown with `launch_transit ... kits: [kit-cc-1]`. It is then unpacked with `deploy_kit`. The starter lifter hull is free, so we pay only for modules and propellant.
- **Orbit: `leo_freeflyer` (560 km, 28.5°), not `leo_return` or `sso_polar`.** The catalog shows `collision_risk_pct = 100` for both `leo_return` and `sso_polar` (74 t and 60 t of debris, with Kessler collisions in `recent_impacts`). `leo_freeflyer` is at about 0.5–0.75 %. The cost is about 300 m/s more Δv: we launch due east (az 90°, giving 31° inclination) and need a 2.5° plane change of about 325 m/s. Revenue is the same at every LEO node. The dish bandwidth floor of 25 Mbps gives a cap of 20.8 PFLOP, far above 4.5 PFLOP, so the only limit is the ±118° pass cone, roughly 65.6 % of ticks.
- **Station** (`frame_orbital`, 7 of 8 slots): compute_cluster, 3× solar_array, 1× battery_bank, 2× radiator.
  - Mass: **11.95 t**. Build cost: $185k × 0.91 = **$168k**.
  - Power: 360 kW × 0.66 = 237.6 kW average against 187 kW of draw. Two arrays would give only 158 kW.
  - Battery: 940 kWh total storage, enough for one fully dark 1.08 h substep (202 kWh). If the server really averages duty over the tick, the battery is unused. Dropping it gives 9.95 t.
  - Radiators: rejection capacity is 390 kW against 193 kW of heat. The bus sits at 312 K in sun (265 K sink) and 284 K in umbra, and 270 K idle in umbra. One radiator would push the bus to 340 K, above the 335 K derate.

## Numbers (from the snapshot in docs/catalog.json)
| item | value |
|---|---|
| payload for the ascent agent | **12 t** (11.95). Fallback without the battery: 10 t |
| required Δv to `leo_freeflyer` | 9,583 m/s (losses 1.9 km/s, guessed) |
| guessed starter lifter vacuum Δv at 0/2/5/10/12 t | 13,901 / 13,356 / 12,661 / 11,729 / 11,414 m/s |
| full propellant (guessed stages) | lox 396.9 t, lch4 90.2 t, lh2 12.9 t → **$97k** (ask 1.07× plus AMM) |
| revenue | 4.5 PFLOP × 0.656 × ~$597 ≈ **$1,761/tick** |
| payback (build + fuel) | **about 151 ticks** |

## Known guesses (fix when known)
- The stages of `bp_starter_lifter_mk1` are not in any $0 doc. They come from `sim.ascent.STARTER_LIFTER_GUESS`. The real values come from `/v1/company/telemetry` blueprints, which is metered and needs user approval. Refuel amounts and propellant type follow the guess.
- The pass fraction of 236/360 and whether revenue needs `high_gain_pass` are assumptions.
- "Come home": `repack_assembly` turns the station back into a kit, which then rides a heatshield vehicle (the reentry agent's capsule) through `atmospheric_reentry`. The 8th slot could hold a `heatshield`, but the station has no thruster to deorbit itself.
- Upgrade: in `geo_ring` the node co-rotates with the dish (about 23.93 h). That could mean a pass on every tick, worth about +50 % revenue, but it needs a ~4 km/s transfer stage.
