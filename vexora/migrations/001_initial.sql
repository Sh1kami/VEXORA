CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS catalog (
    server TEXT COLLATE NOCASE NOT NULL,
    item_id TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    image_url TEXT,
    variant TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    PRIMARY KEY(server,item_id)
);

CREATE TABLE IF NOT EXISTS historical_sales (
    server TEXT COLLATE NOCASE NOT NULL,
    item_id TEXT NOT NULL,
    source TEXT NOT NULL,
    sale_id TEXT NOT NULL,
    price INTEGER NOT NULL CHECK(price > 0),
    quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity > 0),
    sold_at TEXT NOT NULL,
    variant TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(server,source,sale_id),
    FOREIGN KEY(server,item_id) REFERENCES catalog(server,item_id)
);
CREATE INDEX IF NOT EXISTS historical_lookup ON historical_sales(server,item_id,variant,sold_at DESC);

CREATE TABLE IF NOT EXISTS aggregates (
    server TEXT COLLATE NOCASE NOT NULL,
    item_id TEXT NOT NULL,
    source TEXT NOT NULL,
    date TEXT NOT NULL,
    period_days INTEGER NOT NULL DEFAULT 1 CHECK(period_days BETWEEN 1 AND 365),
    avg_price REAL,
    min_price INTEGER,
    max_price INTEGER,
    sales_count INTEGER NOT NULL CHECK(sales_count >= 0),
    volume INTEGER,
    variant TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(server,item_id,source,date,period_days,variant),
    FOREIGN KEY(server,item_id) REFERENCES catalog(server,item_id)
);

CREATE TABLE IF NOT EXISTS listings (
    server TEXT COLLATE NOCASE NOT NULL,
    id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    source TEXT NOT NULL,
    price INTEGER NOT NULL CHECK(price > 0),
    listed_at TEXT,
    observed_at TEXT NOT NULL,
    variant TEXT NOT NULL DEFAULT '',
    quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity > 0),
    url TEXT,
    PRIMARY KEY(server,source,id),
    FOREIGN KEY(server,item_id) REFERENCES catalog(server,item_id)
);
CREATE INDEX IF NOT EXISTS listing_lookup ON listings(server,item_id,observed_at DESC);

CREATE TABLE IF NOT EXISTS listing_history (
    server TEXT COLLATE NOCASE NOT NULL,
    id TEXT NOT NULL,
    source TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    price INTEGER NOT NULL CHECK(price > 0),
    quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity > 0),
    PRIMARY KEY(server,source,id,observed_at),
    FOREIGN KEY(server,source,id) REFERENCES listings(server,source,id)
);
CREATE INDEX IF NOT EXISTS listing_history_recent ON listing_history(server,source,id,observed_at DESC);

CREATE TABLE IF NOT EXISTS strategies (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    preset INTEGER NOT NULL DEFAULT 0,
    rules TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS watchlist (
    server TEXT COLLATE NOCASE NOT NULL,
    item_id TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    target_price INTEGER,
    min_profit INTEGER,
    min_discount_pct REAL,
    strategy_id TEXT REFERENCES strategies(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(server,item_id),
    FOREIGN KEY(server,item_id) REFERENCES catalog(server,item_id)
);

CREATE TABLE IF NOT EXISTS opportunities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    server TEXT COLLATE NOCASE NOT NULL,
    item_id TEXT NOT NULL,
    listing_id TEXT,
    source TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    price INTEGER,
    market_price INTEGER,
    net_profit INTEGER,
    discount_pct REAL,
    confidence REAL,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','ignored')),
    detail TEXT NOT NULL,
    dedupe_key TEXT NOT NULL UNIQUE,
    FOREIGN KEY(server,item_id) REFERENCES catalog(server,item_id)
);
CREATE INDEX IF NOT EXISTS opportunity_feed ON opportunities(server,detected_at DESC,id DESC);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    opportunity_id INTEGER NOT NULL UNIQUE REFERENCES opportunities(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    read INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS poll_state (
    source TEXT PRIMARY KEY,
    last_poll TEXT,
    last_error TEXT,
    last_success TEXT
);

CREATE TABLE IF NOT EXISTS paper_auto (
    portfolio_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL REFERENCES strategies(id) ON DELETE CASCADE,
    enabled INTEGER NOT NULL DEFAULT 0,
    activated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_auto_actions (
    portfolio_id TEXT NOT NULL,
    opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
    attempted_at TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY(portfolio_id, opportunity_id)
);
