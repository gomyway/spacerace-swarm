"""Launch azimuth for a target inclination (physics.md §2): cos(inc) = cos(lat) * sin(az).

0 deg = North, 90 = East, 180 = South. Azimuth must lie in the spaceport corridor
[min_azimuth_deg, max_azimuth_deg] (Woomera: [-15, 185]); there is no server auto-azimuth.
"""
import math

MU_EARTH_KM3_S2 = 398600.4418


def achieved_inclination(lat_deg, az_deg):
    c = math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def plane_change_dv(inc_a_deg, inc_b_deg, a_km):
    """dv_plane = 2 * v_orb * sin(|di| / 2), m/s."""
    v = math.sqrt(MU_EARTH_KM3_S2 / a_km) * 1000.0
    return 2.0 * v * math.sin(math.radians(abs(inc_a_deg - inc_b_deg)) / 2.0)


def solve(lat_deg, inc_deg, lo=-15.0, hi=185.0, a_km=6778.0):
    """Best in-corridor azimuth for inc_deg.

    Returns {az, inc_achieved, dv_plane_ms, exact}. Exact solutions are preferred; ties
    (the ascending/descending pair az, 180-az give identical inclination and rotational assist)
    break to the smaller azimuth. If inc is below |lat| (or otherwise unreachable in the corridor)
    we return the in-corridor azimuth minimising the residual plane change.
    """
    ratio = math.cos(math.radians(inc_deg)) / math.cos(math.radians(lat_deg))
    cands = []
    if abs(ratio) <= 1.0:
        a1 = math.degrees(math.asin(ratio))
        for az in (a1, 180.0 - a1):
            for k in (-360.0, 0.0, 360.0):
                if lo - 1e-9 <= az + k <= hi + 1e-9:
                    cands.append(round(az + k, 4))
    if not cands:  # unreachable directly: sweep corridor in 0.01 deg steps for min |di|
        n = int(round((hi - lo) * 100))
        cands = [min((lo + i / 100.0 for i in range(n + 1)),
                     key=lambda az: (abs(achieved_inclination(lat_deg, az) - inc_deg), abs(az - 90.0)))]
    az = min(cands)
    inc = achieved_inclination(lat_deg, az)
    return {"az": round(az, 3), "inc_achieved": round(inc, 3),
            "dv_plane_ms": round(plane_change_dv(inc, inc_deg, a_km), 1),
            "exact": abs(inc - inc_deg) < 1e-3}


def for_node(node_id, catalog, spaceport_id="earth_woomera"):
    """solve() for a catalog node id (e.g. leo_return) from a catalog spaceport."""
    port = next(p for p in catalog["earth_spaceports"] if p["id"] == spaceport_id)
    node = next(n for n in catalog["nodes"] if n["id"] == node_id)
    el = node["orbital_elements"]
    out = solve(port["lat_deg"], el["inc_deg"], port["min_azimuth_deg"], port["max_azimuth_deg"], el["a"])
    out.update(node_id=node_id, inc_target=el["inc_deg"], spaceport_id=spaceport_id,
               collision_risk_pct=node.get("collision_risk_pct"))
    return out
