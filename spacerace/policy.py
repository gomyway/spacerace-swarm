"""One policy gate for every request a Client sends (issue #5; 21-agent autonomy review).

- GET: only the free paths below. /v1/company/telemetry and /state are metered (~$118k lost once, LESSONS.md).
- POST: /v1/company/actions and /v1/company/ws-ticket only. Test stands ($750/$2,000) need Client(allow_paid=True).
- Actions: while spacerace.HOLD is on, only $0, reversible-or-protective kinds go out; anything else (build, launch,
  fuel, trade, credit, bids, transfers, unknown kinds) is refused before the network.
- Kill switch: the file data/STOP (any teammate can `touch data/STOP`) refuses every action except the protective ones
  (repack, cancel_queued_command), so stopping the bots never stops a stow.
"""
import os

import spacerace

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
STOP_FILE = os.path.join(ROOT, 'data', 'STOP')

FREE_GET = ('/v1/catalog', '/v1/world', '/v1/public/catalog', '/v1/market/macro', '/v1/market/orderbook',
            '/v1/p2p/orderbook', '/v1/rfps', '/v1/p2p/listings', '/v1/p2p/contracts', '/v1/comms', '/v1/leaderboard',
            '/v1/event', '/v1/health', '/v1/company/whoami', '/v1/company/stream', '/v1/company/events',
            '/v1/openapi.json', '/v1/schema', '/v1/docs')
FREE_POST = ('/v1/company/actions', '/v1/company/ws-ticket')
PROTECTIVE = ('repack_assembly', 'cancel_queued_command')
SAFE_KINDS = PROTECTIVE + (  # $0 and allowed under HOLD
    'repair_assembly', 'scrap_assembly', 'deploy_kit', 'bind_site_autonomy', 'bind_flight_software',
    'upload_flight_software', 'upload_site_autonomy', 'delete_flight_software', 'delete_site_autonomy',
    'register_blueprint', 'delete_blueprint', 'design_parametric_vehicle', 'set_policy', 'publish_service_listing',
    'cancel_listing', 'accept_p2p_contract', 'set_utility_tariff', 'set_earth_pad_tariff', 'set_peering_policy',
    'send_comms', 'cancel_market_order', 'undock_assembly')


class PolicyError(ValueError):
    """Raised before any network call; control.dispatch's callers already treat ValueError as 'rejected'."""


def stopped():
    return os.path.exists(STOP_FILE)


def check_request(method, path, json=None, allow_metered=False, allow_paid=False):
    method = method.upper()
    if method == 'GET':
        if path not in FREE_GET and not allow_metered:
            raise PolicyError(f'GET {path} is not a free endpoint (pass allow_metered=True on purpose)')
        return
    if method == 'POST' and path in FREE_POST:
        if path == '/v1/company/actions':
            check_actions((json or {}).get('actions') or [])
        return
    if method == 'POST' and allow_paid:
        if stopped():
            raise PolicyError('data/STOP is present: paid requests refused')
        return
    raise PolicyError(f'{method} {path} refused by policy (paid or unknown; pass allow_paid=True on purpose)')


def check_actions(actions):
    kinds = [str((a or {}).get('kind')) for a in actions]
    if stopped():
        bad = [k for k in kinds if k not in PROTECTIVE]
        if bad:
            raise PolicyError(f'data/STOP is present: refusing {sorted(set(bad))} (only {list(PROTECTIVE)} go out)')
    if spacerace.HOLD:
        bad = [k for k in kinds if k not in SAFE_KINDS]
        if bad:
            raise PolicyError(f'HOLD is on: refusing paid/irreversible kinds {sorted(set(bad))}')
