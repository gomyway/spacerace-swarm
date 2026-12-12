"""Zero-g kits in scripts/preflight.py: costs, site, tender waiver, lump gate, capsule reentry gate. Offline."""
import json, os, sys, tempfile
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
import preflight as pf

assert pf.COST_USD['zerog'] == 155_000 and pf.COST_USD['capsule'] == 426_000
assert pf.SITE['zerog'] == 'zerog_site_v1'

# tender waiver for the lump at the freeflyer, not elsewhere
assert pf.check_repair('zerog', 'leo_freeflyer', [])[0][1]
assert not pf.check_repair('zerog', 'leo_return', [])[0][1]

# lump gate: 20 ticks at 34.5% -> wear 0.147, P(kill) 3.9% -> PASS; 21 ticks -> wear 0.154 FAIL; 0 risk is real
ok = lambda c: all(x[1] for x in c)
assert ok(pf.check_lump(20, 34.5))
assert not ok(pf.check_lump(21, 34.5))
assert not pf.check_lump(30, 0.0)[1][1]          # P(kill) 5.8% > 5% even at 0 risk
assert pf.check_lump(30, 0.0)[0][1]              # wear 0.06 ok

# reentry readiness: real record has one 8.5 t row -> FAIL; two passing rows >= mass -> PASS; failed/light rows ignored
assert not pf.check_reentry(9.7)[0][1]
row = {'phase': 'atmospheric_reentry', 'ok': True, 'payload_t': 10.0}
assert pf.check_reentry(9.7, [row, dict(row)])[0][1]
assert not pf.check_reentry(9.7, [row, dict(row, ok=False)])[0][1]
assert not pf.check_reentry(9.7, [row, dict(row, payload_t=9.0)])[0][1]
assert pf.check_reentry(9.7, [row, dict(row, payload_t=0.0, entry_mass_t=9.7)])[0][1]   # entry_mass_t wins, even vs 0

# run(): site defaults per kit, capsule skips the site, cash gate uses the new costs
calls = []
pf.check_ascent = lambda: [('ascent', True, 'stub')]
pf.check_site = lambda s: calls.append(s) or [('site', True, s)]
cat = {'tick': 4100, 'recent_impacts': [], 'nodes': [{'id': 'leo_freeflyer', 'collision_risk_pct': 34.5,
       'orbital_debris_t': 0.0, 'orbital_elements': {'inc_deg': 28.5}}]}
with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
    json.dump(cat, f)
assert pf.run('zerog', 'leo_freeflyer', catalog=f.name, cash=1_998_000, assemblies=[]) and calls == ['zerog_site_v1']
assert not pf.run('zerog', 'leo_freeflyer', catalog=f.name, cash=1_998_000, assemblies=[], ticks=40)   # lump fails
assert not pf.run('zerog', 'leo_freeflyer', catalog=f.name, cash=1_600_000, assemblies=[])            # cash floor
assert not pf.run('capsule', 'leo_freeflyer', catalog=f.name, cash=1_998_000, assemblies=[])          # 1 stand only
assert calls == ['zerog_site_v1'] * 3
os.unlink(f.name)
print('test_preflight_zerog: all passed')
