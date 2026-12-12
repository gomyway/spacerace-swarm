# Flight stand qualification log

## 2026-12-12 ~11:50 PT: ascent_v1 (main 202d271), paid stand run #1 ($2,000)

POST /v1/company/test-stand/flight, bp_starter_lifter_mk1, phase ascent, earth_woomera, azimuth 90 deg, nominal (no seed), live wind shear 6.16 m/s.

- outcome: **success**: "Orbit achieved at T+524.0s: 179.0 x 212.5 km (Max-Q 29.6 kPa, peak 5.2g, dv 9325 m/s)"
- MECO and stage 1 separation T+179.0 s at 89.1 km, v = 3321 m/s, stage 1 fuel 0.0 t (no booster recovery yet)
- SECO T+524.0 s, ecc 0.003, propellant remaining 25.95 t, peak Mach 24.6
- Twins agreed beforehand: the Shepherd twin and an independent second twin both predicted orbit (periapsis 175-200 km, max Q ~30 kPa).

Next: fuel the Starter Lifter (spot_trade at earth), upload_flight_software with ascent_v1, launch. Booster recovery needs a booster_script and > 0.1 t S1 fuel at separation.

## 2026-12-12 ~12:20 PT: first launch (asm_starter_lifter_1 -> leo_return): orbit, then lost

Reached leo_return (earth_orbit_achieved = true), but no site autonomy was bound: the bus overheated
(18 overheat ticks) and the lifter became a wreck. Lesson: bind a step_site program to EVERY off-Earth assembly
before it leaves the pad. Also: refuel above the 520 t tank capacity is refused (now 414.0 / 90.2 / 15.7 t).

Lesson 2 (~$118k): GET /v1/company/state is metered as a cold-recovery resync (1 free full pull per 32 ticks,
DSN tariff after). Never poll it. Read receipts and assembly health from /ws/company/stream (telemetry_pulse, action_receipt).

## 2026-12-12 ~12:45 PT: compute-sat-1 live, selling orbital compute

- Autonomy stand ($750), programs/compute_site_v1.py, scenario high_heat, 72 ticks: survived, final health 1.0, 0 brownout, peak 413 K for 3 ticks, final 320 K.
- register_blueprint ancientscience-compute-1 (bp-37404): frame_orbital + compute_cluster + 3x solar_array (360 kW) + battery_bank + 2x radiator (360 kW).
- build lifter-2 (asm-37406, $181,171); fuel $103,406; packed kit-37412 (11.9 t, $168,350); bind ascent_v1 + compute_site_v1; launch az 46.36 to leo_return with the kit; deploy as compute-sat-1 (asm-37432) + bind compute_site_v1.
- First 9 ticks: health 0.99, bus 298.5 K, power_ratio 1.0, orbital_compute_revenue_usd 16,478 (~$1.8k/tick).
