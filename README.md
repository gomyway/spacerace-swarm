# ancientscience Space Race MVP

**Judges: start with [docs/JUDGES.md](docs/JUDGES.md)** (what we built, how to see it live, the honest scoreboard).

Contract: CONTRACTS.md. Oracle: `python3 check.py --track infra|gnc|agents|economy`.

Run on a Mac (token in `SPACERACE_API_TOKEN` or `~/.spacerace_team_token`; DB at `./data/spacerace.sqlite`):

    python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt && python3 -m spacerace.daemon

Offline tests (HTTP and WebSocket stubbed, no network): `python3 -m unittest tests.test_offline -v`

## Live status for judges (read-only)

    python3 -m spacerace.status_server            # http://127.0.0.1:8787/  (add --host 0.0.0.0 to share on the LAN)

`/` is one HTML page (auto-refresh 10 s), `/status` is the same as JSON (tick, cash, NEV, rank, our assemblies, market
prices, `leo_return` / `leo_freeflyer` risk and debris, the last 50 action receipts and events, the preflight results for
the pending launches (beam satellite, then tender)) and `/logs` is JSON lines, also appended to `logs/ops.jsonl`. GET only: any write gets 405.
It reads only the free endpoints (stream, whoami, leaderboard, market, catalog). Decisions of the repack guard
(`scripts/guard_v2.py`, `data/guard/log.jsonl`) appear on the page and in `/logs` as they are written. Offline replay, no token needed:
`python3 -m spacerace.status_server --fixture fixtures/stream-sample.jsonl`

## Guard (free, repack-first)

    python3 scripts/guard_v2.py --dry                 # decisions only; run one window before going live
    python3 scripts/guard_v2.py --operator <name>     # live: repack / repair / scrap own wrecks / cancel queued deploys

Alan's conservative guard (issue #5): stows on R1-R10, redeploys only with `--allow-deploy` and never under HOLD. It reads
the free stream and catalog only and refuses every other endpoint and action kind. Decisions: `data/guard/log.jsonl`.

## Tender mission (dry run by default)

    python3 scripts/tender_mission.py                 # prints every batch for the tender on a second lifter; sends nothing

`--execute --ok` flies it step by step (preflight gate, fuel + bind, launch, wait for arrival, scrap the lifter), each
step gated on its receipts from the free stream. It refuses while `spacerace.HOLD` is on, and it never deploys: the
tender stays a stowed kit until `guard_v2.py --allow-deploy` (Leo's OK).

## Live strategist (proposals only)

    python3 -m spacerace.live                         # every 20 ticks: free reads -> Claude -> 1-3 ranked proposals
    python3 -m spacerace.live --once --no-llm         # print the snapshot it would send; no Claude call

Needs `pip install anthropic` and `ANTHROPIC_API_KEY` (model `claude-fable-5-2`). The snapshot is built from free reads
only (whoami, stream, catalog, `/v1/market/macro`, leaderboard; every other path is refused before the network). Each
proposal is one JSON line in `data/strategist/proposals.jsonl` with status `proposed`, shown on the status page and in
`/status` under `strategist`. It never posts an action and never approves one: a human approves on issue #5.
