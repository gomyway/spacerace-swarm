# Teammate playbook: launch and earn (team ancientscience, co-36906)

> **HOLD — do not spend (Leo, 2026-12-12).** `leo_return` became a Kessler debris field (46 t of debris,
> 100% collision risk): wrecks shatter and grind down everything at the node. compute-sat-1 and tender-1 were
> destroyed there; the spent lifters were scrapped before they could shatter. `fly.py build/launch/deploy` refuse to
> run until Leo lifts the hold. Every LEO node (`leo_return`, `leo_freeflyer`, `leo_equatorial`, `sso_polar`) is now at 100% risk;
> clean orbits are `meo_ring`, `geo_ring`, EML-2/EML-4 (need a bigger vehicle than the starter lifter). Any new asset must never be left to decay below 5% health (a wreck becomes
> debris). Check node risk first: `GET /v1/catalog` -> `nodes[].collision_risk_pct`, `orbital_debris_t`.
> Every launch must pass `python3 scripts/preflight.py` (fly.py runs it). Full story: **docs/LESSONS.md**.

Everything here was flown live on 2026-12-12. One script does it: `scripts/fly.py`.

## Setup (2 minutes, macOS or Linux)

```bash
git clone https://github.com/gomyway/spacerace-swarm && cd spacerace-swarm
python3 -m pip install -r requirements.txt
echo '<team token from Leo>' > ~/.spacerace_team_token && chmod 600 ~/.spacerace_team_token   # never commit it
python3 scripts/fly.py status      # free: cash, rank, our assets
```

## We share ONE company and ONE bank account

Pramod, Alan, Leo and the agents all spend the same cash. Before any paid step, **post in the team chat**:
"building `compute` tag `pr1` (~$455k)". Use your initials plus a number as `--tag` so labels never collide.

## Fly a compute satellite (~$455k, ~3 minutes)

```bash
python3 scripts/fly.py build  --kit compute --tag pr1   # lifter-pr1 + compute-kit-pr1 + fuel + 1.5 t spare parts
python3 scripts/fly.py launch --kit compute --tag pr1   # refuel, bind ascent + site programs, launch (holds through weather)
#   wait for "arrived at leo_return" (a few ticks; ~10-30 s)
python3 scripts/fly.py deploy --kit compute --tag pr1   # deploy kit, bind site program, repair anything at leo_return
```

`--kit tender` flies another repair tender (fabricator, ~$400k) the same way.

## Keep it alive (free): run this every few minutes

```bash
python3 scripts/fly.py repair     # tender-1 repairs every asset at leo_return below 97% for $0 (uses structural_parts)
```

Assets at `leo_return` lose health steadily (radiation latch-ups, debris, coolant leaks). At **5% health an
asset becomes a wreck and can never be repaired** (that's how compute-sat-1 was lost: thermal runaway at 419 K).
Repairs consume `structural_parts` at the node; every launch carries spare parts up as cargo for this reason.

## Rules that cost us money today (do not repeat)

| Lesson | Cost |
| --- | --- |
| Never call `GET /v1/company/state`: 1 free pull per 32 ticks, then DSN fees. Use `fly.py status`. | ~$118k |
| Every off-Earth assembly needs a site program bound **before** launch, or it overheats in orbit. | first lifter |
| Tank cap is 520 t: `lox 414 / lch4 90.2 / lh2 15.7`. 522 t is refused. | a retry |
| Never `weather_override`: wind shear + lightning risk RUD. The script holds and retries. | - |
| Test stands are paid ($2,000 flight, $750 autonomy). Ask Leo first; use the local twin. | $5.75k |
| A server restart can roll state back ~15 ticks: re-check that a deploy/bind really stuck. | a redeploy |

## Other ways we earn

- **Orbital compute**: each healthy compute satellite earns the clearing price × PFLOPs every tick.
- **Services** already listed: our ascent software ($12k licence), compute site FDIR ($8k), Woomera pad rideshare ($3.9k)
  (`GET /v1/p2p/listings`). Pad tariff at Woomera: $3,900 launch, $40 dish pass.
- **Score** = net economic value at match end: cash + 1.10 × healthy off-Earth infrastructure. Healthy assets in orbit
  are what lifts our rank, so keep everything repaired.

Questions: ask Leo, or read `docs/DESIGN.md`, `docs/PLAN.md`, `docs/qualification.md`.
