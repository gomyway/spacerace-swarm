# ancientscience Space Race MVP

Contract: CONTRACTS.md. Oracle: `python3 check.py --track infra|gnc|agents|economy`.

Run on a Mac (token in `SPACERACE_API_TOKEN` or `~/.spacerace_team_token`; DB at `./data/spacerace.sqlite`):

    python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt && python3 -m spacerace.daemon

Offline tests (HTTP and WebSocket stubbed, no network): `python3 -m unittest tests.test_offline -v`

Paid stand runs ($2,000 flight / $750 autonomy) only through `python3 scripts/stand.py`: unit tests first, no duplicate requests, a small daily cap. Today's design and the cost rules: docs/DESIGN.md.
