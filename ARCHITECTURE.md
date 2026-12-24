# VEXORA — Architecture

## 1. Decisions

VEXORA is a standalone local-first application. NEXORA is a read-only visual reference; the two projects neither share data files nor depend on each other. The single VEXORA business service is Python 3.12/FastAPI with a versioned SQLite database. Svelte 5/Vite renders the desktop UI; a lightweight Windows WebView2 shell can host it without a second business backend. This is a deliberate alternative to Rust/Tauri in the initial release because the available build environment lacks the Rust/Cargo toolchain, while Python and Node support the app and tests. An eventual Tauri shell can consume the same interface.

## 2. Runtime topology

```
             authorized data/import
                       |
                       v
  Desktop UI <--> HTTP API + validation <--> SQLite
                       |                     ^
  Telegram bot <------|--> analytics --------|
                       |--> watchlist/strategies
                       |--> opportunities / notification events
                       `--> paper portfolios (virtual only)
```

The local deployment binds loopback and does not require an external account. The optional VPS deployment runs that same service behind authentication and HTTPS; the Telegram worker acts as an API client. The bot does not receive direct access to the business database. It may store a separate local delivery cursor for reliable notifications; portfolio and watchlist state stay in one database. Desktop and Telegram are clients of the same business API.

## 3. Data provenance and correctness

A source must be documented and permitted. Historical completed sales are separate from currently listed offers. Each source has an explicit capability/status and data timestamp; stale or insufficient observations reduce confidence. Manual imports and explicit test/demo mode are not equivalent to verified live feeds. A vanished listing is not proof of a completed sale. No actual transaction endpoint is permitted.

The analytics module operates on raw confirmed observations if available; aggregate summaries must not be treated as individual transactions. Strategy rules combine price deviation, fees, conservative resale, liquidity, data age and minimum observations. Store detected events and avoid duplicate notifications. Paper portfolios retain purchase cost, quantities, simulated sale assumptions and virtual P&L separately from market data.

## 4. Security and operation

Use environment variables or local secrets; never embed or log tokens. For non-loopback deployments an API secret is mandatory; terminate TLS at a properly configured reverse proxy. Telegram access is restricted to owner-provided allowlisted IDs. Data is retained in SQLite and can be backed up/exported. No component controls GTA V or bypasses access, game or rate limits.

## 5. Future integration

Stable revisioned HTTP endpoints are the integration boundary. See API.md for the implemented contract and RESEARCH.md for source limitations. PostgreSQL is a future migration path; the first version uses SQLite and does not claim PostgreSQL compatibility without implementation/testing. See TEST_REPORT.md for verified runtime scope, including platform-specific limitations.
