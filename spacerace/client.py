"""REST client for the match server (CONTRACTS.md sections 1 and 3, infra).

The token comes from SPACERACE_API_TOKEN, else ~/.spacerace_team_token; it is never logged or printed.
The base URL comes from SPACERACE_API_URL (default https://space-race.durableintel.com).
A 429 is retried after its Retry-After seconds. `requests` is imported only when no session is injected.
"""
import logging
import os
import time

DEFAULT_URL = 'https://space-race.durableintel.com'
TOKEN_ENV = 'SPACERACE_API_TOKEN'
URL_ENV = 'SPACERACE_API_URL'
TOKEN_FILE = os.path.join('~', '.spacerace_team_token')

log = logging.getLogger(__name__)


def load_token(env=None, path=None):
    env = os.environ if env is None else env
    token = (env.get(TOKEN_ENV) or '').strip()
    if token:
        return token
    path = os.path.expanduser(path or TOKEN_FILE)
    try:
        with open(path) as f:
            token = f.read().strip()
    except FileNotFoundError:
        token = ''
    if not token:
        raise RuntimeError(f'no team token: set {TOKEN_ENV} or write {TOKEN_FILE}')
    return token


def base_url(env=None):
    env = os.environ if env is None else env
    return (env.get(URL_ENV) or DEFAULT_URL).rstrip('/')


def _retry_after(resp, default=1.0):
    try:
        return max(0.0, float(resp.headers.get('Retry-After', default)))
    except (TypeError, ValueError):
        return default


class Client:
    def __init__(self, token=None, url=None, session=None, sleep=time.sleep, max_retries=5, timeout=15.0,
                 allow_metered=False, allow_paid=False):
        self._token = token if token is not None else load_token()
        self.url = (url or base_url()).rstrip('/')
        if session is None:
            import requests
            session = requests.Session()
        self._session = session
        self._sleep = sleep
        self.max_retries = max_retries
        self.timeout = timeout
        self.allow_metered, self.allow_paid = allow_metered, allow_paid  # spacerace/policy.py: off by default

    def __repr__(self):
        return f'Client(url={self.url!r})'

    def request(self, method, path, params=None, json=None):
        """Returns (http_status, body); body is the decoded JSON or None. Every request passes spacerace.policy first."""
        from spacerace import policy
        policy.check_request(method, path, json, self.allow_metered, self.allow_paid)
        headers = {'Authorization': f'Bearer {self._token}', 'Accept': 'application/json'}
        for attempt in range(self.max_retries + 1):
            resp = self._session.request(method, self.url + path, params=params, json=json,
                                         headers=headers, timeout=self.timeout)
            if resp.status_code == 429 and attempt < self.max_retries:
                wait = _retry_after(resp)
                log.warning('%s %s: 429, retrying in %.1fs', method, path, wait)
                self._sleep(wait)
                continue
            try:
                body = resp.json()
            except ValueError:
                body = None
            return resp.status_code, body
        raise AssertionError('unreachable')

    def ws_ticket(self):
        status, body = self.request('POST', '/v1/company/ws-ticket')
        if status != 200 or not isinstance(body, dict) or not body.get('ticket'):
            raise RuntimeError(f'ws-ticket failed: HTTP {status}')
        return body

    def get_stream(self, after_seq, limit=1000):
        limit = max(1, min(1000, int(limit)))
        return self.request('GET', '/v1/company/stream', params={'after_seq': max(0, int(after_seq)), 'limit': limit})

    def post_actions(self, body):
        """The post(body) -> (status, json) that control.dispatch takes. Only the daemon passes it."""
        return self.request('POST', '/v1/company/actions', json=body)

    def ws_url(self, path='/ws/company/stream'):
        if self.url.startswith('https://'):
            return 'wss://' + self.url[len('https://'):] + path
        if self.url.startswith('http://'):
            return 'ws://' + self.url[len('http://'):] + path
        return self.url + path
