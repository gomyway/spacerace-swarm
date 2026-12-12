"""Capsule leg runbook: batch shapes, field names vs docs/server/actions.md, gate refusals, sell lots."""
import contextlib
import io
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))

import spacerace  # noqa: E402
import zerog_capsule as zc  # noqa: E402

CAT = json.loads((ROOT / 'fixtures' / 'v1_catalog.json').read_text())


def doc_fields():
    """{kind: (required, allowed)} from the action tables in actions.md."""
    out = {}
    for line in (ROOT / 'docs' / 'server' / 'actions.md').read_text().splitlines():
        m = re.match(r'\| `(\w+)` \| (.*?) \| (.*) \|$', line)
        if not m or m.group(1) == 'kind':
            continue
        req = set(re.findall(r'`(\w+)`', m.group(2)))
        opt = set(re.findall(r'`(\w+)\??`', m.group(3)))   # loose: any backticked name in the notes
        out[m.group(1)] = (req, req | opt | {'kind'})
    return out


DOC = doc_fields()


def check_fields(acts):
    for a in acts:
        req, allowed = DOC[a['kind']]
        extra = set(a) - allowed
        assert not extra, (a['kind'], extra)
        if a['kind'] == 'launch_transit':
            req = {'assembly_id', 'destination_node'}   # "destination_node or target_body + ..."
        assert req <= set(a), (a['kind'], req - set(a))


class A:
    def __init__(self, **kw):
        self.__dict__.update(dict(cash=None, lifter=None, capsule=None, product_t=None, fpa=zc.ENTRY_FPA_DEG,
                                  weather=None, wind_shear_ms=None, insured=False), **kw)


def refused(fn, *a):
    try:
        fn(*a)
    except SystemExit as e:
        return str(e)
    return None


def test_build():
    acts = zc.build_actions(CAT, A(cash=1_950_000))
    check_fields(acts)
    cap = acts[0]
    assert cap['kind'] == 'design_parametric_vehicle' and cap['frame'] == 'frame_orbital'
    assert cap['heatshield'] == {'diameter_m': 4.5, 'ablator_mass_t': 0.25, 'lift_to_drag': 0.3, 'has_chutes': True}
    kit = [a for a in acts if a.get('label') == zc.CAPSULE_KIT][0]
    assert kit['packed'] is True and kit['insured'] is True and kit['node_id'] == 'earth_woomera'
    buys = {a['commodity']: a['delta_tonnes'] for a in acts if a['kind'] == 'spot_trade'}
    assert abs(buys['refined_rare'] - 1.25) < 1e-9 and abs(buys['silicon'] - 1.0) < 1e-9
    assert abs(buys['water_ice'] - 4.0) < 1e-9 and all(v > 0 for v in buys.values())


def test_build_cash_gate():
    for cash in (None, 1_931_299, 0.0):
        assert refused(zc.build_actions, CAT, A(cash=cash))
    assert zc.cash_gate(1_931_300)[0]   # L2 incl. the 8 % premium (K1)
    assert not zc.cash_gate(1_930_000, cost=600_000)[0]   # > 30% and under floor


def test_launch_deploy():
    assert refused(zc.launch_actions, CAT, A())
    acts = zc.launch_actions(CAT, A(lifter='asm-9'))
    check_fields(acts)
    go = acts[-1]
    assert go['destination_node'] == 'leo_freeflyer' and go['kits'] == [zc.CAPSULE_KIT]
    assert go['weather_override'] is False and 'launch_azimuth_deg' in go
    assert abs(sum(go['cargo'].values()) - 6.25) < 1e-9
    d = zc.deploy_actions(CAT, A())
    check_fields(d)
    assert d == [{'kind': 'deploy_kit', 'kit_id': zc.CAPSULE_KIT, 'label': zc.CAPSULE_LABEL}]


GOOD = dict(capsule='asm-C', product_t=3.6, weather='clear', wind_shear_ms=3.0, insured=True)


def test_reentry_ok():
    acts = zc.reentry_actions(CAT, A(**GOOD))
    check_fields(acts)
    bind, go = acts
    assert bind['phase'] == 'atmospheric_reentry'
    assert go['destination_node'] == 'earth_woomera' and go['entry_fpa_deg'] == -4.0
    assert go['cargo'] == {'zero_g_biopharma': 3.6} and go['weather_override'] is False and go['tof_hours'] >= 1


def test_reentry_refusals():
    bad = [dict(capsule=None), dict(product_t=None), dict(product_t=0.0), dict(product_t=9.0),
           dict(weather='caution'), dict(weather=None), dict(wind_shear_ms=None), dict(wind_shear_ms=7.0),
           dict(insured=False), dict(fpa=-1.5), dict(fpa=-7.5)]
    for b in bad:
        assert refused(zc.reentry_actions, CAT, A(**dict(GOOD, **b))), b
    # inline fallback matches the shared gate on the same inputs
    kw = dict(fpa_deg=-4.0, weather_clear=True, wind_shear_ms=0.0, insured=True, entry_mass_t=10.0, retro_fuel_t=None)
    assert zc._inline_reentry_gate(**kw)[0] and zc.reentry_gate(**kw)[0]
    for k, v in (('fpa_deg', -8.0), ('weather_clear', None), ('insured', None), ('entry_mass_t', 15.0)):
        assert not zc._inline_reentry_gate(**dict(kw, **{k: v}))[0]
        assert not zc.reentry_gate(**dict(kw, **{k: v}))[0]


def test_sell_lots():
    lots = zc.sell_lots(3.6, 230_000)
    check_fields([a for _, a, _ in lots])
    assert [a['delta_tonnes'] for _, a, _ in lots] == [-0.9] * 4
    assert all(a['node_id'] == 'earth_woomera' and a['commodity'] == 'zero_g_biopharma' for _, a, _ in lots)
    assert [k for k, _, _ in lots] == [zc.sell_key(i) for i in range(4)] and len({k for k, _, _ in lots}) == 4
    assert all(e >= 0.85 * 241_800 for _, _, e in lots)
    assert [a['delta_tonnes'] for _, a, _ in zc.sell_lots(2.0, 230_000)] == [-0.9, -0.9, -0.2]
    assert zc.sell_lots(3.6, 0.85 * 241_800) == []          # first lot's impact drops below the limit
    assert zc.sell_lots(3.6, None) == [] and zc.sell_lots(None, 230_000) == [] and zc.sell_lots(0, 230_000) == []
    # bid just above limit: sells some lots then stops before the floor
    part = zc.sell_lots(3.6, 0.85 * 241_800 * (1 + 0.65 * 1.9 / zc.QCAP_T))
    assert len(part) == 2


def test_no_post_by_default():
    calls = []
    orig = zc.zerog_factory.post_actions
    zc.zerog_factory.post_actions = lambda k, a: calls.append(k) or (200, {})
    try:
        old = spacerace.HOLD
        for hold, execute in ((True, True), (False, False), (True, False)):
            spacerace.HOLD = hold
            with contextlib.redirect_stdout(io.StringIO()):
                assert zc.main(['sell', '--tonnes', '1.8', '--bid-usd-per-t', '230000'] + (['--execute'] if execute else [])) == 0
        assert calls == []
        spacerace.HOLD = False
        with contextlib.redirect_stdout(io.StringIO()):
            zc.main(['sell', '--tonnes', '1.8', '--bid-usd-per-t', '230000', '--execute'])
        assert calls == [zc.sell_key(0), zc.sell_key(1)]
    finally:
        spacerace.HOLD = old
        zc.zerog_factory.post_actions = orig


if __name__ == '__main__':
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn()
            n += 1
    print(f'{n} passed')
