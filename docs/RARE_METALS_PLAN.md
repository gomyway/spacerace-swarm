# Rare metals and zero-g exports: plan (Pramod, 2026-12-12 ~12:00 PT, tick ~1390)

Status: **proposal for team review. Nothing here has been run against the match server.**
All numbers are from the live `/v1/catalog`, `/v1/market/macro`, `/v1/rfps` and the docs at tick ~1385.

## 1. Why move off orbital compute

| Sector (`/v1/market/macro`) | World supply / demand | Clearing price |
|---|---|---|
| orbital_compute | 2.75x oversupplied | $222/PFLOP-tick (base $620, was $442 at noon) |
| beamed_energy | 0.27 | $409/MWh |
| **rare_metals** | **0 supply** | **$105,000/t PGMs, $92,000/t thorium, $58,500/t refined_rare** |
| **zero_g_manufacturing** | **0 supply** | **$241,800/t biopharma, $175,000/t ZBLAN, $137,700/t semiconductors** |

Each extra compute satellite now earns about half of what compute-sat-1 did. The two export sectors have no sellers.

## 2. Track A (do first): zero-g factory in LEO. No mining, no Moon.

Recipes need a `shipyard_core` in "undisturbed orbital microgravity" and a physical reentry to Earth to settle:

| Recipe | Inputs (per run) | Output | Earth value of output | Input cost at Earth mid |
|---|---|---|---|---|
| `zero_g_biopharma` | 0.25 refined_rare + 0.2 silicon + 0.8 water_ice | 0.45 t | ~$109k | ~$15k |
| `zblan_optical_fiber` | 0.45 refined_rare + 0.7 silicon | 0.6 t | ~$105k | ~$28k |
| `fabricate_zero_g_semiconductors` | 0.35 refined_rare + 0.9 silicon | 0.55 t | ~$76k | ~$22k |

All three inputs are sold on Earth (`spot_trade`), so nothing has to be mined.

- **Factory**: `frame_orbital` (3.0 t) + `shipyard_core` (4.2 t, 24 kW, fab_rate 1.0) + solar + battery + radiator, about 11-12 t packed. Fits one Starter Lifter (13.5 t). Target node `leo_freeflyer` ("LEO Clean Microgravity Zone", 560 km).
- **Feedstock**: one lifter carries ~12 t, about 9 biopharma runs (~4 t product, ~$1M at today's price) for ~$285k launch + ~$140k inputs.
- **Return**: capsule with `heatshield` and chutes (chutes land <= 14 t on Earth), `atmospheric_reentry` program. Alan's `gnc/reentry.py` already passes his local sim (touchdown 4.1 m/s). Then `spot_trade` with negative `delta_tonnes` at Earth.
- **Site program**: start from `programs/compute_site_v1e.py`; set `recipe`, keep bus 238-345 K, recipes are `vibration_sensitive`.

Open questions to settle before spending (cheap to check):
1. Does `shipyard_core` mount on `frame_orbital`, or does it need `frame_shipyard` (14 t, vacuum-only, too heavy for one lifter)? `design_parametric_vehicle` will accept or reject it for $0.
2. How does product get from the factory into the capsule (same node cargo transfer, or docking)? Read /docs/actions transfer actions.
3. What does "vibration_sensitive" penalise (other assemblies at the node, thrusting)?
4. fab_rate 1.0: runs per tick, or tonnes per tick?

## 3. Track B: rare metals (PGMs, thorium, refined rare earths)

Needs ore, so it needs a mine. The catalog hides deposits ("strictly zero deposits"), so we must scan first.

- **Where**: the Moon (~9 ticks away). Candidates: `highland_basin` (South Pole-Aitken), `mare_tranquillitatis`, `moon`, `shackleton_rim`, `malapert_ridge`. Metallic asteroids (`belt_psyche`, `nea_1986da`) are 1,000+ ticks each way: too far for today.
- **Scout** (~$300k): `frame_orbital` + `sensor_suite` + power to `llo_depot`; `scan_surface_swathe` over each site; `recon_geoscan` / `assay_discovery` packets land in `stream_packets` via `stream.py`. Rank by `pgms` and `rare_earths` grade.
- **Mine**: `extractor` (2.4 t/tick, 28 kW) + `processor` (64 kW). Recipes: `carbonyl_pgm_refining` (0.6 rare_earths + 2.4 regolith -> 0.28 t PGMs; **requires a PGM deposit**), `enrich_thorium_fuel` (2.0 + 1.5 -> 0.35 t thorium), `refine_rare_earths` (1.6 -> 0.48 t). Roughly $20-30k/tick per mine at today's prices.
- **Power**: lunar cycle is 82 ticks (41 dark). Use `nuclear_core` (320 kWe) or a near-permanently-lit polar site.
- **Getting it off the Moon**: `fire_mass_driver` throws <= 25 t per shot to an orbital catch node with no propellant; then the same reentry capsule as Track A.
- **Blocker**: ~15 t on the lunar surface is more than one Starter Lifter can deliver. Needs a bigger vehicle (`design_parametric_vehicle`) or two launches.

Track B shares the return capsule and the selling code with Track A, so Track A is the first step of Track B.

## 4. RFPs: we are leaving money unbid

`GET /v1/rfps` (free). Most RFPs closed with **zero bids**. Examples seen today:

| RFP | Payout ceiling | Ask | Bid deadline | Bids |
|---|---|---|---|---|
| `zero_g_semiconductor_return` | $920k | 6 t zero-g semis to Earth by tick 8880 | 640 (closed) | 0 |
| `earth_reentry_rare_sample` | $680k | 8 t refined_rare to Earth by 7440 | 380 (closed) | 0 |
| `psyche_pgm_return` | $1.25M | 10 t PGMs to Earth by 10000 | 1400 (closing now) | 0 |
| `metallic_nea_thorium_return` | $980k | 7 t thorium by 9560 | 1160 (closed) | 1, won at full ceiling |

New RFPs appear every few hundred ticks. A bid escrows a 10% bond (`submit_rfp_bid`, 35-100% of ceiling). Proposal: the strategist (PLAN item 5) polls `/v1/rfps` every tick and raises a `directives` row for any RFP we can physically fulfil; a sole bidder wins at 100% of the ceiling.

## 5. Proposed order of work

1. Answer the four open questions in section 2 from the docs and one $0 `design_parametric_vehicle` call (Pramod, now).
2. Blueprint + site program for the factory; twin/lint; one $750 autonomy stand run.
3. Port Alan's reentry controller to `programs/reentry_v1.py`; one $2,000 flight stand run.
4. Launch factory + first feedstock; first reentry and sale. Add the loop as a mission in `missions.py` / `daemon.py`.
5. RFP watcher in the strategist.
6. Lunar scout (Track B) once Track A is earning.

Budget for steps 1-4: about $1.0-1.2M (factory lifter ~$455k, feedstock lifter ~$425k, capsule, stand runs). Cash at tick 1385: ~$3.4M.
