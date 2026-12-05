-- =====================================================================
-- gold-quant-app -- database schema (package 50)
--
-- Target dialect: PostgreSQL 13+.
-- SQLite compatibility: every table/column name and almost every type
-- below is also accepted by SQLite (SQLite is permissive about type
-- names). The only PostgreSQL-specific pieces are:
--   * BIGSERIAL primary keys  -> SQLite uses INTEGER PRIMARY KEY
--     AUTOINCREMENT (see the mirrored DDL inside app/db/store.py);
--   * the TimescaleDB hypertable calls at the bottom (commented out).
-- JSON payloads are stored as TEXT here so the same DDL runs on both
-- engines; in PostgreSQL production prefer JSONB for the columns
-- marked "-- JSONB in PG production".
--
-- Timestamps are stored in UTC. In PostgreSQL production you may switch
-- TIMESTAMP to TIMESTAMPTZ without changing any column name.
--
-- SECURITY: no password / API-key / token column exists anywhere in
-- this schema on purpose. MT5 credentials are read from the
-- environment / secret store at runtime; mt5_accounts.secret_ref only
-- holds the NAME of the env var / vault entry, never its value.
-- =====================================================================

-- ---------------------------------------------------------------------
-- Users & accounts
-- ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS users (
    id            BIGSERIAL PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    display_name  TEXT,
    password_hash TEXT,               -- hash only, never a plaintext password
    role          TEXT NOT NULL DEFAULT 'trader',   -- trader / admin / viewer
    is_active     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS mt5_accounts (
    id            BIGSERIAL PRIMARY KEY,
    user_id       BIGINT REFERENCES users (id),
    label         TEXT NOT NULL,                    -- e.g. 'paper-main', 'live-1'
    broker_server TEXT NOT NULL,                    -- e.g. 'Broker-Demo'
    login         TEXT NOT NULL,                    -- MT5 login id (identifier, not a secret)
    currency      TEXT NOT NULL DEFAULT 'USD',
    is_live       BOOLEAN NOT NULL DEFAULT FALSE,   -- paper/demo vs live isolation flag
    secret_ref    TEXT,                             -- env var / vault NAME only, never the value
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, broker_server, login)
);

CREATE INDEX IF NOT EXISTS idx_mt5_accounts_user
    ON mt5_accounts (user_id);

-- ---------------------------------------------------------------------
-- Strategy configuration (hot-updatable from the App)
-- ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS strategy_configs (
    id            BIGSERIAL PRIMARY KEY,
    user_id       BIGINT REFERENCES users (id),
    account_id    BIGINT REFERENCES mt5_accounts (id),  -- NULL = applies to all accounts
    strategy_key  TEXT NOT NULL,                    -- registry key, e.g. 'ema_atr_trend'
    magic         INTEGER NOT NULL,                 -- MT5 magic number (strategy isolation)
    symbol        TEXT NOT NULL DEFAULT 'XAUUSD',
    timeframe     TEXT NOT NULL DEFAULT 'M5',
    enabled       BOOLEAN NOT NULL DEFAULT FALSE,
    mode          TEXT NOT NULL DEFAULT 'paper',    -- paper / live
    params        TEXT NOT NULL DEFAULT '{}',       -- JSONB in PG production
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (strategy_key, magic, symbol, account_id)
);

CREATE INDEX IF NOT EXISTS idx_strategy_configs_magic
    ON strategy_configs (magic);
CREATE INDEX IF NOT EXISTS idx_strategy_configs_enabled
    ON strategy_configs (enabled);

-- ---------------------------------------------------------------------
-- Signals -> orders -> trades (the full audit chain)
-- ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS signals (
    id            BIGSERIAL PRIMARY KEY,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    strategy_key  TEXT,
    magic         INTEGER,
    symbol        TEXT NOT NULL DEFAULT 'XAUUSD',
    timeframe     TEXT,
    direction     INTEGER NOT NULL,                 -- 1 = long, -1 = short
    entry_price   DOUBLE PRECISION,
    sl_price      DOUBLE PRECISION,                 -- hard stop-loss (mandatory downstream)
    tp_price      DOUBLE PRECISION,
    confidence    DOUBLE PRECISION,                 -- 0..1, from the signal engine / AI gate
    reason        TEXT,                             -- human-readable signal rationale
    rr            DOUBLE PRECISION,                 -- planned risk:reward ratio
    status        TEXT NOT NULL DEFAULT 'new',      -- new / approved / rejected / sent / expired
    context       TEXT                              -- JSONB in PG production: indicator snapshot etc.
);

CREATE INDEX IF NOT EXISTS idx_signals_symbol_time
    ON signals (symbol, created_at);
CREATE INDEX IF NOT EXISTS idx_signals_magic_time
    ON signals (magic, created_at);
CREATE INDEX IF NOT EXISTS idx_signals_status
    ON signals (status);

CREATE TABLE IF NOT EXISTS orders (
    id            BIGSERIAL PRIMARY KEY,
    signal_id     BIGINT REFERENCES signals (id),
    account_id    BIGINT REFERENCES mt5_accounts (id),
    magic         INTEGER,
    symbol        TEXT NOT NULL DEFAULT 'XAUUSD',
    side          TEXT NOT NULL,                    -- buy / sell
    lot           DOUBLE PRECISION NOT NULL,
    price         DOUBLE PRECISION,
    sl_price      DOUBLE PRECISION,                 -- hard SL; order must be rejected without one
    tp_price      DOUBLE PRECISION,
    mode          TEXT NOT NULL DEFAULT 'dry_run',  -- dry_run / paper / live
    status        TEXT NOT NULL DEFAULT 'pending',  -- pending / sent / filled / rejected / failed
    broker_ticket TEXT,
    reject_reason TEXT,                             -- risk gate / broker rejection reason, if any
    raw_result    TEXT,                             -- JSONB in PG production: executor result echo
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (status IN ('rejected', 'failed') OR
           (lot > 0 AND lot <= 0.03 AND sl_price IS NOT NULL AND
            sl_price > 0 AND sl_price < 1e100 AND
            (price IS NULL OR (price > 0 AND price < 1e100 AND
             ((LOWER(side) = 'buy' AND sl_price < price) OR
              (LOWER(side) = 'sell' AND sl_price > price))))))
);

CREATE INDEX IF NOT EXISTS idx_orders_signal
    ON orders (signal_id);
CREATE INDEX IF NOT EXISTS idx_orders_magic_time
    ON orders (magic, created_at);
CREATE INDEX IF NOT EXISTS idx_orders_status
    ON orders (status);

CREATE TABLE IF NOT EXISTS trades (
    id            BIGSERIAL PRIMARY KEY,
    order_id      BIGINT REFERENCES orders (id),
    account_id    BIGINT REFERENCES mt5_accounts (id),
    magic         INTEGER,
    strategy_key  TEXT,
    symbol        TEXT NOT NULL DEFAULT 'XAUUSD',
    action        TEXT NOT NULL,                    -- buy / sell (entry side)
    entry_time    TIMESTAMP,
    exit_time     TIMESTAMP,
    entry_price   DOUBLE PRECISION,
    exit_price    DOUBLE PRECISION,
    lot           DOUBLE PRECISION,
    pnl           DOUBLE PRECISION,                 -- net pnl in account currency, costs included
    exit_reason   TEXT,                             -- sl / tp / signal_reverse / end_of_data / manual / panic
    broker_ticket TEXT
);

CREATE INDEX IF NOT EXISTS idx_trades_magic_exit
    ON trades (magic, exit_time);
CREATE INDEX IF NOT EXISTS idx_trades_symbol_exit
    ON trades (symbol, exit_time);

-- ---------------------------------------------------------------------
-- Append-only audit trail (signal / order / fill / reject / risk / ai)
-- ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS audit_logs (
    id            BIGSERIAL PRIMARY KEY,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    event_type    TEXT NOT NULL,                    -- signal / order / fill / reject / risk / ai / system
    actor         TEXT,                             -- system / auto_trader / user:<name> / ai:<provider>
    account_id    BIGINT,
    magic         INTEGER,
    symbol        TEXT,
    message       TEXT,
    payload       TEXT                              -- JSONB in PG production; credentials are scrubbed before write
);

CREATE INDEX IF NOT EXISTS idx_audit_type_time
    ON audit_logs (event_type, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_magic_time
    ON audit_logs (magic, created_at);

-- ---------------------------------------------------------------------
-- AI analyses (Codex / Muse / Grok / ... -- analysis only, never orders)
-- ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS ai_analyses (
    id            BIGSERIAL PRIMARY KEY,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    provider      TEXT NOT NULL,                    -- codex / Muse / grok / other
    model         TEXT,
    symbol        TEXT NOT NULL DEFAULT 'XAUUSD',
    timeframe     TEXT,
    prompt_hash   TEXT,                             -- hash of the context sent; the raw prompt is not required
    trend         TEXT,                             -- up / down / range / unknown
    confidence    DOUBLE PRECISION,                 -- 0..1
    risk_level    TEXT,                             -- low / medium / high
    advice        TEXT,                             -- hold / avoid / confirm / reduce_size ...
    summary       TEXT,
    raw_response  TEXT,
    latency_ms    INTEGER,
    tokens_used   INTEGER
);

CREATE INDEX IF NOT EXISTS idx_ai_symbol_time
    ON ai_analyses (symbol, created_at);
CREATE INDEX IF NOT EXISTS idx_ai_provider_time
    ON ai_analyses (provider, created_at);

-- ---------------------------------------------------------------------
-- Market data (time series)
--
-- TimescaleDB option (PostgreSQL only, run once after CREATE EXTENSION):
--   CREATE EXTENSION IF NOT EXISTS timescaledb;
--   SELECT create_hypertable('ticks', 'ts', if_not_exists => TRUE);
--   SELECT create_hypertable('ohlc',  'ts', if_not_exists => TRUE);
-- Without TimescaleDB these are plain tables and the indexes below
-- keep range queries fast enough for the app's scale.
-- ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS ticks (
    symbol        TEXT NOT NULL,
    ts            TIMESTAMP NOT NULL,
    bid           DOUBLE PRECISION NOT NULL,
    ask           DOUBLE PRECISION NOT NULL,
    last          DOUBLE PRECISION,
    volume        DOUBLE PRECISION,
    PRIMARY KEY (symbol, ts)
);

CREATE INDEX IF NOT EXISTS idx_ticks_ts
    ON ticks (ts);

CREATE TABLE IF NOT EXISTS ohlc (
    symbol        TEXT NOT NULL,
    timeframe     TEXT NOT NULL,                    -- M1 / M5 / M15 / H1 / H4 / D1
    ts            TIMESTAMP NOT NULL,               -- bar open time, UTC
    open          DOUBLE PRECISION NOT NULL,
    high          DOUBLE PRECISION NOT NULL,
    low           DOUBLE PRECISION NOT NULL,
    close         DOUBLE PRECISION NOT NULL,
    volume        DOUBLE PRECISION,
    PRIMARY KEY (symbol, timeframe, ts)
);

CREATE INDEX IF NOT EXISTS idx_ohlc_ts
    ON ohlc (ts);
