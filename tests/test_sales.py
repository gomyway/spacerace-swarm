"""spacerace.sales: accept only proposals to us, for listed items, at or above price. Offline."""
import unittest

from spacerace.sales import decide, run


class FakeClient:
    def __init__(self, contracts):
        self.contracts, self.posted = contracts, []

    def request(self, method, path, params=None, json=None):
        assert (method, path) == ('GET', '/v1/p2p/contracts')
        return 200, {'contracts': self.contracts}

    def post_actions(self, body):
        self.posted.append(body)
        return 200, {'ok': True}


OK = {'id': 'ct-1', 'status': 'proposed', 'counterparty_id': 'co-36906', 'payment': 9000.0,
      'terms': {'kind': 'software_license', 'program_id': 'gnc-38215'}}


class SalesTest(unittest.TestCase):
    def test_decide(self):
        self.assertEqual(decide(OK)[0], 'ct-1')
        for bad in (dict(OK, payment=8999), dict(OK, counterparty_id='co-1'), dict(OK, status='active'),
                    dict(OK, terms={'kind': 'haulage'}), dict(OK, terms={'kind': 'software_license', 'program_id': 'gnc-1'})):
            self.assertIsNone(decide(bad)[0], bad)
        self.assertEqual(decide({'contract_id': 'ct-2', 'state': 'Proposed', 'counterparty': 'co-36906', 'payment': 6000,
                                 'terms': {'kind': 'blueprint_license', 'blueprint_id': 'bp-37404'}})[0], 'ct-2')

    def test_run_accepts_once_and_dry_run_posts_nothing(self):
        c = FakeClient([OK, dict(OK, id='ct-9', payment=1)])
        run(c, once=True)
        self.assertEqual(c.posted, [])
        class Stop(Exception):
            pass

        def sleep(_):
            if c.posted:          # stop after the first live poll that accepted something
                raise Stop
        with self.assertRaises(Stop):
            run(c, sleep=sleep)
        with self.assertRaises(Stop):
            run(c, sleep=sleep)   # a fresh run re-sends ct-1: the server dedups on the same idempotency key
        self.assertEqual([b['actions'][0]['contract_id'] for b in c.posted], ['ct-1', 'ct-1'])   # never ct-9 (underpaid)


if __name__ == '__main__':
    unittest.main()
