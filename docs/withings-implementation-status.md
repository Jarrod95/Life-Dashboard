# Withings implementation status

PR #35 contains the read-only transport, SQLite observation store, per-day checkpoints, migration, OAuth operator CLI, hourly poller with daily reconciliation, seven health tabs, data-source status, integration with MFP/GymDay/DEXA, editable health goals and version history, and synthetic unit and app integration tests.

## Verification

Local Windows verification on 2026-11-29: the full suite passed (189 passed, 1 skipped), including monthly historical summary partitioning, pagination, resumability and loopback OAuth tests. Automatic OAuth completed and the DPAPI token cache was reused after restarting. All six datasets were backfilled for the configured 2026-01-01 through 2026-11-29 range: all 1,998 dataset-day checkpoints succeeded. Stored August activity, sleep, workouts and measurements matched freshly fetched provider summaries. Successful empty responses remain missing observations rather than fabricated readings. The complete-range report returned 333 daily rows. The existing database was already at migration 003_withings; pre-import backup integrity and post-import database quick checks passed. No personal sample rows or credentials are committed. Export-to-source comparisons remain unverified. See docs/withings-operator.md.

## Deliberate limitations and outstanding gates

* Public Withings documentation describes HRV quality as a score without publishing an acceptance cutoff. Qualified HRV and readiness remain missing by default. Only configure an exact verified quality allowlist, not a guessed threshold. The custom readiness function is implemented and unit test cases cover bounds and missing components.
* No inferred exact wear hours, sedentary bouts, no fabricated SpO2, no fitness age. Source-reported workout duration is a load proxy. Conditional comparable pace, observed HR recovery, full-day epoch regularity, duration/readiness bands, held-out residual model and dated DEXA pairing are implemented; actual sample eligibility is unverified. TRIMP and sedentary bouts are not implemented, rather than inferring unsupported HR maxima or wear time.
* Current visualizations are native SVG trend charts, tables and bounded night drilldown; not all specified specialized visualizations or interactive accessibility checks are implemented. Health goals support daily or eligible seven-day mean cadence where meaningful; weekly-total, timing-variation and sparse VO2 goals retain source-appropriate cadence. Daily metrics are calculated from persisted source records on demand rather than materialized into a second table.
* Source unit, completeness, duplicate-device and historical coverage assumptions require confirmation against the actual export and app. Cross-source associations are descriptive, not inference or clinical advice.
* Local Windows deployment, live OAuth, historical backfill and provider-summary comparisons passed as described above. Long-running hourly reconciliation remains to be observed. No GitHub Actions or paid services. No manual calculator.

References: https://developer.withings.com/api-reference/ and https://developer.withings.com/developer-guide/v3/integration-guide/public-health-data-api/data-api/notifications/notification-overview/ (120 requests/min application quota). 
