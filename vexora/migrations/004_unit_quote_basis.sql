-- A price per visible unit does not establish the actual lot size.
-- Legacy quantity stays non-null for SQLite compatibility; API/export
-- project quantity=NULL for visible_unit_ask instead of inventing a lot.
ALTER TABLE listings ADD COLUMN quote_basis TEXT NOT NULL DEFAULT 'declared'
    CHECK(quote_basis IN ('declared','visible_unit_ask'));
ALTER TABLE listing_history ADD COLUMN quote_basis TEXT NOT NULL DEFAULT 'declared'
    CHECK(quote_basis IN ('declared','visible_unit_ask'));
