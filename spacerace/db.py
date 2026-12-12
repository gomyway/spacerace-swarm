"""The shared SQLite DB: connect(path) returns a connection with schema.sql applied (WAL)."""
import os
import sqlite3

SCHEMA = os.path.join(os.path.dirname(__file__), 'schema.sql')


def connect(path=':memory:'):
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    if path != ':memory:':
        conn.execute('PRAGMA journal_mode=WAL')
    with open(SCHEMA) as f:
        conn.executescript(f.read())
    return conn
