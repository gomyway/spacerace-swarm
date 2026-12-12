"""Stdlib Space Race HTTP client. Live actions only with execute=True."""
import gzip
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://space-race.durableintel.com"
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SCHEMA_PATH = os.path.join(_ROOT, "docs", "schema-actions.json")
RETRY_STATUS = {429, 502, 503, 504}
BACKOFF = (0.35, 0.8, 1.6)  # protocol.md §2


class ApiError(Exception):
    def __init__(self, status, body, path=""):
        self.status, self.body, self.path = status, body, path
        err = body.get("error") if isinstance(body, dict) else body
        super().__init__(f"HTTP {status} {path}: {err} {body if isinstance(body, dict) else ''}".strip())


_SCHEMA = None


def action_specs():
    """{kind: {"required": set, "fields": set}} from docs/schema-actions.json."""
    global _SCHEMA
    if _SCHEMA is None:
        with open(_SCHEMA_PATH) as f:
            acts = json.load(f)["actions"]
        _SCHEMA = {a["kind"]: {"required": set(a["required"]), "fields": set(a["fields"]) | {"kind"}} for a in acts}
    return _SCHEMA


def validate_actions(actions):
    """Raise ValueError listing every problem (server is deny_unknown_fields, 1..=64 per batch)."""
    if not isinstance(actions, list) or not 1 <= len(actions) <= 64:
        raise ValueError("actions must be a list of 1..64 actions")
    specs, errs = action_specs(), []
    for i, a in enumerate(actions):
        kind = a.get("kind") if isinstance(a, dict) else None
        if kind not in specs:
            errs.append(f"[{i}] unknown kind {kind!r}")
            continue
        missing = specs[kind]["required"] - a.keys()
        unknown = a.keys() - specs[kind]["fields"]
        if missing:
            errs.append(f"[{i}] {kind}: missing {sorted(missing)}")
        if unknown:
            errs.append(f"[{i}] {kind}: unknown fields {sorted(unknown)}")
    if errs:
        raise ValueError("; ".join(errs))
    return actions


def idempotency_key(actions, salt=""):
    """Deterministic: same actions (+salt, e.g. a tick or plan step) -> same key."""
    canon = json.dumps(actions, sort_keys=True, separators=(",", ":"))
    return "idk-" + hashlib.sha256((salt + "|" + canon).encode()).hexdigest()[:32]


class Client:
    def __init__(self, token=None, base_url=BASE_URL, opener=None, sleep=time.sleep):
        self.token = token or os.environ.get("SPACERACE_API_TOKEN")
        if not self.token:
            raise RuntimeError("set SPACERACE_API_TOKEN")
        self.base_url = base_url.rstrip("/")
        self._open = opener or urllib.request.urlopen  # injectable for tests
        self._sleep = sleep

    def request(self, method, path, body=None, params=None, retry=True):
        url = self.base_url + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {self.token}", "Accept-Encoding": "gzip",
                   "Accept": "application/json", "X-Spacerace-Source": "custom"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        attempts = len(BACKOFF) + 1 if retry else 1
        for n in range(attempts):
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with self._open(req, timeout=30) as r:
                    return _decode(r.read(), r.headers.get("Content-Encoding"))
            except urllib.error.HTTPError as e:
                status, payload = e.code, _decode(e.read(), e.headers.get("Content-Encoding") if e.headers else None)
                if status in RETRY_STATUS and n + 1 < attempts:
                    ra = e.headers.get("Retry-After") if e.headers else None
                    self._sleep(max(float(ra or 0), BACKOFF[n]))
                    continue
                raise ApiError(status, payload, path) from None
            except (urllib.error.URLError, ConnectionError, TimeoutError):
                if n + 1 < attempts:
                    self._sleep(BACKOFF[n])
                    continue
                raise

    def get(self, path, **params):
        return self.request("GET", path, params=params or None)

    def whoami(self):
        return self.get("/v1/company/whoami")

    def ws_ticket(self):
        return self.request("POST", "/v1/company/ws-ticket")  # $0, safe to retry

    def post_actions(self, actions, execute=False, key=None, salt=""):
        """Dry-run (default) returns the validated payload. execute=True POSTs it (LIVE)."""
        validate_actions(actions)
        payload = {"actions": actions, "idempotency_key": key or idempotency_key(actions, salt)}
        if not execute:
            return payload
        # retry is safe only because payload always carries a deterministic idempotency_key
        return self.request("POST", "/v1/company/actions", body=payload)


def _decode(raw, encoding):
    if encoding == "gzip" or raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")


if __name__ == "__main__":
    print(json.dumps(Client().whoami(), indent=2))
