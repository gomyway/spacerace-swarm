"""python3 -m tests.test_client  (unit, no network). Add --live for a read-only whoami."""
import gzip
import io
import json
import sys
import urllib.error

from sr.client import ApiError, Client, idempotency_key, validate_actions


class FakeResp(io.BytesIO):
    def __init__(self, body, gz=False):
        raw = json.dumps(body).encode()
        super().__init__(gzip.compress(raw) if gz else raw)
        self.headers = {"Content-Encoding": "gzip"} if gz else {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def http_err(code, body, headers=None):
    return urllib.error.HTTPError("u", code, "x", headers or {}, io.BytesIO(json.dumps(body).encode()))


def fake_opener(responses, seen):
    def op(req, timeout=None):
        seen.append(req)
        r = responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    return op


def main():
    # validation
    ok = [{"kind": "build_assembly", "blueprint_id": "bp_starter_lifter_mk1", "node_id": "earth_woomera"}]
    assert validate_actions(ok) is ok
    for bad, msg in [([{"kind": "nope"}], "unknown kind"),
                     ([{"kind": "build_assembly", "node_id": "x"}], "missing ['blueprint_id']"),
                     ([dict(ok[0], bogus=1)], "unknown fields ['bogus']"),
                     ([], "1..64"), (ok * 65, "1..64")]:
        try:
            validate_actions(bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError as e:
            assert msg in str(e), e

    # idempotency key deterministic, order-insensitive within dicts, salt-sensitive
    k = idempotency_key(ok)
    assert k == idempotency_key([{"node_id": "earth_woomera", "blueprint_id": "bp_starter_lifter_mk1", "kind": "build_assembly"}])
    assert k != idempotency_key(ok, salt="tick-9") and k.startswith("idk-")

    # dry-run never touches the network
    seen = []
    c = Client("sr-test", opener=fake_opener([], seen), sleep=lambda s: None)
    p = c.post_actions(ok)
    assert p == {"actions": ok, "idempotency_key": k} and seen == []

    # GET: auth + gzip + params
    c = Client("sr-test", opener=fake_opener([FakeResp({"a": 1}, gz=True)], seen), sleep=lambda s: None)
    assert c.get("/v1/company/stream", after_seq=5) == {"a": 1}
    r = seen[-1]
    assert r.get_header("Authorization") == "Bearer sr-test" and r.get_header("Accept-encoding") == "gzip"
    assert r.full_url.endswith("/v1/company/stream?after_seq=5") and r.get_method() == "GET"

    # 429 retried (honours Retry-After), then success
    sleeps, seen = [], []
    c = Client("sr-test", opener=fake_opener([http_err(429, {"error": "rate_limited"}, {"Retry-After": "1"}),
                                              FakeResp({"ok": True})], seen), sleep=sleeps.append)
    assert c.whoami() == {"ok": True} and sleeps == [1.0] and len(seen) == 2

    # 402 / 400 not retried, error body surfaced
    for code in (402, 400):
        seen = []
        c = Client("sr-test", opener=fake_opener([http_err(code, {"error": "e%d" % code})], seen), sleep=lambda s: None)
        try:
            c.whoami()
            raise AssertionError("no raise")
        except ApiError as e:
            assert e.status == code and e.body == {"error": "e%d" % code} and len(seen) == 1

    # 503 exhausts retries
    seen = []
    c = Client("sr-test", opener=fake_opener([http_err(503, {})] * 4, seen), sleep=lambda s: None)
    try:
        c.whoami()
        raise AssertionError("no raise")
    except ApiError as e:
        assert e.status == 503 and len(seen) == 4

    # execute=True POSTs the same payload (fake transport)
    seen = []
    c = Client("sr-test", opener=fake_opener([FakeResp({"ok": True, "queued": 1})], seen), sleep=lambda s: None)
    assert c.post_actions(ok, execute=True)["queued"] == 1
    assert seen[0].get_method() == "POST" and json.loads(seen[0].data) == p

    if "--live" in sys.argv:  # read-only $0 GET
        w = Client().whoami()
        print("live whoami:", w["company_id"], w["home_spaceport_id"], "tick", w["tick"], "seq", w["stream_latest_seq"])
    print("test_client OK")


if __name__ == "__main__":
    main()
