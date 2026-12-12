"""Pure go/no-go gates for the zero-g biopharma lump mission. Stdlib only, no I/O.

Every gate returns (ok: bool, reasons: list[str]); reasons lists each failed check.
None inputs fail closed.
"""
from statistics import median

EPS = 1e-9  # float slack so exact boundary values pass
CASH_FLOOR = 1_500_000.0
STEP_FRAC = 0.30
MIN_EDGE = 25_000.0
DRAWDOWN = 0.10
P_KILL = 0.002  # per active tick
WEAR_MAX = 0.15
PKILL_MAX = 0.05


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x


def launch_window(risk_reads, debris_t, quiet_ticks, max_risk=45.0, max_debris=4.0, min_quiet=20, min_reads=10):
    r = []
    if not risk_reads or len(risk_reads) < min_reads or not all(_num(x) for x in risk_reads):
        r.append(f"need >= {min_reads} numeric risk reads")
    elif median(risk_reads) > max_risk + EPS:
        r.append(f"median risk {median(risk_reads):.1f} > {max_risk}")
    if not _num(debris_t) or debris_t > max_debris + EPS:
        r.append(f"debris {debris_t} t > {max_debris} or unknown")
    if not _num(quiet_ticks) or quiet_ticks < min_quiet:
        r.append(f"quiet ticks {quiet_ticks} < {min_quiet} or unknown")
    return not r, r


def exposure(risk_pct, ticks):
    """(cumulative wear, P(kill)) for `ticks` active ticks at risk_pct. Wear model est."""
    return ticks * (0.002 + 0.000155 * risk_pct), 1 - (1 - P_KILL) ** ticks


def lump_exposure(risk_pct, ticks, health=1.0, stow=0.80):
    if not all(_num(x) for x in (risk_pct, ticks, health, stow)) or ticks < 0:
        return False, ["risk/ticks/health/stow unknown"]
    wear, pkill = exposure(risk_pct, ticks)
    r = []
    if wear > WEAR_MAX + EPS:
        r.append(f"wear {wear:.4f} > {WEAR_MAX}")
    if pkill > PKILL_MAX + EPS:
        r.append(f"P(kill) {pkill:.4f} > {PKILL_MAX}")
    if health - wear < stow - EPS:
        r.append(f"health {health - wear:.3f} would drop below stow {stow}")
    return not r, r


def factory_action(obs):
    """obs keys: median_risk, debris_t, new_impact, health, slope, tender, duty,
    batches_done, u1_known, u2_known. Returns (action, reasons); action in
    'write_off' > 'abort' > 'stow' > 'run' (most severe wins)."""
    g = (obs or {}).get
    health, tender = g("health"), g("tender")
    if _num(health) and health < 0.50 and tender is not True:
        return "write_off", [f"health {health} < 0.50 without tender"]
    done = g("batches_done")
    if not _num(done):
        return "abort", ["batches_done unknown"]
    if done >= 1 and not (g("u1_known") is True and g("u2_known") is True):
        return "abort", ["U1/U2 still unknown after first batch"]
    r = []
    risk, debris, slope, duty = g("median_risk"), g("debris_t"), g("slope"), g("duty")
    if not _num(risk) or risk > 45.0:
        r.append(f"median risk {risk} > 45 or unknown")
    if not _num(debris) or debris > 2.0:
        r.append(f"debris {debris} t > 2 or unknown")
    if g("new_impact") is not False:
        r.append("new impact at node (or unknown)")
    if not _num(health) or health < 0.80:
        r.append(f"health {health} < 0.80 or unknown")
    if not _num(slope) or slope <= -0.006:
        r.append(f"health slope {slope} <= -0.006 or unknown")
    if not _num(duty) or duty <= 0:
        r.append("factory idle (duty 0) or unknown")
    return ("stow", r) if r else ("run", [])


def reentry_gate(fpa_deg, weather_clear, wind_shear_ms, insured, entry_mass_t, retro_fuel_t, shear_limit_ms=6.16, chute_limit_t=14.0):
    r = []
    if not _num(fpa_deg) or not -7.0 - EPS <= fpa_deg <= -2.0 + EPS:
        r.append(f"FPA {fpa_deg} outside -7..-2")
    if weather_clear is not True:
        r.append("home weather not clear")
    if not _num(wind_shear_ms) or wind_shear_ms > shear_limit_ms + EPS:
        r.append(f"wind shear {wind_shear_ms} > {shear_limit_ms}")
    if insured is not True:
        r.append("not insured")
    if not _num(entry_mass_t):
        r.append("entry mass unknown")
    elif entry_mass_t > chute_limit_t + EPS and not (_num(retro_fuel_t) and retro_fuel_t > 0):
        r.append(f"mass {entry_mass_t} t > {chute_limit_t} needs retro fuel")
    return not r, r


def paid_step_gate(cost, cash, nev, nev_peak, edge, hold):
    if not all(_num(x) for x in (cost, cash, nev, nev_peak, edge)) or nev_peak <= 0:
        return False, ["cost/cash/nev/edge unknown"]
    r = []
    if hold is not False:
        r.append("HOLD on")
    if cash - cost < CASH_FLOOR - EPS:
        r.append(f"cash after {cash - cost:,.0f} < floor {CASH_FLOOR:,.0f}")
    if cost > STEP_FRAC * cash + EPS:
        r.append(f"cost {cost:,.0f} > 30% of cash")
    if edge <= MIN_EDGE:
        r.append(f"edge {edge:,.0f} <= {MIN_EDGE:,.0f}")
    if (nev_peak - nev) / nev_peak >= DRAWDOWN - EPS:
        r.append("NEV drawdown >= 10% (defend mode)")
    return not r, r
