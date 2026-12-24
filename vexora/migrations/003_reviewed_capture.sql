-- Store only the digest and counts of a confirmed manual capture.
-- Never store raw screenshots, OCR text or candidate rows.
CREATE TABLE IF NOT EXISTS manual_capture_imports (
    server TEXT COLLATE NOCASE NOT NULL,
    capture_hash TEXT NOT NULL CHECK(length(capture_hash) = 64),
    source TEXT NOT NULL CHECK(source IN ('manual:screenshot-ocr','manual:ocr-text')),
    observed_at TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    observations INTEGER NOT NULL CHECK(observations >= 0),
    PRIMARY KEY(server, capture_hash)
);
