# Ascent twin calibration

Ground truth: the paid stand run of `programs/ascent_v1.py` (docs/qualification.md). Conditions: bp_starter_lifter_mk1,
earth_woomera, azimuth 90, nominal (no seed), live wind shear 6.16 m/s.

## Real stand run vs each sim (same case: nominal, wind shear 6.16 m/s)

| | periapsis km | apoapsis km | Max-Q kPa | peak g | SECO T+ s | prop left t | S1 sep |
|---|---|---|---|---|---|---|---|
| **Real stand run** | **179.0** | **212.5** | **29.6** | **5.2** | **524.0** | **25.95** | **T+179.0, 89.1 km, 3321 m/s, 0.0 t** |
| sim/ascent (now behind twin) | 177.51 | 211.48 | 29.69 | 5.15 | 523.0 | 26.12 | T+179.0, 89.4 km, 3330 m/s, 0.0 t |
| sim_ref, after burnout fix | 177.51 | 211.48 | 29.69 | n/a | 523.0 | 26.12 | T+179.0, 0.0 t |
| sim_ref, before fix | 181.74 | 213.88 | 29.69 | n/a | 523.5 | 26.21 | T+179.5, 0.0 t |
| old twin.py (catalog blueprint), seed 0 | 175.65 | 200.86 | 29.76 | n/a | 591.0 | n/a | n/a |

The old twin cannot fly the nominal case: it has no seed=None mode and no wind-shear input. Its
**50-seed** spread was apoapsis 200.7-201.9 km and SECO T+585 to T+604.5. The real 212.5 km and T+524 both fall
outside that spread. Its periapsis looked right (median 179.8 km) only because ascent_v1 cuts off on periapsis.

## Seed dispersion: twin.simulate_ascent, seeds 0-49

| | min | median | max | real |
|---|---|---|---|---|
| periapsis km | 175.06 | 179.48 | 183.54 | 179.0 |
| apoapsis km | 209.62 | 212.49 | 216.72 | 212.5 |
| SECO T+ s | 518.0 | 523.0 | 530.0 | 524.0 |
| Max-Q kPa | 28.54 | 29.77 | 32.55 | 29.6 |

All 50 seeds reach orbit with SECO, and every real value lies inside the band.

## What changed and why

- **`twin.simulate_ascent` is now a thin contract wrapper over `sim.ascent.run_ascent`.** It uses the real
  `fixtures/starter_lifter.json` (S1 9x890 kN eps 16, S2 2x580 kN eps 78, fairing 4.8 x 12.5 m 1.615 t) and only
  the three dispersions documented in physics.md (atm, thrust, wind). The hand-built catalog blueprint and the
  undocumented isp/prop dispersions are gone. `seco` now means the server's orbit_achieved: an explicit cutoff
  into a valid orbit.
- **Loader sandbox (from MAIN's twin), now shared by twin, sim and sim_ref:** `sim.ascent.load_step` runs
  `vmcheck.check(src, entry)` plus `vm_lint.lint` (for `step`), then executes the program with only the VM
  builtins and a math-only `__import__`. `import os` raises ValueError in all three.
- **Why sim and sim_ref disagreed (181.7 vs 177.5 km).** The cause was S1 burnout inside a 0.5 s step. sim
  scales the step's throttle so that it burns exactly the remaining fuel (0.0 t at T+179.0). sim_ref cut thrust
  only inside the RK4 substeps where mp <= 0, which left 0.14 t of dregs. S1 then burned for one more step and
  separated at T+179.5. The real run separated at T+179.0 with 0.0 t. sim_ref now applies the same per-step
  clip, and the two sims agree to below 1e-9 km of periapsis over seeds 0-49.
- The 177.5 x 211.5 km figure is the wind-shear-6.16 case. With wind shear 0, both sims give 176.47 x 210.90 km.

## Known guesses (not calibrated by the one stand run)

- Frame mass: about 4.21 t (blueprint dry_mass_t minus the stage dry masses and the fairing) is assumed to
  ride to orbit on the last stage.
- No stage split with partial fuel was flown, so only burn-to-depletion staging has been checked.
- The remaining offsets (periapsis -1.5 km, apoapsis -1.0 km, SECO -1 s, propellant +0.17 t) come from a
  single data point.
