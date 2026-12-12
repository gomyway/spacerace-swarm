"""Guard: keep every one of our off-Earth assemblies out of the wreck zone. Free ($0 stream + free actions only).

    python3 scripts/guard.py            # runs until Ctrl-C; one line per decision
    python3 scripts/guard.py --dry      # print what it would do, send nothing

Each tick it reads the newest telemetry_pulse from the free company stream. For an assembly off Earth:
  health < REPACK_AT (0.60) and >= 0.50  -> repack_assembly (needs >= 50%; the kit is inert and safe in orbit)
  health < 0.50                          -> repair_assembly (works only with a fabricator + parts at the node)
It never builds, buys, launches or deploys. Run it whenever we have anything in orbit (docs/LESSONS.md:
compute-sat-1 and tender-1 were lost because nothing repacked them in time).
"""
import argparse
import os
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fly  # noqa: E402

REPACK_AT = 0.60
FLOOR = 0.50


def newest_pulse(api):
    seq = api.get('/v1/company/whoami').get('stream_latest_seq', 0)
    pk = api.get(f'/v1/company/stream?after_seq={max(0, seq - 64)}&limit=200').get('packets') or []
    pulses = [p for p in pk if p.get('kind') == 'telemetry_pulse']
    return pulses[-1] if pulses else None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--dry', action='store_true')
    p.add_argument('--every', type=float, default=2.5, help='seconds between checks (1 tick = 2.5 s)')
    a = p.parse_args()
    api, acted = fly.Api(), {}
    print(f'guard: repack below {REPACK_AT:.0%}, repair below {FLOOR:.0%}; dry={a.dry}', flush=True)
    while True:
        try:
            pulse = newest_pulse(api)
            for x in (pulse or {}).get('data', {}).get('assemblies', []):
                node, h, aid = x.get('node_id') or '', x.get('health') or 0.0, x.get('assembly_id')
                if node.startswith('earth') or x.get('in_transit') or h <= 0.05:
                    continue
                kind = 'repack_assembly' if FLOOR <= h < REPACK_AT else 'repair_assembly' if h < FLOOR else None
                if not kind or time.time() - acted.get((aid, kind), 0) < 20:
                    continue
                acted[(aid, kind)] = time.time()
                print(f"tick {pulse.get('tick')} {x.get('label')} {aid} at {node} health {h:.2f} -> {kind}", flush=True)
                if not a.dry:
                    api.post('/v1/company/actions', {'idempotency_key': f'ancientscience-guard-{uuid.uuid4().hex[:10]}',
                                                     'actions': [{'kind': kind, 'assembly_id': aid}]})
        except Exception as e:  # network blips: keep guarding
            print('guard error:', str(e)[:160], flush=True)
        time.sleep(a.every)


if __name__ == '__main__':
    main()
