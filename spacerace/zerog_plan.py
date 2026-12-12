"""Zero-g biopharma plan A economics. Pure functions, no I/O, no network.

Defaults from shared facts (tick ~4100). All $ figures est. unless noted.
Run `python3 -m spacerace.zerog_plan` to print the cost stack, staging and EV grid.
"""

DEFAULTS = {
    "factory_kit_usd": 100_100.0,   # frame_orbital+shipyard_core+solar+radiator, est.
    "capsule_kit_usd": 61_300.0,    # heatshield capsule + deorbit stage, est.
    "insurance_frac": 0.08,         # build premium on capsule kit; plan A's $582k omitted it (~$4.9k)
    "l2_lifter_fuel_usd": 284_600.0,  # new lifter + fuel for L2, est.
    "batch_inputs_usd": 16_090.0,   # 1.25 t at Woomera ask
    "l1_batches": 3,
    "l2_batches": 5,
    "stands_usd": 6_630.0,          # L1 test stands, est. (fills L1 to ~$155k)
    "tonnes": 3.6,                  # returned product
    "price": 241_800.0,             # own base $/t (physics.md:199-201)
    "bid_mult": 1.0,                # sell may fill ~0.93x bid, est.; 1.0 reproduces plan A
    "impact": 0.982,                # P/(1+0.65 Q/Qcap) at Q=3.6, Qcap 126.9 -> ~0.982
    "fee": 0.005,
    "p_survive": 0.962,             # factory survives its run, est.
    "p_ok": 0.70,                   # reentry ok
    "residual_usd": 106_000.0,      # factory residual at 1.10x, est.
    "lifter_book_usd": 0.0,         # Q1: book value forfeited by using zerog-lifter-1 (~217k if in NEV)
}

# Plan A as written ($582k cash): no insurance premium.
PLAN_A = dict(DEFAULTS, insurance_frac=0.0)


def _p(params):
    return dict(DEFAULTS, **(params or {}))


def cost_stack(params=None):
    p = _p(params)
    l1 = p["factory_kit_usd"] + p["l1_batches"] * p["batch_inputs_usd"] + p["stands_usd"]
    premium = p["insurance_frac"] * p["capsule_kit_usd"]
    l2 = (p["l2_lifter_fuel_usd"] + p["capsule_kit_usd"] + premium
          + p["l2_batches"] * p["batch_inputs_usd"])
    return {"L1": l1, "L2": l2, "premium": premium, "total": l1 + l2}


def revenue(tonnes, price, bid_mult=1.0, impact=0.982, fee=0.005, p_survive=0.962, p_ok=0.70):
    return tonnes * price * bid_mult * impact * (1.0 - fee) * p_survive * p_ok


def _rev(p, p_ok=None):
    return revenue(p["tonnes"], p["price"], p["bid_mult"], p["impact"], p["fee"],
                   p["p_survive"], p["p_ok"] if p_ok is None else p_ok)


def ev(params=None):
    p = _p(params)
    cash = cost_stack(p)["total"]
    rev = _rev(p)
    without = rev - cash - p["lifter_book_usd"]
    return {"cash": cash, "revenue": rev, "residual": p["residual_usd"],
            "ev_without_residual": without, "ev_with_residual": without + p["residual_usd"]}


def breakeven_p_ok(params=None):
    """(with residual, without residual) p_ok where EV = 0. Linear in p_ok."""
    p = _p(params)
    per_unit = _rev(p, p_ok=1.0)
    need = cost_stack(p)["total"] + p["lifter_book_usd"]
    return {"with_residual": (need - p["residual_usd"]) / per_unit, "without_residual": need / per_unit}


def staging(cash, floor=1.5e6, params=None, max_frac=0.30, nev_drawdown=None):
    """Which paid steps are fundable now. Each step must leave cash >= floor and be <= max_frac of cash.
    nev_drawdown >= 0.10 (defend mode) refuses everything. L2 additionally needs L1 fundable/done
    upstream; that ordering is the caller's job."""
    out = {}
    defend = nev_drawdown is not None and nev_drawdown >= 0.10
    for step in ("L1", "L2"):
        cost = cost_stack(params)[step]
        if cash is None:
            ok, why = False, "cash unknown"
        elif defend:
            ok, why = False, "defend mode (NEV drawdown >= 10%)"
        elif cash - cost < floor:
            ok, why = False, "breaches floor: need cash >= %.0f" % (floor + cost)
        elif cost > max_frac * cash:
            ok, why = False, "step > %.0f%% of cash" % (max_frac * 100)
        else:
            ok, why = True, "ok"
        out[step] = {"cost": cost, "fundable": ok, "reason": why}
    return out


def ev_grid(params=None, p_oks=(0.6, 0.7, 0.8, 0.95), prices=(175_000.0, 241_800.0)):
    return {(po, pr): ev(dict(_p(params), p_ok=po, price=pr)) for po in p_oks for pr in prices}


if __name__ == "__main__":
    for name, prm in (("PLAN_A (no premium)", PLAN_A), ("DEFAULTS", DEFAULTS)):
        print("==", name, {k: round(v) for k, v in cost_stack(prm).items()})
        print("   breakeven", {k: round(v, 3) for k, v in breakeven_p_ok(prm).items()})
        for (po, pr), e in ev_grid(prm).items():
            print("   p_ok %.2f price %6.0f  ev_with %+9.0f  ev_without %+9.0f"
                  % (po, pr, e["ev_with_residual"], e["ev_without_residual"]))
        for book in (0.0, 217_000.0):
            e = ev(dict(prm, lifter_book_usd=book))
            print("   lifter_book %6.0f  ev_with %+9.0f" % (book, e["ev_with_residual"]))
    print("staging @1.998M", staging(1.998e6))
