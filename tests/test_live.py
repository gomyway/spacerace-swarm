"""The live strategist only reads free endpoints and only writes proposals (no network: HTTP and Claude stubbed)."""
import argparse
import json
import os
import tempfile
import unittest

from spacerace import live, status_server as ss

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')


def _fixture(name):
    with open(os.path.join(ROOT, 'fixtures', name)) as f:
        return json.load(f)


class LiveStrategistTest(unittest.TestCase):
    def setUp(self):
        self.asked, self.prompts = [], []
        with open(os.path.join(ROOT, 'fixtures', 'stream-sample.jsonl')) as f:
            packets = [json.loads(x) for x in f if x.strip()]
        docs = {'/v1/company/whoami': {'company_id': 'co-36906', 'name': 'ancientscience', 'tick': 1326,
                                       'cash_usd': 3457690.35, 'net_economic_value': 3500000.0},
                '/v1/company/stream': {'packets': packets, 'latest_seq': 10 ** 9, 'has_more': False},
                '/v1/catalog': _fixture('v1_catalog.json'),
                '/v1/market/macro': {'sectors': {'beamed_energy': {'clearing_price_usd': 360.0}}},
                '/v1/leaderboard': {'leaderboard': [{'rank': 7, 'score': {'company_id': 'co-36906',
                                                                           'net_economic_value': 3500000.0}}]}}

        def get(path, params=None):
            self.asked.append(path)
            return 200, docs[path]
        self.get = get
        self.out = os.path.join(tempfile.mkdtemp(), 'strategist', 'proposals.jsonl')
        self.notes = os.path.join(os.path.dirname(os.path.dirname(self.out)), 'notes.txt')
        with open(self.notes, 'w') as f:
            f.write('beam_site_v1 failed two stands on the instruction budget')
        self.args = argparse.Namespace(every_ticks=20, once=True, no_llm=False, out=self.out, model=live.MODEL,
                                       notes=self.notes,
                                       max_tokens=live.MAX_TOKENS, poll_s=0)

    def llm(self, reply):
        def ask(system, user):
            self.prompts.append(user)
            return reply
        return ask

    def test_free_reads_in_proposals_out_and_nothing_else(self):
        reply = json.dumps({'proposals': [
            {'rank': 2, 'action': 'Hold the beam launch until leo_return is inside the window', 'reason': 'risk', 'cost_usd': 0},
            {'rank': 1, 'action': 'Keep the spend hold on', 'reason': 'preflight fails', 'cost_usd': 0, 'status': 'approved'},
            {'rank': 3, 'action': '', 'reason': 'empty action is dropped'}, 'not a proposal',
            {'rank': 4, 'action': 'Build lifter-2', 'reason': 'tender', 'cost_usd': 250000},
            {'rank': 5, 'action': 'A fourth one is cut', 'reason': 'max three', 'cost_usd': 1}]})
        lines = live.run(self.args, get=self.get, llm=self.llm('Here you go: ' + reply), sleep=lambda s: None,
                         say=lambda m: None)
        self.assertTrue(self.asked and set(self.asked) <= set(live.FREE), self.asked)
        with open(self.out) as f:
            written = [json.loads(x) for x in f]
        self.assertEqual(written, lines)
        self.assertEqual([(p['rank'], p['action'], p['status']) for p in written],
                         [(1, 'Keep the spend hold on', 'proposed'),
                          (2, 'Hold the beam launch until leo_return is inside the window', 'proposed'),
                          (3, 'Build lifter-2', 'proposed')])
        snap = json.loads(self.prompts[0].split('\n')[1])
        self.assertEqual((snap['cash_usd'], snap['rank'], snap['pending_launches'][0]['kit']), (3457690.35, 7, 'beam'))
        self.assertIn('leo_return', snap['nodes'])
        self.assertIn('beam_site_v1 failed two stands on the instruction budget', self.prompts[0])
        # the status server shows the same lines, still only as proposals
        col = ss.Collector(source='test')
        self.assertEqual(col.tail_strategist(self.out), 3)
        st = col.status()['strategist']
        self.assertEqual([p['id'] for p in st['proposals']], ['t1326-1', 't1326-2', 't1326-3'])
        self.assertIn('Build lifter-2', ss.render_html(col.status()))

    def test_metered_paths_refused_and_a_bad_answer_writes_nothing(self):
        guarded = live.free_get(self.get)
        for path in ('/v1/company/state', '/v1/company/telemetry', '/v1/company/actions', '/v1/stands/run'):
            with self.assertRaises(PermissionError):
                guarded(path)
        self.assertEqual(self.asked, [])
        self.assertEqual(live.run(self.args, get=self.get, llm=self.llm('I cannot decide'), sleep=lambda s: None,
                                  say=lambda m: None), [])
        self.assertFalse(os.path.exists(self.out))


if __name__ == '__main__':
    unittest.main()
