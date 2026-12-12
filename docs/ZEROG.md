# Zero-g manufacturing: costed plan (design only, $0 so far)

Status: design. Nothing is registered, built or launched. Every paid step needs Leo's OK on issue #5 (team HOLD).

## 1. What the docs require
- **Module:** `shipyard_core` (4.2 t, $52k, `fab_rate 1.0`, draws 24 kW, makes 22 kW of heat). All three recipes say "Orbital Shipyard Only".
- **Conditions:** "undisturbed orbital microgravity" (physics.md 185). The recipes are `vibration_sensitive`, use 1.3–1.4x energy and make 1.15–1.25x heat.
- **Selling:** "physical reentry return to Earth for export settlement". Nothing sells from orbit, so every tonne must come home.
- **Moving goods:** `launch_transit` takes `cargo?` (`{commodity: tonnes}`). Inputs ride up as cargo, and the product rides down in a return vehicle at the same node. No docking is needed, if the factory's output goes to node inventory (unverified, U2).

## 2. Recipe choice (Woomera spot mid, x1.07 ask)
| Recipe | Inputs per batch | Input $ | Output | Product $ | Margin | $ per input t |
|---|---|---|---|---|---|---|
| **`zero_g_biopharma`** | 0.25 refined_rare + 0.2 silicon + 0.8 water_ice (1.25 t) | ~$16k | 0.45 t | $109k | **~$93k** | ~$74k |
| `zblan_optical_fiber` | 0.45 refined_rare + 0.7 silicon (1.15 t) | ~$29k | 0.60 t | $105k | ~$76k | ~$66k |
| `fabricate_zero_g_semiconductors` | 0.35 refined_rare + 0.9 silicon (1.25 t) | ~$24k | 0.55 t | $76k | ~$52k | ~$42k |

Prices: refined_rare $58.5k/t, silicon $1.6k/t, water_ice $105/t. Product prices from physics.md 201. World supply is 0, so price impact is about 1% per tonne (`Q_cap` 62 t).
**Pick biopharma.** It has the best margin, and its product is the lightest to bring home.

## 3. Vehicles (starter lifter: 13.5 t cargo)
| Vehicle | Blueprint | Mass | Kit (x0.91) |
|---|---|---|---|
| Factory `ancientscience-zerog-1` | frame_orbital + shipyard_core + solar_array + radiator | 9.05 t | ~$100k |
| Return capsule | frame_orbital + heatshield (L/D 0.3, chutes) + thruster + ~0.5 t fuel | ~6.1 t + product | ~$61k |

- **Factory power:** frame 4 + core 24 (x1.4 = 34) + radiator pump 1.5 ≈ 40 kW. One ROSA gives 120 kW peak, ~79 kW orbit average.
- **Factory heat:** ~32 kW against 16 kW built-in rejection, so it needs the radiator (+180 kW).
- **Capsule:** landing mass ~9.7 t with 3.6 t of product, under the 14 t chute-only limit (physics.md 4.3). Retro fuel is only for the deorbit burn. `programs/reentry_v1.py` flies chute-only, retro-only and both.
- **Site program:** `programs/zerog_site_v1.py`. It is compute_site_v2's bus control, plus the recipe, plus **duty 0 during a conjunction or flare**, so a vibration-sensitive batch is not spoiled. It is VM-clean and has tests (`tests/test_zerog_site.py`).

## 4. Flow and money
| Launch | Carries | Result |
|---|---|---|
| L1 (`zerog-lifter-1`, lifter + fuel already paid) | factory kit 9.05 t + 4.4 t inputs | 3 batches → 1.35 t biopharma, held in node inventory; factory repacks between batches (debris) |
| L2 (new lifter ~$284k) | capsule kit ~6.1 t + 7.4 t inputs | 5 more batches → 2.25 t; capsule returns **3.6 t** (L1 + L2 product) |
| Ln (each further cycle) | capsule + ~7.4 t inputs | 5 batches → 2.25 t returned |

| | L1 + L2 | Each further cycle |
|---|---|---|
| Revenue (biopharma at ~$230k/t after impact) | 3.6 t → **~$830k** | 2.25 t → ~$520k |
| Kits | factory $100k + capsule $61k | capsule $61k |
| Launches | L2 $284k (L1 is sunk) | $284k |
| Inputs | ~$130k | ~$80k |
| **Net** | **~+$255k** | **~+$95k** |

The profit is in the **first two launches**, because L1's lifter is already paid. Further cycles are thin, so stop after L2 unless the capsule is reusable or a rival sells return trips.

**Downside:**
- **Capsule fails on reentry:** we lose its cargo, ~$830k of product. Insure the capsule: a reentry burn-through *is* an RUD, though the payout covers the 45% hull, not the cargo. Expected-value break-even is P(capsule fails) ≈ 30%.
- **Factory destroyed before L2:** we lose ~$100k plus ~$40k of inputs. The factory should stay stowed except while producing.

## 5. Unknowns to settle before any spend (all free to check)
- U1 **Production rate:** does `fab_rate 1.0` mean one batch per tick at duty 1? Check by watching `processes` in `/v1/catalog`, and our first telemetry_pulse.
- U2 **Where the output goes:** node inventory or the factory's hold? This decides whether the capsule can load it with `launch_transit cargo`.
- U3 **Settlement:** does the product settle at the macro price on landing at an Earth spaceport, or does it need a `spot_trade` sell?
- U4 **Reentry:** `reentry_v1` is sim-qualified only. The real stand landing touched down at 7.79 against an 8.0 m/s limit. Run at least two paid reentry stands ($2k each) with the real capsule mass before L2.
- U5 **Capsule blueprint:** `register_blueprint` has no heatshield spec, so the capsule must use `design_parametric_vehicle` (heatshield `{diameter_m, ablator_mass_t, lift_to_drag, has_chutes}`). Check that a parametric vehicle can be built `packed` as a kit.
- U6 **Destination:** leo_return is 71% risk / 5.3 t debris now; leo_freeflyer is 8% / 0.3 t, but its plane and altitude leave ~0.2 km/s spare dv. Same window rules as the beam satellite (preflight).

## 6. Order of work
1. ($0) Settle U1–U3 and U5 from the docs and catalog, and register both blueprints.
2. (~$3k) Stand-test `zerog_site_v1` (kessler_debris, orbital_conjunction, cme_storm, high_heat). Run two reentry stands at the capsule's real mass.
3. (Leo's OK) L1: factory + inputs on `zerog-lifter-1`, through preflight. Note: this competes with the beam satellite for the same lifter.
4. (Leo's OK) L2: capsule + inputs. Return when the product is ready and Earth weather is clear.
