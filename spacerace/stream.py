"""Live WebSocket ingestor (CONTRACTS.md section 3, infra).

POST /v1/company/ws-ticket, connect to /ws/company/stream with after_seq from stream_cursor, feed every
packet to ingest.apply_packets, and recover gaps and stream_lagged through GET /v1/company/stream.
A hello with a new stream_epoch resets the cursor (ingest does the reset). `websockets` is imported
only when no connect function is injected.
"""
import json
import logging
import os
import time
from urllib.parse import urlencode

from spacerace import db, ingest

DEFAULT_DB = os.path.join('data', 'spacerace.sqlite')
MAX_LIMIT = 1000
MAX_PAGES = 200

log = logging.getLogger(__name__)


def open_db(path=DEFAULT_DB):
    """The shared SQLite file; its directory (./data by default) is created on demand."""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    return db.connect(path)


def cursor(conn):
    row = conn.execute('SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1').fetchone()
    return (row[0], row[1]) if row else (None, 0)


def _norm(p, epoch):
    """A packet in the apply_packets shape {stream_epoch, seq, tick, kind, payload}."""
    p = dict(p)
    kind = p.get('kind') or p.get('type')
    if 'payload' in p:
        payload = p['payload']
    else:
        payload = {k: v for k, v in p.items() if k not in ('stream_epoch', 'seq', 'tick', 'kind', 'type')}
    e = p.get('stream_epoch')
    if e is None and isinstance(payload, dict):
        e = payload.get('stream_epoch')
    return {'stream_epoch': epoch if e is None else e, 'seq': p.get('seq', 0), 'tick': p.get('tick'),
            'kind': kind, 'payload': payload}


def _ws_connect(url):
    from websockets.sync.client import connect
    return connect(url, open_timeout=15, max_size=2 ** 24)


class Ingestor:
    def __init__(self, conn, client, connect=None):
        self.conn = conn
        self.client = client
        self._connect = connect or _ws_connect
        self.epoch = cursor(conn)[0]

    def apply(self, raw_packets, epoch=None):
        packets = []
        for p in raw_packets:
            n = _norm(p, self.epoch if epoch is None else epoch)
            if n['kind'] is None or n['stream_epoch'] is None or 'seq' not in p:
                continue
            packets.append(n)
            if n['kind'] == 'hello':
                self.epoch = n['stream_epoch']
        if not packets:
            return []
        self.epoch = packets[-1]['stream_epoch']
        return ingest.apply_packets(self.conn, packets)

    def backfill(self, requests, follow=False):
        """GET /v1/company/stream for each request until no gaps remain (bounded by MAX_PAGES).

        follow=True keeps paging from the cursor while pages come back full (stream_lagged recovery)."""
        pages = 0
        while requests and pages < MAX_PAGES:
            req = requests.pop(0)
            pages += 1
            status, body = self.client.get_stream(req['after_seq'], req.get('limit', MAX_LIMIT))
            if status != 200 or not isinstance(body, dict):
                log.warning('backfill after_seq=%s: HTTP %s', req['after_seq'], status)
                return
            got = body.get('packets') or body.get('items') or []
            gaps = self.apply(got, epoch=body.get('stream_epoch'))
            last = max((int(p.get('seq', 0)) for p in got), default=None)
            if gaps:
                requests = gaps
            elif follow and last is not None and len(got) >= req.get('limit', MAX_LIMIT):
                requests = [{'after_seq': cursor(self.conn)[1], 'limit': MAX_LIMIT}]

    def catch_up(self):
        """Backfill from the cursor (stream_lagged, or on reconnect)."""
        self.backfill([{'after_seq': cursor(self.conn)[1], 'limit': MAX_LIMIT}], follow=True)

    def handle(self, message):
        p = json.loads(message) if isinstance(message, (str, bytes)) else message
        if isinstance(p, list):
            gaps = self.apply(p)
        elif (p.get('kind') or p.get('type')) == 'stream_lagged':
            log.info('stream_lagged: backfilling from seq %s', cursor(self.conn)[1])
            self.catch_up()
            return
        else:
            gaps = self.apply([p])
        if gaps:
            self.backfill(gaps)

    def run_once(self):
        ticket = self.client.ws_ticket()['ticket']
        after = cursor(self.conn)[1]
        url = self.client.ws_url() + '?' + urlencode({'ticket': ticket, 'after_seq': after})
        with self._connect(url) as ws:
            for message in ws:
                self.handle(message)

    def run_forever(self, stop=None, backoff=1.0):
        while stop is None or not stop.is_set():
            try:
                self.run_once()
                backoff = 1.0
            except Exception as e:  # reconnect on any socket or HTTP failure; never log the ticket or token
                log.warning('stream disconnected: %s; reconnecting in %.0fs', type(e).__name__, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
