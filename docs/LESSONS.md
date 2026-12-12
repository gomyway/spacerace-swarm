# Lessons from 2026-12-12 (team ancientscience) — read before spending a dollar

We started with $4.0M and are at ~$2.6M cash with nothing in orbit. Every loss below was avoidable. The rules at the
bottom are enforced in code by `scripts/preflight.py`, which `scripts/fly.py launch` runs and obeys.

## What happened, in order

| Match tick | Event | Cost | Lesson |
| --- | --- | --- | --- |
| < 900 | Polled `GET /v1/company/state` in a loop | ~$118k DSN fees | Only 1 free pull per 32 ticks. Use the WS stream, `whoami`, compact telemetry (2 free / 16 ticks). |
| ~880 | First refuel asked 522 t | a retry | Tank cap is 520 t: `lox 414 / lch4 90.2 / lh2 15.7`. |
| ~890 | First lifter reached orbit, then cooked | ~$290k | No site program bound = thermal death. Bind a site program to every off-Earth assembly before launch. |
| 942 / 1024 | compute-sat-1 deployed at `leo_return`, earning ~$1.6k/tick | +$230k revenue total | Compute works when healthy. |
| ~951 | Server restart rolled state back ~15 ticks | a redeploy | After a new `stream_epoch`, re-check every deploy/bind actually stuck. |
| 1100-1300 | Satellite health fell ~0.01 per 5 ticks under every site program (v1..v1d) | 4 stand runs $3k | Our stand tests (cme_storm, high_heat) never covered `kessler_debris` / `orbital_conjunction`. v1c "passed" two stands by running duty 0 (a bug). |
| 1461 | Scrapped lifter-2 to get parts for a repair; repair refused | — | Off-Earth repair needs a co-located **fabricator** (or shipyard/rover) **plus** structural_parts **and** avionics. |
| 1523 | compute-sat-1 hit thermal runaway (419 K) → wreck | ~$170k asset | Below 5% health an asset can never be repaired. |
| 1522-1525 | Tender (fabricator) deployed 1 tick before the satellite wrecked; repair came too late | ~$420k | Repair capability must be in orbit **before** the asset that needs it. |
| 1573 | compute-sat-1 wreck **shattered**: +8.5 t debris at `leo_return` | — | Wrecks become debris and destroy their neighbours (Kessler). |
| 1585-1617 | Flew satellite #2 into the same orbit | ~$460k (saved as a kit) | **Check node debris/risk first.** I didn't. |
| 1636 | Tender shattered (40% health: too low to repack, no avionics to repair) | — | Repack (`repack_assembly`, needs health ≥ 50%) is the emergency exit; take it early. |
| 1630-1643 | Scrapped the spent lifters before they could shatter; repacked satellite #2 | — | Scrap spent lifters on arrival (they yield parts, and can't become debris). |
| ~1730 | All four LEO orbits at 100% collision risk (cascade from every team's wrecks) | — | LEO is closed. Clean: `meo_ring` 1.4%, `geo_ring` 5.8%, EML-2/EML-4/SEL-1 < 1%. Starter lifter cannot reach them. |
| 5191 | `build_assembly` for the two-transmitter beam kit (bp-39495) refused: "requires Vacuum Orbital Shipyard assembly ... off-Earth BOM 0.80 t refined_rare, 0.90 t zero_g_semiconductors" | $0 (refused before any charge), plus $6,000 of stands on a kit we cannot build | A registered blueprint and passing stands do not prove a kit can be built. `vacuum_only` is forced by solar area > 300 m² (two transmitters) or any electric/nuclear module (actions.md 120). Send the real `build_assembly` alone, before stands and before anything is bundled with it. One transmitter per satellite builds on Earth (7.8 t). |

## Rules (enforced by `scripts/preflight.py`)

1. **Destination**: `collision_risk_pct` ≤ 25% and `orbital_debris_t` ≤ 10 t, read live from `GET /v1/catalog`.
2. **Reachable**: plane change from Woomera (lat -30.96) ≤ 3°.
3. **Ascent**: flight program lints clean and reaches orbit in the local twin on 20 seeds (periapsis ≥ 145 km,
   e < 0.22, explicit SECO, max Q < 54 kPa). Paid flight-stand evidence is in `docs/qualification.json`.
4. **Site program**: lints clean and **survived the paid autonomy stand** in `kessler_debris`, `orbital_conjunction`,
   `cme_storm` and `high_heat` with health ≥ 0.95, 0 overheat ticks, and no known bug. Record every run in
   `docs/qualification.json`. (No current site program qualifies: that's 4 × $750 per program; ask Leo.)
5. **Repair first**: a healthy tender (fabricator) already at the destination, unless the kit *is* the tender.
6. **Cash**: at least $1.5M left after the spend.

## Rules for operating (not yet automated)

- Run `python3 scripts/fly.py repair` every few minutes; repack anything that drops toward 50%.
- Carry structural_parts **and avionics** as cargo on every launch (lifter has 1.5-2.3 t spare).
- Scrap the spent lifter on arrival.
- Never `weather_override`.
- Paid stand runs ($2,000 flight / $750 autonomy) only with Leo's OK.

## What would make money now

LEO is a debris field for everyone. The open orbits need a bigger vehicle (MEO/GEO/EML) — see `docs/SHIPYARD.md`
(T9289) for heavier-lifter designs, which must pass the same preflight. Until then: services (our listings and pad
tariff) earn without risk.
