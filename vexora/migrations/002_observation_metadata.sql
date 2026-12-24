-- True only after a permitted active-listings provider confirmed this row.
ALTER TABLE listings ADD COLUMN active INTEGER NOT NULL DEFAULT 0 CHECK(active IN (0,1));
-- Duration is known only when the source links completed sale and original listing.
ALTER TABLE historical_sales ADD COLUMN listed_at TEXT;
