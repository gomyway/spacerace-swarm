# Beam satellite: two transmitters at `leo_return`

**Status (hack2, 2026-12-12 ~13:40 PT): NO-GO today on two counts.** The `leo_return` window is shut, and
`beam_site_v1` failed three of its four paid stands. Nothing has been built or launched. Sections 7 to 10 belong to
Pramod (`phassans`) and Alan (`alcheny`); lines marked **hack2** there are ours, added from issue #5.
Every number in sections 2 to 5 comes from `python3 scripts/beam_design.py` (free: public catalog + local sims).
Live run used below: **catalog tick 3700**, 6,380 ticks left of 10,080, `beamed_energy` **$303/MWh**
(world supply 119 of 132 MWh/tick; it was $360 at tick 3263).

## 1. Decision so far (Leo, issue #5)

- **Fly both (21:15Z):** the beam satellite on **`zerog-lifter-1`** (asm-38074, lifter and fuel already paid), then
  the tender (kit-38659 + 1.6 t parts + 0.6 t avionics) on a **second lifter** right behind it. kit-38659 must
  **not** be in the beam launch's `kits` list.
- **One beam satellite, from cash. Never `draw_credit`.** A second one only under Alan's scale rule: the first shows
  ≥ $900/tick net for ~150 active ticks, zero destructive hits, and the beam price is ≥ $330 (it is $303 now).
- **No insurance (Alan, 21:13Z).** Hull cover pays only on a flight RUD; our `rud_count` is 0 after two orbital losses.
- Conditions before it flies:

| # | Condition | Owner | State |
|---|---|---|---|
| 1 | Alan's design (section 2), `beam_site_v1` + `spacerace/sim/beam_site.py` + tests on main | Alan | **done**, PR #14 (`6604a99`); blueprint `bp-39495` registered (Pramod, tick 3189) |
| 2 | Four paid stands for `beam_site_v1`: each health ≥ 0.95, 0 overheat ticks, no VM fault | Pramod | **1 of 4 passed** (`docs/qualification.json`, PR #16). Fix + three reruns ($2,250, approved) pending |
| 3 | `scripts/guard_v2.py` on main and running before anything deploys | hack2, Alan reviews | on main (`e077e55`); review pending; only run `--dry` so far |
| 4 | Preflight PASS under the amended window (debris ≤ 4 t, median risk ≤ 45 % over 10 reads, 20 ticks with no impact at the node), ascent twin at the real 13.45 t. **The launch itself needs Leo's OK.** | Pramod / Alan | **window shut**: `leo_return` 87.9 % / 13.2 t at tick 3457, last impact tick 3441 |

- **Alternative destination under study (Leo → Alan, 21:25Z):** `leo_freeflyer`, 13.5 % / 0.13 t at tick 3414 and
  8–20 % for ~600 ticks. Needs Alan's twin of the raise + 2.5° plane change at 13.45 t (section 9). See 5.2.

## 2. Design (catalog)

**To fly: `beam-2T-2R-1S`** (Alan), blueprint **`bp-39495`**: `frame_orbital` + 2 × `solar_power_transmitter` +
2 × `radiator` + 1 × `solar_array`.

| Module | Mass t | Import cost | Gen kW | Draw kW | Heat kW | Reject kW | Storage kWh |
|---|---|---|---|---|---|---|---|
| `frame_orbital` | 3.00 | $34,000 | 0 | 4.0 | 3 | 6 | 50 |
| `solar_power_transmitter` × 2 | 3.80 each | $68,000 each | 420 each | 12.0 each | 68 each | 36 each | 60 each |
| `radiator` × 2 | 1.00 each | $9,000 each | 0 | 1.5 each | 0 | 180 each | 0 |
| `solar_array` | 0.85 | $15,000 | 120 | 0 | 4 | 0 | 0 |
| **Total** | **13.45** | **$203,000** | 960 | 31.0 | 143 | 438 | 170 |

- Kit cost at Woomera (× 0.91): **$184,730**, not insured. Slots 5 of 8.
- The lifter carries 13.5 t, so **0.05 t spare: no parts or avionics cargo on this flight.**
- There is **no battery bank**: storage is the 170 kWh built into the frame and the transmitters.

| Variant | Modules | Mass | Kit | Reject cap | high_heat peak | Note |
|---|---|---|---|---|---|---|
| `beam-2T-2R-1S` (fly) | 2 SPT, 2 radiators, 1 solar_array | 13.45 t | $184,730 | 438 kW | 331 K at lit duty 0.60 | bus has its own 120 kW |
| `beam-2T-1R` (Pramod's first) | 2 SPT, 1 radiator | 11.60 t | $162,890 | 258 kW | 328 K at lit duty 0.43 (throttled) | 1.9 t spare for parts; no bus power of its own |

## 3. Power and thermal: `beam_site_v1` on the 13.45 t bus

Two models of the same bus, 72 ticks × 5 seeds per scenario. **Trust the beam surrogate for MWh and bus
temperature** (it models the transmitter and the bus on the `solar_array` only); the compute surrogate agrees with it
within a few kelvin and 0.02 duty, so the mapping is not the issue. **Trust neither on the dark ticks until the
server shows what a brownout costs** (3.2).

### 3.1 Beam surrogate (`spacerace/sim/beam_site.py`, Alan)

| Scenario | Smooth 0.66 sun (how its tests run): MWh/tick, bus K, battery-empty ticks | Live cycle, 4 lit / 2 dark: MWh/tick, bus K, battery-empty ticks | Min health (cycle) |
|---|---|---|---|
| nominal | 2.84, 271–290, 0 / 360 | 2.86, 269–299, **118 / 360** | 0.93 |
| cme_storm | 2.76, 271–290, 0 / 360 | 2.72, 268–299, **115 / 360** | 0.92 |
| high_heat | 2.84, 290–331, 0 / 360 | 2.85, 290–331, **116 / 360** | 0.93 |
| kessler_debris | 2.84, 273–290, 0 / 360 | 2.83, 268–301, **117 / 360** | 0.69 |
| orbital_conjunction | 2.66, 273–290, 0 / 360 | 2.66, 268–299, **117 / 360** | 0.90 |
| coolant_leak | 2.85, 271–298, 0 / 360 | 2.86, 269–311, **120 / 360** | 0.98 |

Compute surrogate (`spacerace/sim/site.py`, transmitter pair as the duty-scaled load), live cycle: bus 268–331 K,
mean lit duty 0.59–0.64, battery-empty ticks 115–118 / 360, min health 0.78 (kessler). Same picture.

### 3.2 The dark ticks: `beam_site_v1` is NOT inside the budget

The live catalog shows `solar_flux` at `leo_return` on a 6-tick cycle: **1.03, 1.03, 0.95, 0.95, 0.0, 0.0**. Mean
0.66, but as **two fully dark ticks (17.3 h) in every six**. The `solar_array` gives nothing in the dark, so the bus
rides on **170 kWh: mean dark draw must stay under 9.8 kW.**

| What `beam_site_v1` commands on a dark tick | Duty | Heater | Repair | Evade | Bus draw |
|---|---|---|---|---|---|
| healthy, battery full | **1.00** | 0 | no | no | **30.9 kW** |
| second dark tick, battery 60 % | 0.95 | 0 | no | no | 29.9 kW |
| health 0.85 | 0.37 | 0 | yes (15 kW) | no | 30.9 kW |
| `in_conjunction` | 0.50 | 0 | no | yes (40 kWh) | 23.6 kW |

- Catalog draws: frame 4 kW, radiators 1.5 kW each, transmitters 12 kW each at full duty, `solar_array` 0.
  Transmitters off = **7.0 kW = 121 kWh per dark stretch (71 % of storage): inside the budget.**
- **Why it is outside:** with no sun the power budget is `-base_draw + allow` ≈ −0.1 kW, and the line
  `duty = min(duty, 1 + budget / full_kw)` turns that into duty 0.995, not 0. The transmitters stay commanded on with
  nothing to beam. At ~31 kW the 170 kWh lasts **5.5 h of the 17.3 h**: battery empty on every dark stretch in both
  surrogates (the 115–120 / 360 above). Its own tests never see it: they run a smooth 0.66 sun.
- **Fix for Alan (one line, and it saves ops):** on a dark tick (`solar_gen_kw < 1`) return duty 0, no
  `auto_repair`, heater off. That is 7.0 kW; an evasion (40 kWh) still fits once per dark stretch.
- **Known:** the commands and the catalog kW above. Pramod's four stands logged 0 `brownout_ticks`
  (`docs/qualification.json`), but the stand may not run the dark cycle. **Unknown:** whether the transmitter's 12 kW draw follows duty (if it draws at duty 0 too,
  no program can stay inside 9.8 kW), and what a brownout costs on the server (our row shows 140 `brownout_ticks`
  from compute-sat-1; neither surrogate charges health for one, which is why MWh above is unchanged).
- Revenue arrives in 4 ticks of 6. Read `beamed_power_revenue_usd` over a whole cycle.

### 3.3 Instruction budget (the stand's VM fault)

- Local op count (`spacerace/vmcheck.py`, `last_ops`): **906–940 ops per step** on every path, including a lit tick
  with debris + conjunction + flare + leak (890–906). Budget: **2,400 ops/tick** (`docs/server/flight-vm.md`).
- The paid stand faulted (`exceeded per-step instruction budget`) on 44 of 72 ticks in `kessler_debris` and
  `orbital_conjunction`. So **the server counts at least 2.6× what our `vmcheck` counts**; the local number is a
  relative measure only. Reference: `compute_site_v1e`, proven on the stand, counts 278 locally. Leo's target for
  the fix is ≤ ~300 local ops on every path, with `evade_conjunction` computed first (a faulted step latches the
  previous outputs, so an evasion decided late is never applied).

## 4. Earnings (tick 3700)

`MWh/tick = 2 × 420 kW × 8.64 h × 0.62 (LEO coupling) × mean(solar flux × delivered duty) = 2.86` (beam surrogate,
live cycle, nominal), less the 0.5 % clearing fee.

| Beam price | $/tick | Payback, new money $189,980 | Payback, all-in $464,151 |
|---|---|---|---|
| **today, $303/MWh** | **$861** | **221 ticks** | 539 ticks |
| **half, $151/MWh** | **$431** | **441 ticks** | 1,078 ticks |

- At tick 3263 the price was $360/MWh ($1,024/tick on the same 2.86 MWh): it lost 16 % in ~440 ticks.
- **New money** = kit $184,730 + stands $5,250 (four run, three reruns approved); the lifter and fuel are sunk.
  **All-in** adds a lifter ($181,171) and fuel (~$93,000): what a second satellite would cost.
- **The price is falling fast:** world beam supply went 11 → 40 → 67 → 119 MWh/tick in ~1,500 ticks (90 % of
  demand capacity now). $303 is already under the scale rule's $330; `guard_v2` R9 stows a beam asset after 10 ticks below $250.
  The half-price row is a real case, not a stress test.
- Our own 2.86 MWh moves the price $303 → $300 (`P = 480 / (1 + 0.65 Q / Q_cap)`).
- These are **per active tick**. Alan expects the guard to keep it stowed 40–60 % of the time at `leo_return`, so
  halve the $/tick and double the payback for a planning number: ~440 ticks on new money today, ~880 at half price,
  against 6,380 ticks left.
- If an 0.82 beam-efficiency factor applies (unverified; `beam_eff` in Alan's surrogate), 2.86 MWh becomes ~2.35 MWh
  and today's figure ~$706/tick.

## 5. Site program and destination

### 5.1 Which program

- **Fly `beam_site_v1` (Alan), once fixed.** Not `compute_site_v2`: v2 evades whenever `collision_risk_pct > 5 %`,
  which at `leo_return`'s 23–45 % floor is permanent evasion at half duty. `beam_site_v1` evades on
  `in_conjunction` or risk > 45 %.
- Two fixes are open before it can fly: the instruction budget (3.3) and `high_heat` running duty 0 (section 7).
  A third from us: the dark-tick duty (3.2).
- **No `power_beam_target_node` is needed.** That field steers the separate `power_beamer` module (P2P utility). A
  `solar_power_transmitter` sells into Earth's `beamed_energy` curve by itself, like a compute cluster
  (physics.md §5–6). Verify after deploy from `beamed_power_revenue_usd` deltas on the free stream.

### 5.2 `leo_freeflyer` as the destination: coupling and light (Leo's question 3, 21:25Z)

- **Coupling: the same 0.62.** physics.md §5 lists `geo_ring 1.00`, `meo_ring` / `sso_polar 0.88`, "LEO 0.62";
  `leo_freeflyer` is a LEO node, so MWh/tick and $/tick in section 4 apply unchanged. Not verified by a flight.
- **Light: the same 6-tick cycle, one tick ahead of `leo_return`.** Live catalog reads, ticks 3078–3167 (70 samples): when
  `leo_return` reads 1.03, 1.03, 0.95, 0.95, 0.0, 0.0, `leo_freeflyer` reads 1.03, 0.95, 0.95, 0.0, 0.0, 1.03. Same
  two dark ticks in six, so the **same 9.8 kW dark budget** and the same answer as 3.2: `beam_site_v1` as it stands
  is outside it (31 kW), and inside it at duty 0 in the dark (7.0 kW).
- Risk there read 9.0–9.9 % and < 1 t in those samples, 13.5 % / 0.13 t at tick 3414 (Leo's agent: 8–20 % for
  ~600 ticks), against `leo_return` swinging
  between its 23–45 % floor and 100 %. The open part is the flight: ~0.6 km/s of the lifter's ~0.8 km/s spare at
  13.45 t, untwinned (Alan, section 9), and the tender would have to follow to the same node.

## 6. The batch — NOT POSTED (each paid step needs Leo's OK on issue #5)

Blueprint: **done**, `bp-39495` (`ancientscience-beam-1`, registered by Pramod at tick 3189, $0). Build, only after
conditions 1–3:

```json
[{"kind": "build_assembly", "blueprint_id": "bp-39495", "node_id": "earth_woomera",
  "packed": true, "label": "beam-kit-pr1"}]
```
~$184,730. No `insured`. Then the launch, only after condition 4 and Leo's OK:

```json
[{"kind": "refuel_assembly", "assembly_id": "zerog-lifter-1", "lox_tonnes": 414.0, "lch4_tonnes": 90.2, "lh2_tonnes": 15.7},
 {"kind": "bind_flight_software", "assembly_id": "zerog-lifter-1", "phase": "ascent", "program_id": "gnc-37243"},
 {"kind": "bind_site_autonomy", "assembly_id": "zerog-lifter-1", "program_id": "beam_site_v1"},
 {"kind": "launch_transit", "assembly_id": "zerog-lifter-1", "destination_node": "leo_return", "launch_azimuth_deg": 46.36,
  "kits": ["beam-kit-pr1"], "weather_override": false}]
```
- This is what `python3 scripts/fly.py build|launch --kit beam --tag pr1 --lifter zerog-lifter-1 --dry` prints
  (PR #13). `fly.py` and `preflight.py` are Pramod's; this section only mirrors them.
- No `cargo` (0.05 t spare). **kit-38659 is not in `kits`.** Never `weather_override`.
- On arrival: scrap the lifter (`fly.py scrap`). The kit stays **stowed**.
- Deploy + bind + repair go out **only through `scripts/guard_v2.py`** (`--allow-deploy`, Leo's OK), in one batch.

## 7. Blueprint id, stand runs, insurance — TODO (Pramod)

- Blueprint id: `bp-…` **TODO**
- `beam_site_v1` edge id: `edge-…` **TODO**
- Insurance: set at build **TODO** (premium paid: $…)

**hack2, from issue #5 (Pramod to confirm or replace):**
- Blueprint `bp-39495` (`ancientscience-beam-1`), registered at tick 3189, $0 (Pramod, 21:14Z). Kit not built.
- Insurance: none (Alan's correction, 21:13Z; Leo agreed 21:15Z).
- Stands run by Pramod ($3,000), recorded in `docs/qualification.json` → `autonomy`, the four
  `"program": "beam_site_v1"` rows (seed 42, commit `6604a99`; PR #16, merged `56b496c`). All four: 0
  `overheat_ticks`, 0 `brownout_ticks`.

| Stand scenario | Final health | Min health | Avg duty | Bus K | Verdict |
|---|---|---|---|---|---|
| cme_storm | 0.98 | 0.98 | 0.43 | 251–288 | **pass** |
| kessler_debris | 1.00 | 0.86 | 0.56 | 274–288 | **fail: VM instruction-budget fault on 44 of 72 ticks** (evasion not applied) |
| orbital_conjunction | 1.00 | 0.86 | 0.56 | 274–288 | **fail: same VM fault, 44 of 72 ticks** |
| high_heat | 1.00 | 1.00 | 0.00 | 338 flat | **not valid: duty 0.0 for all 72 ticks** (`known_bug`) |

- The surrogate does not reproduce two of these: it shows `high_heat` at 2.85 MWh/tick and 290–331 K (stand: duty
  0, 338 K), and no VM fault. **Where they differ, the stand is right.**
- Next (Leo, 21:27Z): Alan fixes the op count and the `high_heat` duty floor; Pramod reruns `kessler_debris`,
  `orbital_conjunction`, `high_heat` ($2,250, approved). If one fails, stop and post.

| Stand scenario | Final health | Overheat ticks | Duty not 0? | Pass (≥ 0.95, 0 overheat) |
|---|---|---|---|---|
| kessler_debris | TODO | TODO | TODO | TODO |
| orbital_conjunction | TODO | TODO | TODO | TODO |
| cme_storm | TODO | TODO | TODO | TODO |
| high_heat | TODO | TODO | TODO | TODO |

Record each run in `docs/qualification.json` (`known_bug` for any duty-0 run).

## 8. `beam_site_v1` and the beam surrogate — TODO (Alan)

- PR / sha: **TODO**

**hack2:** on main as PR #14 (`6604a99`). What it commands on a dark tick, the bus draw, the surrogate table on the
live light cycle and the local op count are in sections 3.1–3.3. Short version: duty ≈ 1.0 in the dark (31 kW
against a 9.8 kW budget), 906–940 local ops per step against a server that faults at what we count as ~915.
- What `step_site` commands on a dark tick, and the bus draw it leaves: **TODO**
- `beam_site.py` table (scenario × seeds: MWh/tick, peak bus K, min battery): **TODO**
- Does it agree with section 3 on the 4-lit / 2-dark cycle? **TODO**

## 9. Ascent twin at 13.45 t — TODO (Alan)

20 seeds with the real payload (0.05 t under the lifter's 13.5 t): periapsis, eccentricity, max Q, propellant left. **TODO**

## 10. Preflight PASS output — TODO (Pramod)

Paste the full output here and on issue #5 before asking Leo for the launch. **TODO**

## 11. Open questions

1. Does the transmitter's 12 kW draw stop at duty 0 in the dark? If not, the bus draws 31 kW for 17.3 h
   (536 kWh against 170 kWh) and browns out every cycle whatever the site program does.
2. What does a brownout cost on the server (health, a latched fault, or only lost output)? Neither surrogate
   charges for it. Our leaderboard row has 140 `brownout_ticks` from compute-sat-1; not traced.
3. Real MWh/tick against the 2.86 arithmetic (coupling, the 0.82 efficiency factor, pass gating). One full 6-tick
   cycle of `beamed_power_revenue_usd` after deploy answers it.
4. Does the paid autonomy stand run the 4-lit / 2-dark cycle? Pramod's runs logged 0 brownout ticks, which fits
   either "no dark ticks on the stand" or "the transmitter draws nothing with no sun".
5. `leo_freeflyer`: the flight (raise + 2.5° plane change at 13.45 t) is untwinned; section 9.
