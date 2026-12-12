"""Ordered action plan for the whole mission. DRY-RUN BY DEFAULT.

  python3 -m mission.plan                    # launch plan: print every step, submit nothing
  python3 -m mission.plan --return           # return plan (payload home via atmospheric_reentry)
  python3 -m mission.plan --json             # machine-readable plan
  python3 -m mission.plan --execute          # LIVE: shows every action, then requires typing LAUNCH

Each step = one POST /v1/company/actions batch with a deterministic idempotency key. Executor
waits for its gate (weather `clear` via GET whoami, or an operator `yes`), posts, waits a tick
boundary and aborts on any failed action_receipt seen in GET /v1/company/events.
"""
import argparse
import json
import os
import sys
import time

from mission import azimuth

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIFTER = "asm_starter_lifter_1"       # skill.md "Starting State"
HOME = "earth_woomera"                # docs/whoami.json home_spaceport_id
PAYLOAD = "compute-1"                 # label of payload kit/assembly (kit_id == label, actions.md build_assembly)
DEFAULT_NODE = "leo_return"           # 51.64 deg: exact direct ascent from Woomera, market hub
DEFAULT_ENTRY_FPA = -3.5              # flight-vm.md test-stand default interface FPA
DEFAULT_RETURN_TOF_H = 1.0            # minimum legal tof_hours (physics.md §3: 1.0..=200000)
PROP_FUEL = {"kerolox": "rp1", "methalox": "lch4", "hydrolox": "lh2"}
LOX_FRAC = {"kerolox": 0.72, "methalox": 0.78, "hydrolox": 0.857}  # physics.md stoichiometry
MAX_SPOT_T = 500.0
CONFIRM_PHRASE = "LAUNCH"
GNC = {"ascent": "gnc/ascent.py", "booster_landing": "gnc/booster_landing.py",
       "atmospheric_reentry": "gnc/reentry.py"}
SITE = "gnc/compute_site.py"

try:
    from sr.client import Client, validate_actions, idempotency_key
except ImportError:  # ponytail: validation/keys only; live submit needs sr.client (refuses without it)
    import hashlib
    Client = None

    def validate_actions(actions):
        with open(os.path.join(ROOT, "docs", "schema-actions.json")) as f:
            specs = {a["kind"]: a for a in json.load(f)["actions"]}
        for a in actions:
            s = specs[a["kind"]]
            if set(s["required"]) - a.keys() or a.keys() - set(s["fields"]) - {"kind"}:
                raise ValueError(f"bad action {a}")
        return actions

    def idempotency_key(actions, salt=""):
        canon = json.dumps(actions, sort_keys=True, separators=(",", ":"))
        return "idk-" + hashlib.sha256((salt + "|" + canon).encode()).hexdigest()[:32]


def _catalog():
    with open(os.path.join(ROOT, "docs", "catalog.json")) as f:
        return json.load(f)


def _read(rel):
    p = os.path.join(ROOT, rel)
    return open(p).read() if os.path.exists(p) else None


def _vmcheck(src, entry):
    try:
        from sr.vmcheck import check
    except ImportError:
        return ["sr.vmcheck unavailable (not checked)"]
    return check(src, entry)


def _sw_name(phase, src):
    import hashlib
    return f"ws-{phase}-{hashlib.sha256(src.encode()).hexdigest()[:8]}"  # content-addressed => idempotent


def _design():
    """Optional hooks from design/vehicle.py: PAYLOAD_ACTIONS / payload_actions(), PAYLOAD_BLUEPRINT,
    STARTER_PROPELLANT_T ({commodity: t}) or STARTER_PROPELLANT=(propellant_type, total_t)."""
    try:
        from design import vehicle as v
    except Exception:
        return None
    return v


def propellant_load(v, override):
    """{commodity: tonnes} to buy and load into the lifter, or None if unknown."""
    if override:
        return override
    if v is None:
        return None
    if getattr(v, "STARTER_PROPELLANT_T", None):
        return dict(v.STARTER_PROPELLANT_T)
    if getattr(v, "STARTER_PROPELLANT", None):
        ptype, total = v.STARTER_PROPELLANT
        return {"lox": round(total * LOX_FRAC[ptype], 3), PROP_FUEL[ptype]: round(total * (1 - LOX_FRAC[ptype]), 3)}
    return None


def cost_estimate(load, cat):
    """Spot ask ~= hub price * (1 + spread/2); AMM impact not modelled (docs give no formula)."""
    prices = cat["spot_prices_by_hub"].get(HOME) or cat["spot_prices_earth"]
    half = cat["economy"]["market"]["bid_ask_spread"] / 2
    rows = {c: round(t * prices[c] * (1 + half), 2) for c, t in load.items()}
    return rows, round(sum(rows.values()), 2)


def build(mode="launch", node=DEFAULT_NODE, prop=None, entry_fpa=None, return_tof_h=DEFAULT_RETURN_TOF_H,
          company="co", cat=None):
    """Returns {"steps": [...], "todos": [...], "notes": [...]}; a plan with todos must not execute."""
    cat = cat or _catalog()
    todos, notes, steps = [], [], []
    v = _design()

    def step(name, actions, gate=None, msg=None):
        validate_actions(actions)
        steps.append({"name": name, "gate": gate, "msg": msg, "actions": actions,
                      "key": idempotency_key(actions, f"{company}|{mode}|{name}")})

    if mode == "launch":
        az = azimuth.for_node(node, cat, HOME)
        notes.append(f"azimuth {az}")
        if not az["exact"]:
            notes.append(f"WARNING {node} not reachable by direct ascent: needs {az['dv_plane_ms']} m/s plane change")
        risk = {n["id"]: round(n.get("collision_risk_pct", 0), 2) for n in cat["nodes"]
                if n["id"].startswith(("leo_", "sso_"))}
        notes.append(f"catalog collision_risk_pct (snapshot) {risk}")

        load = propellant_load(v, prop)
        if not load:
            todos.append("lifter propellant unknown: set design.vehicle.STARTER_PROPELLANT_T or pass --prop lox=..,lch4=..")
            load = {"lox": 1.0}  # placeholder, never executed (todos block execute)
        rows, total = cost_estimate(load, cat)
        notes.append(f"propellant cost estimate at {HOME}: {rows} total ~${total:,.0f}")
        trades = []
        for c, t in load.items():
            while t > 1e-9:
                q = min(t, MAX_SPOT_T)
                trades.append({"kind": "spot_trade", "node_id": HOME, "commodity": c, "delta_tonnes": round(q, 3)})
                t -= q
        step("buy_propellant", trades)
        step("refuel_lifter", [dict({"kind": "refuel_assembly", "assembly_id": LIFTER},
                                    **{f"{c}_tonnes": t for c, t in load.items()})])

        pay = None
        if v is not None:
            pay = getattr(v, "PAYLOAD_ACTIONS", None) or (v.payload_actions() if hasattr(v, "payload_actions") else None)
        bp = getattr(v, "PAYLOAD_BLUEPRINT", None) if v else None
        if not pay:
            todos.append("payload blueprint: design/vehicle.py missing PAYLOAD_ACTIONS/payload_actions(); placeholder used")
            bp = "compute-pod-PLACEHOLDER"
            pay = [{"kind": "register_blueprint", "name": bp, "frame": "frame_orbital",
                    "modules": ["compute_cluster", "solar_array", "radiator", "battery_bank"]}]
        bp = bp or pay[-1].get("name")
        step("design_payload", list(pay))
        step("build_payload_kit", [{"kind": "build_assembly", "blueprint_id": bp, "node_id": HOME,
                                    "label": PAYLOAD, "packed": True}])

        uploads, binds = [], []
        for phase, rel in GNC.items():
            src = _read(rel)
            if src is None:
                todos.append(f"{rel} missing"); src = "def step(telem, mem):\n    return {}\n"
            errs = _vmcheck(src, "step")
            if errs:
                (notes if errs == ["sr.vmcheck unavailable (not checked)"] else todos).append(f"{rel}: {errs}")
            name = _sw_name(phase, src)
            uploads.append({"kind": "upload_flight_software", "name": name, "phase": phase, "source": src})
            binds.append({"kind": "bind_flight_software", "assembly_id": LIFTER, "phase": phase, "program_id": name})
        site = _read(SITE)
        if site is None:
            todos.append(f"{SITE} missing"); site = "def step_site(telem, mem):\n    return {}\n"
        errs = _vmcheck(site, "step_site")
        if errs:
            (notes if errs == ["sr.vmcheck unavailable (not checked)"] else todos).append(f"{SITE}: {errs}")
        site_name = _sw_name("site", site)
        uploads.append({"kind": "upload_site_autonomy", "name": site_name, "source": site})
        step("upload_software", uploads)
        step("bind_flight_software", binds)

        step("launch", [{"kind": "launch_transit", "assembly_id": LIFTER, "destination_node": node,
                         "launch_azimuth_deg": az["az"], "weather_override": False, "kits": [PAYLOAD]}],
             gate="weather_clear")
        step("deploy_payload", [{"kind": "deploy_kit", "kit_id": PAYLOAD, "label": PAYLOAD}],
             gate="confirm", msg=f"flight_playback ascent success and {LIFTER} idle at {node}?")
        step("start_compute", [{"kind": "bind_site_autonomy", "assembly_id": PAYLOAD, "program_id": site_name},
                               {"kind": "set_policy", "assembly_id": PAYLOAD, "enabled": True, "duty_cycle": 1.0}],
             gate="confirm", msg=f"receipt shows {PAYLOAD} deployed as an assembly at {node}?")

    elif mode == "return":
        fpa = entry_fpa
        if fpa is None:
            for mod in ("gnc.reentry", "sim.reentry"):
                try:
                    fpa = getattr(__import__(mod, fromlist=["x"]), "ENTRY_FPA_DEG", None)
                except Exception:
                    fpa = None
                if fpa is not None:
                    notes.append(f"entry_fpa_deg {fpa} from {mod}.ENTRY_FPA_DEG"); break
        if fpa is None:
            fpa = DEFAULT_ENTRY_FPA
            notes.append(f"entry_fpa_deg {fpa} = doc default; pass --entry-fpa from reentry sim testing")
        if not -89.0 <= fpa <= -0.1:
            raise ValueError("entry_fpa_deg must be in -89..-0.1")
        step("safe_payload", [{"kind": "set_policy", "assembly_id": PAYLOAD, "enabled": False}],
             gate="confirm", msg=f"{LIFTER} and {PAYLOAD} co-located in orbit, lifter has deorbit propellant?")
        step("repack_payload", [{"kind": "repack_assembly", "assembly_id": PAYLOAD}])
        step("deorbit_home", [{"kind": "launch_transit", "assembly_id": LIFTER, "destination_node": HOME,
                               "kits": [PAYLOAD], "tof_hours": return_tof_h, "entry_fpa_deg": fpa,
                               "weather_override": False}],
             gate="weather_clear")
    else:
        raise ValueError(mode)
    return {"mode": mode, "steps": steps, "todos": todos, "notes": notes}


def render(plan):
    out = [f"=== {plan['mode'].upper()} PLAN (dry-run) ==="]
    for i, s in enumerate(plan["steps"], 1):
        gate = f"  [gate: {s['gate']}{' - ' + s['msg'] if s['msg'] else ''}]" if s["gate"] else ""
        out.append(f"{i}. {s['name']}  key={s['key']}{gate}")
        for a in s["actions"]:
            shown = {k: (f"<{len(v)} B source>" if k == "source" else v) for k, v in a.items()}
            out.append("     " + json.dumps(shown))
    out += ["notes:"] + [f"  - {n}" for n in plan["notes"]]
    out += ["TODOs (execution blocked):"] + [f"  - {t}" for t in plan["todos"]] if plan["todos"] else ["TODOs: none"]
    return "\n".join(out)


def _receipts(obj):
    if isinstance(obj, dict):
        if "ok" in obj and "summary" in obj:
            yield obj
        for v in obj.values():
            yield from _receipts(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _receipts(v)


def execute(plan, client, ask=input, sleep=time.sleep, out=print):
    """LIVE submission. Only called after the operator typed CONFIRM_PHRASE."""
    for s in plan["steps"]:
        if s["gate"] == "weather_clear":
            while True:
                w = client.whoami()["home_spaceport"]["weather"]
                if w.get("clearance") == "clear":
                    break
                out(f"weather {w.get('clearance')} (eta {w.get('next_clear_eta_ticks')} ticks); holding")
                sleep(30)
        elif s["gate"] == "confirm" and _ask(ask, f"[{s['name']}] {s['msg']} type yes: ") != "yes":
            out("stopped by operator"); return False
        tick0 = client.whoami()["tick"]
        out(f"POST {s['name']}: {client.post_actions(s['actions'], execute=True, key=s['key'])}")
        while client.whoami()["tick"] < tick0 + 2:  # executes at next tick boundary
            sleep(5)
        bad = [r for r in _receipts(client.get("/v1/company/events", since_tick=tick0)) if r.get("ok") is False]
        if bad:
            out(f"ABORT: failed receipts {bad}"); return False
    return True


def _ask(ask, prompt):
    try:
        return ask(prompt)
    except EOFError:
        return ""


def _kv(s):
    return {k: float(v) for k, v in (p.split("=") for p in s.split(","))}


def main(argv=None, ask=input, client=None, out=print):
    ap = argparse.ArgumentParser()
    ap.add_argument("--return", dest="ret", action="store_true")
    ap.add_argument("--node", default=DEFAULT_NODE)
    ap.add_argument("--prop", type=_kv, help="lox=..,lch4=.. tonnes to buy & load")
    ap.add_argument("--entry-fpa", type=float)
    ap.add_argument("--return-tof-h", type=float, default=DEFAULT_RETURN_TOF_H)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--execute", action="store_true", help="LIVE: requires typing " + CONFIRM_PHRASE)
    a = ap.parse_args(argv)
    plan = build("return" if a.ret else "launch", a.node, a.prop, a.entry_fpa, a.return_tof_h)
    out(json.dumps(plan, indent=1) if a.json else render(plan))
    if not a.execute:
        out("\nDRY-RUN: nothing submitted. Re-run with --execute to submit (requires typing LAUNCH).")
        return 0
    if plan["todos"]:
        out("REFUSED: plan has TODOs."); return 2
    typed = _ask(ask, f"\nAbout to submit ALL steps above LIVE (spends money / launches). Type {CONFIRM_PHRASE} to proceed: ")
    if typed != CONFIRM_PHRASE:  # exact phrase, no normalising
        out("REFUSED: confirmation phrase not typed. Nothing submitted."); return 3
    if client is None:
        if Client is None:
            out("sr.client unavailable; refusing"); return 4
        client = Client()
    return 0 if execute(plan, client, ask=ask, out=out) else 1


if __name__ == "__main__":
    sys.exit(main())
