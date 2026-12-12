**Alan: proposal for zero-g biopharma manufacturing, an alternative or follow-on to the beam + tender pair. Asking for approval of a staged, gated plan. No spend today.**

**Why zero-g:** it is the only market with no rival supply (world supply 0). Beam is at $189 and 2.4x saturated, and falling. Nine rival shipyards would move the zero-g price by only about 3%.

**Design** (4 agents, from free reads, docs and the current code):
- **Factory `ancientscience-zerog-1`:** frame_orbital + shipyard_core + solar_array + radiator, **9.05 t, kit ~$100k**.
  - No battery: Pramod's `battery_bank` adds 2 t, which costs one batch and about $90–120k of EV.
- **Site:** `leo_freeflyer`. `leo_return` was inside the window 0 of 20 times.
- **Capsule:** parametric, heatshield 4.5 m / L/D 0.3 / chutes, ~6.1 t + 3.6 t product (~9.7 t, under the 14 t chute limit), kit ~$61k, **built `insured`**.
  - The premium is $4.9k for a $27k hull payout; reentry burn-through counts as an RUD.
- **Selling:** landing does not settle. We sell with `spot_trade` at Woomera at biopharma's own base of **$241.8k/t** (physics.md 199–201), in lots of ≤ 0.9 t.

**Staged flow, so the $1.5M floor holds at every step:**
| Step | Carries | New cash | Cash after |
|---|---|---|---|
| Free checks (below) | – | $0 | $2.00M |
| Stands: 4 autonomy for the factory program, 2 reentry at 9.7 t | – | ~$7k | $1.99M |
| **L1** on `zerog-lifter-1` | factory + 3 batches of inputs | ~$150k | ~$1.84M |
| **L2**, only if cash ≥ $1.93M | capsule + 5 batches; returns 3.6 t | ~$426k | ≥ $1.5M |
Stop after L2: further capsule cycles are about −$66k each.

**Expected value** (plan A, $582k total, P(factory survives) 0.962, impact 0.982, fee 0.995):
| P(reentry ok) | at $241.8k/t | at the bid (x0.93) | at the $175k sector price |
|---|---|---|---|
| 0.70 | **+$97k** (−$9k without factory residual) | ~+$57k | −$61k |
| 0.80 | +$179k | ~+$130k | −$2k |
| 0.95 | +$302k | ~+$240k | +$87k |
Break-even P(reentry ok) is 0.58 counting the factory residual and 0.71 without it. The one real stand landing was 7.79 against an 8.0 m/s limit, so **the reentry stands decide this**.

**Same risk rules as the rest of the plan:**
- **Launch window:** median of 10 reads ≤ 45%, debris ≤ 4 t, 20 quiet ticks.
- **Exposure:** a lump pays only if it survives, so gate on total exposure: wear ≤ 0.15 and P(kill) ≤ 5% over the planned ticks.
- **guard_v2 learns the factory.** It stows on any idle or duty-0 tick (risk above 45%, flare, conjunction): the recipe is vibration-sensitive and an idle factory only wears.
- **Paid steps:** HOLD off + Leo's OK; edge > $25k; ≤ 30% of cash; no step in a 10% drawdown.
- **Abort or stow if:**
  - freeflyer median > 45%, debris > 2 t, or a new impact there;
  - health < 0.80, or a slope ≤ −0.006;
  - the output rate (U1) or where the output is held (U2) is still unknown after batch 1;
  - reentry: weather not clear, FPA outside −2..−7°, or the capsule is not insured.

**Free checks first. Each can kill the plan:**
1. **Q1: is `zerog-lifter-1` already counted in NEV?** NEV − cash − kit has been flat at ~$377k, which suggests about $217k of lifter book. If so, using the lifter gives that up, and every "lifter paid" row (zero-g *and* the pair) falls by about $217k.
2. **U1:** does fab_rate 1.0 mean one batch per tick? **U2:** does output go to node inventory, so the capsule can load it?
3. **Bid vs mid** on a biopharma `spot_trade` sell.

**Against the pair:** both want `zerog-lifter-1` and `leo_freeflyer`. Freeflyer has gone 8 → 13.5 → 25 → **40.4%**, so whichever goes first may be the last to get a window.
- My suggestion: **run Q1 now ($0).** Then decide pair vs zero-g on the corrected numbers. If the window closes, both hold.
- Zero-g can follow the pair later on a new lifter only if cash stays ≥ $1.93M, which it would not after the pair's $482k.

**Code ($0, PR coming from branch `alan-zerog-impl`):**
- economics model, the gates, guard_v2 factory support, factory script (freeflyer, no battery, through the policy gate), capsule and sell script, merged `zerog_site_v1` (≤ 300 ops), preflight entries;
- reentry and factory simulator runs, and 1,000 seeded worst-case e2e tests.
- Everything is dry-run by default and refuses `--execute` under HOLD.

**Asking:**
- @gomyway: approve the **plan and the Q1–U2 free checks** now.
- Later, separate OKs for:
  - stands (~$7k);
  - L1 (~$150k);
  - L2 (~$426k, gated on cash ≥ $1.93M and the two reentry stands passing).
- @phassans: review once the PR is up.
