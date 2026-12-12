-- Shared DB contract (CONTRACTS.md section 2). One writer per table; never change a column without a CONTRACTS.md change.
CREATE TABLE IF NOT EXISTS stream_cursor (id INTEGER PRIMARY KEY CHECK (id = 1), stream_epoch INTEGER NOT NULL, last_seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS stream_packets (stream_epoch INTEGER NOT NULL, seq INTEGER NOT NULL, tick INTEGER, kind TEXT NOT NULL,
    payload TEXT NOT NULL, received_at REAL, PRIMARY KEY (stream_epoch, seq));
CREATE TABLE IF NOT EXISTS company_snapshots (tick INTEGER PRIMARY KEY, cash_usd REAL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS action_batches (idempotency_key TEXT PRIMARY KEY, ref_id TEXT NOT NULL, step_name TEXT NOT NULL,
    target_tick INTEGER NOT NULL, actions TEXT NOT NULL, http_status INTEGER, deduplicated INTEGER, response TEXT, posted_at REAL);
CREATE TABLE IF NOT EXISTS receipts (idempotency_key TEXT NOT NULL, action_index INTEGER NOT NULL, ok INTEGER, payload TEXT NOT NULL,
    tick INTEGER, PRIMARY KEY (idempotency_key, action_index));
CREATE TABLE IF NOT EXISTS missions (mission_id TEXT PRIMARY KEY, state TEXT NOT NULL, assembly_id TEXT, destination TEXT,
    history TEXT NOT NULL DEFAULT '[]', updated_tick INTEGER);
CREATE TABLE IF NOT EXISTS programs (program_id TEXT PRIMARY KEY, phase TEXT NOT NULL, source TEXT NOT NULL, lint_ok INTEGER,
    twin_pass_rate REAL, created_at REAL);
CREATE TABLE IF NOT EXISTS directives (directive_id TEXT PRIMARY KEY, kind TEXT NOT NULL, params TEXT NOT NULL, proposed_by TEXT NOT NULL,
    created_tick INTEGER, expires_tick INTEGER, status TEXT NOT NULL DEFAULT 'proposed', approved_by TEXT, result_ref TEXT);
CREATE TABLE IF NOT EXISTS decisions_log (id INTEGER PRIMARY KEY AUTOINCREMENT, tick INTEGER, agent TEXT NOT NULL, summary TEXT NOT NULL,
    cost_usd REAL, payload TEXT);
