# CONTRACTS.md: ancientscience Space Race MVP

Team **ancientscience** (company co-36906), home spaceport **earth_woomera** (Woomera Range Complex, lat -30.955, lon 136.532, launch azimuth corridor -15 to 185 deg). Match server https://space-race.durableintel.com. Docs: /docs/protocol, /docs/physics, /docs/flight-vm, /docs/actions, and /SKILL.md.

**MVP goal: first Earth orbit by the deterministic daemon**, then booster recovery. The pieces are: the stream persisted, a flight program that passes the twin, a mission state machine, and a fuel order. Then the integration daemon flies `asm_starter_lifter_1` to LEO.

This file and `check.py` are the contract and the oracle. Tracks never edit them: propose a change to the owner instead. Each track works only in its own files, listed below.

## 1. Hard rules

- **Secrets.** The team token is read from the env var `SPACERACE_API_TOKEN`, or else from the file `~/.spacerace_team_token`. It is never written to git, logs or fixtures. The base URL comes from `SPACERACE_API_URL`, default https://space-race.durableintel.com.
- **No match-server writes from tracks.** Only `spacerace/control.py` (infra) posts `/v1/company/actions`, and only from the daemon. Track code and tests never call the network: inject an HTTP function and stub it.
- **No game operation by chat.** LLMs propose `directives` rows only. Following the /docs/skill anti-autopilot contract, a human or a rule approves them.
- **Python 3.11+ standard library**, plus `websockets` and `requests` only in `spacerace/client.py` and `spacerace/stream.py`. `check.py` must pass with the standard library alone.
- **Caps (/docs/actions section 1).** A batch holds at most 64 actions. A spot_trade is at most 500 t, with at most 32 orders. An RFP bid is 35 to 100 percent of the ceiling. Consortium `share_bps` sum to 10000.

## 2. DB (spacerace/schema.sql, spacerace/db.py: seeded, shared, do not change)

| Table | Writer | Notes |
|---|---|---|
| stream_cursor, stream_packets, company_snapshots, receipts | infra (ingest) | key (stream_epoch, seq) |
| action_batches | infra (control) | one row per idempotency_key |
| programs | gnc | flight program sources and twin results |
| missions, decisions_log | agents | state machine and LLM log |
| directives | agents and economy propose, a human or rule approves, control marks executed | the only channel from strategy to actions |

## 3. Track interfaces (the oracle imports exactly these)

### Track infra (branch track/infra; files spacerace/ingest.py, control.py, status.py, client.py, stream.py, daemon.py)
- `ingest.apply_packets(conn, packets) -> list[dict]` stores each packet `{stream_epoch, seq, tick, kind, payload}` in stream_packets, deduplicated by (stream_epoch, seq), and updates stream_cursor. A `hello` packet whose stream_epoch differs from the stored one resets the cursor to (new epoch, 0). It returns the backfill requests for gaps: `[{"after_seq": last_contiguous_seq, "limit": n}]` with 1 <= n <= 1000. An `action_receipt` packet's payload `{idempotency_key, action_index, ok}` is also written to receipts.
- `control.idempotency_key(ref_id, step_name, target_tick) -> str` is deterministic, with no clock and no randomness.
- `control.dispatch(conn, post, ref_id, step_name, target_tick, actions) -> dict`. Here `post(body) -> (http_status, json)`, and body = `{"idempotency_key", "actions"}`. It writes one action_batches row. A second call with the same (ref_id, step_name, target_tick) does not POST again and returns the stored row. More than 64 actions raises ValueError.
- `status.status(conn) -> dict` with the keys tick, cash_usd, stream_epoch, last_seq and open_missions.
- `client.py` is the REST client (token as above) and `stream.py` is the live WS ingestor (ticket, after_seq, backfill via GET /v1/company/stream). `daemon.py` is the 1 s loop that executes approved directives and mission steps through control.dispatch. These need no oracle; integration comes after merge.

### Track gnc (branch track/gnc; files spacerace/vm_lint.py, twin.py, astro.py, programs/ascent_v1.py)
- `vm_lint.lint(source) -> list[str]` returns the problems against the /docs/flight-vm grammar and limits; [] means OK. The source is at most 24576 bytes.
- `twin.simulate_ascent(source, seed, blueprint_id="bp_starter_lifter_mk1") -> dict` with the keys periapsis_km, apoapsis_km, eccentricity, max_q_kpa and seco (bool). It is a 0.5 s RK4 twin per /docs/physics, deterministic per seed, with seed-driven dispersions.
- `programs/ascent_v1.py` holds `def step(telem, mem)`, the flight program for upload. It must meet the ascent success criteria: periapsis >= 145 km, eccentricity < 0.22, explicit SECO (throttle 0.0), and max Q within the blueprint limit (54 kPa).
- `astro.launch_azimuth(lat_deg, incl_deg) -> float` in degrees. It raises ValueError when incl < |lat|.

### Track agents (branch track/agents; files spacerace/missions.py, strategist.py)
- `missions.STATES = ["PLANNED","FUELED","AWAITING_WEATHER","LAUNCHED","IN_TRANSIT","ARRIVED","DEPLOYED"]`.
- `missions.VERIFY` is a dict that maps each state after PLANNED to the stream packet kind (from /docs/protocol) that verifies it.
- `missions.advance(conn, mission_id, packets) -> str` moves the mission through STATES only when the verifying packet for the next state is present, in order, and writes missions.state and history. It returns the new state.
- `strategist.propose(conn, llm) -> list[str]` reads only DB tables, calls `llm(prompt) -> str` (injected; Claude at runtime) and writes only `directives` rows with status 'proposed'. It returns their ids and never writes action_batches.

### Track economy (branch track/economy; file spacerace/economy.py)
- `economy.fuel_order(catalog, blueprint_id="bp_starter_lifter_mk1") -> list[dict]` returns the spot_trade actions `{kind:"spot_trade", node_id:"earth", commodity, delta_tonnes}` that fully fuel the blueprint (quickstart: 415 t LOX, 91 t LCH4, 16 t LH2). Each order is at most 500 t, with at most 32 orders.
- `economy.rfp_bid(ceiling_usd, aggressiveness) -> float` stays within 35 to 100 percent of the ceiling for aggressiveness in [0, 1].
- `economy.consortium_shares(weights: dict) -> dict` returns integer share_bps summing to 10000.
- `economy.fuel_cost(catalog, order) -> float` prices the order from catalog spot_prices_earth, times the home propellant_cost_mult (0.94).

## 4. Tests

`python3 check.py --track <infra|gnc|agents|economy>` gates each track's merge to main. `fixtures/` holds live captures from 2026-12-12: whoami, catalog, schema and openapi.
