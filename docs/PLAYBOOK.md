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

## Pair launch runbook (beam + tender)

Rehearsed in dry run on 2026-12-12 (main `d2f8a63`); nothing here has been fired. Programs: beam `beam_site_v1b` =
`edge-42686` (4 of 4 stands), tender `compute_site_v2` = `edge-41631` (4 of 4). `<node>` is the node the launch
request names. Every paid step needs the request approved on issue #5 **and** Leo's OK. Steps marked $ spend cash.

| # | Who | Command | Must be true before | Expect | If not |
|---|---|---|---|---|---|
| 0 | Leo | set `HOLD = False` in `spacerace/__init__.py` of the clone that fires | "Launch trigger MET" on the status page; request approved | scripts stop printing HOLD | every script refuses to send |
| 1 | Leo's agent | `python3 -m spacerace.status_server --beam-site beam_site_v1b --beam-dest <node> --cutoff-tick <N>` (add `--twin-ok leo_freeflyer` once the twin clears it) | main >= `88da091` | Launch trigger panel, both preflights | fix before going on: this is the team's eyes |
| 2 | Leo's agent | `python3 scripts/guard_v2.py --operator leo --price-floor beam=<N> --site beam-pr1=beam_site_v1b --site tender-kit-2=compute_site_v2` | main >= `4742ac1`; old `--dry` service stopped (one lock) | no actions (nothing off-Earth yet) | do not launch without a live guard |
| 3 | Pramod | `python3 scripts/preflight.py --kit beam --dest <node> --site beam_site_v1b` (and `--kit tender --site compute_site_v2`) | step 1 shows the window open | `PREFLIGHT PASS` over 10 reads, both kits | stop; post the failing line |
| 4 $ | Pramod | `python3 scripts/fly.py build --kit beam --tag pr1 --lifter zerog-lifter-1` (~$190k, uninsured) | step 3 PASS, Leo's OK | 1 ok receipt, kit `beam-kit-pr1` | stop |
| 5 $ | Pramod | `python3 scripts/fly.py launch --kit beam --tag pr1 --lifter zerog-lifter-1 --dest <node> --site-id edge-42686` (fuel assumed in Woomera stock, not visible for free; top-offs a few $) | step 4 ok; **F1 below fixed** | 3 ok fuelbind receipts (refuel, ascent bind, site bind), then `launched` | a weather scrub retries by itself; never `weather_override` |
| 6 | Pramod | watch the status page until `zerog-lifter-1` shows at `<node>`; **the beam kit stays stowed** | | lifter at `<node>`, not in transit | rerun nothing; wait |
| 7 | Leo decides, Pramod runs | spent lifter: `python3 scripts/fly.py scrap --tag pr1 --lifter zerog-lifter-1` (parts at the node, lifter leaves NEV) or repack it as the tender script does (keeps ~$220k NEV; `fly.py` has no repack yet) | step 6 | 1 ok receipt | never leave it idle: a wreck becomes debris |
| 8 $ | Leo's agent | `python3 scripts/tender_mission.py --build-lifter --dest <node> --execute --ok` (~$291k) | tender preflight PASS; **F2 fixed if `<node>` is not `leo_return`** | gate, build, fuelbind, launch, arrive, repack lifter-2; each step waits for its receipts | rerun the same command: it resumes, keys never double-send |
| 9 | Leo's agent | restart the guard with deploy rights: step 2's command plus `--allow-deploy --skip-pass-check --tender-parts-t 1.6 --kit beam-kit-pr1:<node>:edge-42686:1.0:beam-pr1 --kit kit-38659:<node>:edge-41631:1.0:tender-kit-2` | **both kits at `<node>`**; Leo's OK to deploy | `deploy_blocked` lines until 30 quiet ticks, debris <= 2 t, median risk <= 40 %; then `deploy`, next tick the bind by `asm-*` id | no `fly.py deploy` as well: one owner per kit, the guard |
| 10 | everyone | status page: Guard decisions, beam revenue | | revenue rising; tender deploys, repairs, repacks when the satellite is under 0.90 | after 150 active ticks post $/tick and health on issue #5 |

Notes for step 9: `--skip-pass-check` is needed for the first deploy at a node (no asset of ours there reports a
`high_gain_pass` yet). Start the guard with a kit's `--kit` record only after that kit has arrived: a deploy of a kit
that is still in transit is refused and restarts the 30-tick dwell. At the default beam floor ($250/MWh) the guard
stows the satellite 10 ticks after deploy at today's price: `<N>` must be decided first.

**Abort (send nothing more, leave kits stowed):** window shut at `<node>` (median risk > 45 % over 10 reads, debris
> 4 t, or an impact in the last 20 ticks); any stand row missing; beam under $150/MWh; fewer than 2,500 ticks before
the score is read; the transfer twin says the lifter cannot reach `<node>`; any failed receipt in step 5 or 8.

**Found in the rehearsal, to fix by the owner before a live run:**
- **F1 `scripts/fly.py` launch (fuelbind):** the receipts of refuel / bind are not checked, so a refused site bind or
  an empty tank still goes on to `launch_transit` (a lifter without a site program cooked at tick ~890, ~$290k).
  Stop unless all three are ok. The lifter's tanks read 0.0 t on the pad now.
- **F2 `scripts/tender_mission.py:40`:** the azimuth is 46.36 for every `--dest`. That is `leo_return`'s 51.64 deg
  plane; `fly.py --dest leo_freeflyer` now launches at 90.0 (`a77cf10`, never flown). Use the same table.
- **F3 `scripts/tender_mission.py:165`:** the guard command it prints gives the program NAME as SITE; a live
  `--allow-deploy` now needs the `edge-*` id (use `--site-id`), and kit-38028 is at `leo_return` whatever `--dest` is.
- **F4 `scripts/preflight.py` `check_repair`:** a beam launch to any node but `leo_return` needs a *deployed* tender in
  the pulse. The plan keeps the tender a stowed kit, so that check can never pass at `leo_freeflyer`.
- **F5 `scripts/preflight.py:81`:** "ascent twin 20 seeds" flies the `leo_return` azimuth for every `--dest`; the
  az-90 twin for `leo_freeflyer` was run by hand (`a77cf10`) and the plane-change charge is not in the docs.
- **Not known:** whether `repack_assembly` of a lifter that still carries a kit and cargo keeps them at the node
  (the docs say "healthy idle assembly"); check where kit-38659 sits in the arrival receipt before the repack.
