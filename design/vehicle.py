"""Compute-cluster station design: sizing, orbit choice, mass/dv budget, costs, and the action JSON.

python3 -m design.vehicle          -> human-readable budget + action JSON (PRINT ONLY, never submits)
python3 -m design.vehicle --json   -> just the action JSON list
All module numbers come from docs/catalog.json; starter-lifter stages are sim.ascent's GUESS.
"""
import json
import math
import os
import sys

from sim.ascent import STARTER_LIFTER, dry_mass_floor, isp_vac, G0

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAT = json.load(open(os.path.join(ROOT, "docs", "catalog.json")))
MOD = {m["kind"]: m for m in CAT["modules"]}
NODES = {n["id"]: n for n in CAT["nodes"]}
PAD = next(s for s in CAT["earth_spaceports"] if s["id"] == "earth_woomera")
PRICES = CAT["spot_prices_by_hub"]["earth_woomera"]  # already includes propellant_cost_mult 0.94
SPREAD = 1 + CAT["economy"]["market"]["bid_ask_spread"] / 2  # 1.07x ask
AMM_K = 0.00026  # chemical propellants (physics.md §6)
MU_KM = 398600.4418
R_TABLE_KM = 6378.0  # physics.md §2 table: alt = a - 6378
LOSSES_KMS = 1.9  # ponytail: gravity+drag+steering guess, calibrate against sim.ascent runs
SUB_H = 8.64 / 8  # one thermal/power substep
PASS_FRAC = 236.0 / 360.0  # +-118 deg dish cone; LEO lon is effectively random tick-to-tick
DUTY = {"leo_return": 0.66, "leo_freeflyer": 0.66, "leo_equatorial": 0.66, "sso_polar": 0.88}  # SSO worst case
SINK_HOT, SINK_COLD = 265.0, 195.0  # sunlit LEO worst / umbra (physics.md §5)
T_MAX, T_MIN = 330.0, 238.0  # keep 5 K under the 335 K junction derate; above battery derating
KIT = "kit-cc-1"
LIFTER = "asm_starter_lifter_1"
STATION_BP = "cc-station-mk1"


# ---------- thermal / power ----------
def q_rad(t, cap, sink):
    louver = min(1.0, max(0.045, (t - 268.0) / 18.0))
    return cap * louver * (t ** 4 - sink ** 4) / 9.190e9


def t_eq(heat_kw, cap, sink):
    lo, hi = sink, 600.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if q_rad(mid, cap, sink) < heat_kw else (lo, mid)
    return lo


def station(n_solar, n_rad, n_batt):
    mods = ["compute_cluster"] + ["solar_array"] * n_solar + ["battery_bank"] * n_batt + ["radiator"] * n_rad
    parts = [MOD["frame_orbital"]] + [MOD[k] for k in mods]
    s = lambda key: sum(p[key] for p in parts)
    return {"modules": mods, "mass_t": s("mass_t"), "cost": s("import_cost"), "draw_kw": s("power_draw_kw"),
            "gen_kw": s("power_gen_kw"), "heat_kw": s("heat_gen_kw"), "rad_cap_kw": s("heat_reject_kw"),
            "store_kwh": s("storage_kwh"), "slots": len(mods)}


def size_station(duty):
    """Smallest station (by mass) that powers the cluster on orbit-average and stays in T_MIN..T_MAX."""
    best = None
    for ns in range(1, 5):
        for nr in range(1, 4):
            for nb in range(0, 3):
                st = station(ns, nr, nb)
                eclipse_need = st["draw_kw"] * SUB_H  # worst case: one whole dark substep
                idle_heat = st["heat_kw"] - MOD["compute_cluster"]["heat_gen_kw"]
                ok = (st["gen_kw"] * duty >= st["draw_kw"] and st["store_kwh"] >= eclipse_need
                      and t_eq(st["heat_kw"], st["rad_cap_kw"], SINK_HOT) <= T_MAX
                      and t_eq(st["heat_kw"], st["rad_cap_kw"], SINK_COLD) >= T_MIN
                      and t_eq(idle_heat, st["rad_cap_kw"], SINK_COLD) >= 218.0
                      and st["slots"] <= MOD["frame_orbital"]["slot_capacity"])
                if ok and (best is None or st["mass_t"] < best["mass_t"]):
                    best = st
    best["t_hot"] = t_eq(best["heat_kw"], best["rad_cap_kw"], SINK_HOT)
    best["t_cold"] = t_eq(best["heat_kw"], best["rad_cap_kw"], SINK_COLD)
    best["t_idle_cold"] = t_eq(best["heat_kw"] - MOD["compute_cluster"]["heat_gen_kw"], best["rad_cap_kw"], SINK_COLD)
    return best


# ---------- orbit choice ----------
def ascent_dv(node_id):
    """-> (dv_ms, azimuth_deg, v_rot, dv_plane) direct ascent to 400 km + Hohmann raise + plane change."""
    el = NODES[node_id]["orbital_elements"]
    alt, inc = el["a"] - R_TABLE_KM, el["inc_deg"]
    lat = math.radians(abs(PAD["lat_deg"]))
    r = math.cos(math.radians(inc)) / math.cos(lat)
    if abs(r) <= 1:
        a1 = math.degrees(math.asin(r))
        cands = [a for a in (a1, 180 - a1) if PAD["min_azimuth_deg"] <= a <= PAD["max_azimuth_deg"]]
        az, inc_ach = max(cands, key=lambda a: math.sin(math.radians(a))), inc
    else:  # target inclination below pad latitude: launch due east, plane-change the rest
        az, inc_ach = 90.0, math.degrees(lat)
    v_rot = 465.1 * math.cos(lat) * math.sin(math.radians(az))
    r1, r2 = R_TABLE_KM + 400.0, R_TABLE_KM + alt
    v1 = math.sqrt(MU_KM / r1)
    hoh = (v1 * (math.sqrt(2 * r2 / (r1 + r2)) - 1) + math.sqrt(MU_KM / r2) * (1 - math.sqrt(2 * r1 / (r1 + r2)))) * 1000
    v_orb = math.sqrt(MU_KM / r2) * 1000
    dv_plane = 2 * v_orb * math.sin(math.radians(abs(inc_ach - inc)) / 2)
    return v1 * 1000 + LOSSES_KMS * 1000 - v_rot + hoh + dv_plane, az, v_rot, dv_plane


def orbit_table():
    rows = []
    for nid in DUTY:
        n = NODES[nid]
        dv, az, vrot, dvp = ascent_dv(nid)
        st = size_station(DUTY[nid])
        rows.append({"node": nid, "dv_ms": dv, "az": az, "v_rot": vrot, "dv_plane": dvp,
                     "collision_pct": n["collision_risk_pct"], "debris_t": n["orbital_debris_t"],
                     "duty": DUTY[nid], "station_t": st["mass_t"]})
    return rows


def pick_orbit(rows, max_risk_pct=5.0):
    """Cheapest dv among nodes we would not expect to lose the station at."""
    safe = [r for r in rows if r["collision_pct"] <= max_risk_pct]
    return min(safe, key=lambda r: r["dv_ms"])


# ---------- lifter budget ----------
def stage_budget(vehicle, payload_t):
    stages = vehicle["stages"]
    dries = [dry_mass_floor(s) for s in stages]
    fairing = (vehicle.get("fairing") or {}).get("mass_t", 0.0)
    above = payload_t + vehicle.get("frame_mass_t", 0.0)
    out = []
    for i in reversed(range(len(stages))):
        s = stages[i]
        mf = above + dries[i] + (fairing if i == 0 else 0.0)
        m0 = mf + s["propellant_mass_t"]
        isp = isp_vac(s)
        out.append({"name": s["name"], "prop": s["propellant"], "mp_t": s["propellant_mass_t"], "dry_t": dries[i],
                    "m0_t": m0, "mf_t": mf, "isp": isp, "dv_ms": isp * G0 * math.log(m0 / mf)})
        above = m0
    return list(reversed(out))


def propellant_load(vehicle):
    split = {"kerolox": ("rp1", 0.72), "methalox": ("lch4", 0.78), "hydrolox": ("lh2", 0.857)}
    tot = {}
    for s in vehicle["stages"]:
        fuel, lox = split[s["propellant"]]
        tot["lox"] = tot.get("lox", 0.0) + s["propellant_mass_t"] * lox
        tot[fuel] = tot.get(fuel, 0.0) + s["propellant_mass_t"] * (1 - lox)
    return {k: round(v, 2) for k, v in tot.items()}


def buy_cost(commodity, t):
    kq = AMM_K * t  # mean AMM factor over the fill: (e^kQ - 1)/kQ
    return PRICES[commodity] * SPREAD * (math.expm1(kq) / kq if kq else 1.0) * t


# ---------- economics ----------
def compute_price(added_pflop):
    sec = CAT["macro_economy"]["sectors"]["orbital_compute"]
    q = sec["tick_world_supply"] + added_pflop
    return sec["base_price_usd"] / (1.0 + 0.65 * q / sec["demand_capacity"])


def plan(payload_override=None):
    rows = orbit_table()
    orbit = pick_orbit(rows)
    st = size_station(DUTY[orbit["node"]])
    payload_t = payload_override or st["mass_t"]
    veh = STARTER_LIFTER
    budget = stage_budget(veh, payload_t)
    load = propellant_load(veh)
    fuel_cost = sum(buy_cost(k, v) for k, v in load.items())
    build = st["cost"] * PAD["manufacturing_cost_mult"]
    pflop = 4.5  # nominal (physics.md §5); catalog has no PFLOP field
    price = compute_price(pflop)
    rev = pflop * PASS_FRAC * price
    actions = [
        {"kind": "register_blueprint", "name": STATION_BP, "frame": "frame_orbital", "modules": st["modules"]},
        {"kind": "build_assembly", "blueprint_id": STATION_BP, "node_id": PAD["id"], "packed": True, "label": KIT},
    ]
    actions += [{"kind": "spot_trade", "node_id": PAD["id"], "commodity": k, "delta_tonnes": v} for k, v in load.items()]
    actions += [
        dict({"kind": "refuel_assembly", "assembly_id": LIFTER}, **{f"{k}_tonnes": v for k, v in load.items()}),
        {"kind": "launch_transit", "assembly_id": LIFTER, "destination_node": orbit["node"],
         "launch_azimuth_deg": round(orbit["az"], 2), "kits": [KIT]},
        {"kind": "deploy_kit", "kit_id": KIT, "label": "cc-1"},
    ]
    # Fallback only if the real starter lifter can't carry payload_t: our own parametric lifter (same stages as guess).
    fallback = [{"kind": "design_parametric_vehicle", "name": "cc-lifter-mk1", "frame": "frame_launcher",
                 "stages": [{k: v for k, v in s.items()} for s in veh["stages"]], "fairing": veh["fairing"]},
                {"kind": "build_assembly", "blueprint_id": "cc-lifter-mk1", "node_id": PAD["id"], "label": "cc-lifter-1"}]
    return {"orbit_rows": rows, "orbit": orbit, "station": st, "payload_t": payload_t, "budget": budget,
            "load": load, "fuel_cost": fuel_cost, "build_cost": build, "price": price, "rev_tick": rev,
            "payback_ticks": (build + fuel_cost) / rev, "actions": actions, "fallback_actions": fallback}


def report(p):
    st, o = p["station"], p["orbit"]
    print("== Orbit choice (Woomera lat %.3f, corridor [%g, %g]) ==" % (PAD["lat_deg"], PAD["min_azimuth_deg"], PAD["max_azimuth_deg"]))
    print(f"{'node':16}{'dv m/s':>8}{'az':>8}{'v_rot':>7}{'plane':>7}{'risk%':>8}{'debris t':>9}{'duty':>6}{'stn t':>7}")
    for r in p["orbit_rows"]:
        print(f"{r['node']:16}{r['dv_ms']:8.0f}{r['az']:8.2f}{r['v_rot']:7.0f}{r['dv_plane']:7.0f}"
              f"{r['collision_pct']:8.2f}{r['debris_t']:9.2f}{r['duty']:6.2f}{r['station_t']:7.2f}")
    print(f"-> {o['node']} (cheapest dv with collision risk <= 5%)\n")
    print("== Station (frame_orbital) ==")
    print("modules:", st["modules"])
    print(f"mass {st['mass_t']:.2f} t | draw {st['draw_kw']:.1f} kW | solar {st['gen_kw']:.0f} kW x duty {DUTY[o['node']]} "
          f"= {st['gen_kw'] * DUTY[o['node']]:.1f} kW avg | storage {st['store_kwh']:.0f} kWh "
          f"(1 dark substep needs {st['draw_kw'] * SUB_H:.0f} kWh)")
    print(f"heat {st['heat_kw']:.0f} kW, rad cap {st['rad_cap_kw']:.0f} kW -> T_bus {st['t_hot']:.1f} K sunlit "
          f"(sink {SINK_HOT:.0f}), {st['t_cold']:.1f} K umbra, {st['t_idle_cold']:.1f} K idle umbra\n")
    print(f"== Lifter budget ({STARTER_LIFTER['name']}), payload {p['payload_t']:.2f} t ==")
    for b in p["budget"]:
        print(f"{b['name']:4}{b['prop']:>10} mp {b['mp_t']:6.1f} t dry {b['dry_t']:5.2f} t m0 {b['m0_t']:6.1f} "
              f"mf {b['mf_t']:6.1f} Isp_vac {b['isp']:5.1f} s dv {b['dv_ms']:6.0f} m/s")
    tot = sum(b["dv_ms"] for b in p["budget"])
    print(f"total vac dv {tot:.0f} m/s vs required {o['dv_ms']:.0f} m/s -> margin {tot - o['dv_ms']:.0f} m/s "
          "(S1 sea-level Isp loss + booster-landing reserve come out of this)\n")
    print("== Money ==")
    print("propellant (full load):", p["load"], f"-> ${p['fuel_cost']:,.0f}")
    print(f"station build ${p['build_cost']:,.0f} (catalog import_cost x mfg mult {PAD['manufacturing_cost_mult']})")
    print(f"revenue 4.5 PFLOP x pass {PASS_FRAC:.3f} x ${p['price']:.0f} = ${p['rev_tick']:,.0f}/tick | "
          f"payback {p['payback_ticks']:.0f} ticks\n")


if __name__ == "__main__":
    p = plan()
    if "--json" not in sys.argv:
        report(p)
        print("== Actions (NOT submitted) ==")
    print(json.dumps(p["actions"], indent=1))
    if "--json" not in sys.argv:
        print("== Fallback: own lifter if starter lifter can't carry it (NOT submitted) ==")
        print(json.dumps(p["fallback_actions"], indent=1))


# ---------- hooks read by mission/plan.py ----------
PAYLOAD_BLUEPRINT = STATION_BP


def payload_actions():
    return [plan()["actions"][0]]  # register_blueprint for the compute station


# Propellant to buy and load, {commodity: t}: set from the validated 5-round sweep (logs/sweep/summary.json).
# Full tanks (S1 410 t methalox + S2 110 t hydrolox; sweep round 1: 2000/2000). refuel_assembly takes per-commodity
# totals and the docs do not say how LOX is split between stages, so a partial load could starve S2.
# Sweep-validated cheaper load (S1 354.5 t + S2 99 t, 10,000/10,000 in sim, -$13k) once per-stage fill is confirmed:
#   {"lox": 361.35, "lch4": 77.99, "lh2": 14.16}
STARTER_PROPELLANT_T = {"lox": 414.07, "lch4": 90.2, "lh2": 15.73}
