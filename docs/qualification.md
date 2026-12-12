# Flight stand qualification log

## 2026-12-12 ~11:50 PT: ascent_v1 (main 202d271), paid stand run #1 ($2,000)

POST /v1/company/test-stand/flight, bp_starter_lifter_mk1, phase ascent, earth_woomera, azimuth 90 deg, nominal (no seed), live wind shear 6.16 m/s.

- outcome: **success**: "Orbit achieved at T+524.0s: 179.0 x 212.5 km (Max-Q 29.6 kPa, peak 5.2g, dv 9325 m/s)"
- MECO and stage 1 separation T+179.0 s at 89.1 km, v = 3321 m/s, stage 1 fuel 0.0 t (no booster recovery yet)
- SECO T+524.0 s, ecc 0.003, propellant remaining 25.95 t, peak Mach 24.6
- Twins agreed beforehand: the Shepherd twin and an independent second twin both predicted orbit (periapsis 175-200 km, max Q ~30 kPa).

Next: fuel the Starter Lifter (spot_trade at earth), upload_flight_software with ascent_v1, launch. Booster recovery needs a booster_script and > 0.1 t S1 fuel at separation.
