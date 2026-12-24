# VEXORA repository guidance

This project is independent of NEXORA. Do not modify or integrate with NEXORA without a separate request. Preserve the boundary between confirmed sales, current listings and virtual transactions. Never represent demo/replay data as real market activity. Use only public documented or explicitly authorized sources; no automated game interaction, purchases/sales, memory reads, injection, packet interception, CAPTCHA/rate-limit evasion, or concealment. Do not put access tokens or personally identifying records in logs, commits or test fixtures.

Maintain a single analytical core and persistent database. UI and Telegram should use the same authenticated API. Add tests for calculation changes, invalid inputs, data freshness, duplicate notifications, persistence and access control. Diagnose and document blockers instead of inventing data or reporting unverified features as complete. Keep deployment instructions current and verify entry points before release.
