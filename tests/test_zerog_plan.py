from spacerace.zerog_plan import PLAN_A, DEFAULTS, cost_stack, ev, breakeven_p_ok, staging, ev_grid


def near(a, b, tol):
    assert abs(a - b) <= tol, (a, b)


# plan A cells
c = cost_stack(PLAN_A)
near(c["L1"], 155_000, 1_000)
near(c["L2"], 426_000, 1_000)
near(c["total"], 582_000, 2_000)
e = ev(PLAN_A)
near(e["ev_with_residual"], 97_000, 5_000)
near(e["ev_without_residual"], -9_000, 5_000)
b = breakeven_p_ok(PLAN_A)
near(b["with_residual"], 0.58, 0.01)
near(b["without_residual"], 0.71, 0.01)

# defaults add the capsule insurance premium
near(cost_stack()["premium"], 4_904, 1)
assert ev()["ev_with_residual"] < e["ev_with_residual"]

# lifter book value is a straight subtraction
near(ev(dict(PLAN_A, lifter_book_usd=217_000))["ev_with_residual"], e["ev_with_residual"] - 217_000, 1)

# staging: L1 now, L2 only at cash >= floor + L2 cost (~1.93M)
s = staging(1.998e6, params=PLAN_A)
assert s["L1"]["fundable"] and s["L2"]["fundable"]
s = staging(1.90e6, params=PLAN_A)
assert s["L1"]["fundable"] and not s["L2"]["fundable"]
edge = 1.5e6 + cost_stack(PLAN_A)["L2"]
assert staging(edge, params=PLAN_A)["L2"]["fundable"]
assert not staging(edge - 1, params=PLAN_A)["L2"]["fundable"]
assert not staging(1.6e6)["L1"]["fundable"]           # 1.6M - 155k < floor
assert not any(v["fundable"] for v in staging(1.998e6, nev_drawdown=0.10).values())
assert staging(1.998e6, nev_drawdown=0.0)["L1"]["fundable"]  # 0 drawdown is real, not None
assert not staging(None)["L1"]["fundable"]
# 30% rule: tiny floor, cost > 30% of cash
r = staging(400_000, floor=0)["L1"]
assert not r["fundable"] and "30%" in r["reason"], r

# grid monotone in p_ok and price
g = ev_grid(PLAN_A)
pos, prs = (0.6, 0.7, 0.8, 0.95), (175_000.0, 241_800.0)
for pr in prs:
    vals = [g[(po, pr)]["ev_with_residual"] for po in pos]
    assert vals == sorted(vals) and len(set(vals)) == 4
for po in pos:
    assert g[(po, 175_000.0)]["ev_with_residual"] < g[(po, 241_800.0)]["ev_with_residual"]
near(g[(0.7, 241_800.0)]["ev_with_residual"], 97_000, 5_000)
# costs monotone in batches
assert cost_stack(dict(DEFAULTS, l2_batches=6))["L2"] > cost_stack()["L2"]

print("test_zerog_plan: OK")
