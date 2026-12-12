# Return to Earth (atmospheric_reentry)

Status: optional. The compute-sat revenue mission (PLAN.md) never comes home, so return is not in
the DESIGN.md mission flow or on the PLAN critical path. These files are here so that a return or
decommission does not fly unguided if one is ever needed.

| File | What |
|---|---|
| `programs/reentry_v1.py` | Flight program, ported unchanged from spacerace-swarm `gnc/reentry.py` (2281 B; vmcheck and vm_lint clean) |
| `spacerace/sim/reentry.py` | Local white-box sim. `ENTRY_FPA_DEG = -4.0` |
| `tests/test_reentry.py` | `PYTHONPATH=. python3 tests/test_reentry.py -v` (about 21 s; not part of check.py) |

The program reads everything from telemetry: chute_max_mass_t, max_thrust_kn, stage_fuel_t,
min_throttle and max_touchdown_speed_ms. One file therefore flies chute-only, retro-only and
chute+retro capsules. During entry it banks to hold a sink-rate reference, which prevents skip-out.
When the g-load or heat flux is too high it forces lift-up. Near the ground it fires the retro along
a braking curve, and only when coasting would overshoot that curve.

## entry_fpa_deg: use -4.0

For the 20.4 t capsule at 1.03 v_circ the measured corridor is -1.5 to -8.0 deg. At -9 deg the run
fails with rud_g_load. The test asserts the range -2 to -7 deg at speeds 0.98, 1.03 and 1.05 v_circ
and masses 2, 8, 14 and 20 t. -4.0 sits in the middle of the corridor in both sims. Too shallow
skips out: at -1.5 deg and 1.05 v_circ the result is skip_out.

## Capsule: 20.4 t, chutes plus 2.5 t of retro fuel

The capsule mass is 12 cargo + frame_orbital 3.0 + heatshield 1.2 (4.5 m, L/D 0.3) + thruster 1.4
(480 kN) + ablator 0.3 + fuel 2.5 = 20.4 t.

- The mass is above the 14 t limit for "parachutes alone", so the capsule must carry a retro as
  well as chutes (physics.md 4.3).
- ALAN's design carried 0.8 t of fuel (18.7 t total). That lands 50/50 with chutes, but 0/50 with
  `has_chutes=False` in both sims (hard landing at about 38-42 m/s). With 0.8 t the capsule
  depends entirely on the chute model, and that model is a guess.
- With 2.5 t of fuel the capsule lands without chutes in both sims. Measured at -4.0 deg:

| Sim | Chutes | Result | Max g | Max touchdown | Min fuel left |
|---|---|---|---|---|---|
| sim | yes | 200/200 | 4.95 | 4.15 m/s | 2.24 t |
| sim | no | 200/200 | 4.86 | 4.30 m/s | 1.05 t |
| sim_ref (kerolox, eps 8) | no | 30/30 | | | 0.70 t |

  Worst ablator use was 0.08 t of the 0.3 t carried.
- On sim_ref, with chutes off, 1.5 t of fuel fails 0/50 and 2.0 t leaves only 0.26 t. 2.5 t is the
  smallest of the values tested that leaves a real margin.

## Unverified (no paid or real reentry has been flown)

- Chute model: auto-deploy below 10 km and 250 m/s, CdA sized so that 14 t sinks at 7.5 m/s, and
  4 g reefing. All of it is a guess, and no command key exists for it. The 2.5 t of fuel is there
  to cover this guess.
- The entry interface altitude (120 km in sim, 110 km in sim_ref) and the assumption that
  entry_speed is inertial are also guesses.
- Getting the capsule home at all needs repack_assembly, a capsule blueprint, rendezvous and a
  deorbit burn. None of these is built or tested here. The 20.4 t figure is a mass budget only,
  and no design_parametric_vehicle has been checked against the catalog.
