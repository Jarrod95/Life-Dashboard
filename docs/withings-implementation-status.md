# Withings implementation status

PR #35 contains the read-only transport, SQLite observation store, per-day checkpoints, migration, OAuth operator CLI, hourly poller with daily reconciliation, seven health tabs, data-source status, integration with MFP/GymDay/DEXA, editable health goals and version history, and synthetic unit and app integration tests.

## Verification

18 isolated tests were run successfully against the original standalone transport, ingest and metrics modules. The expanded app-level test suite is committed but has NOT run in this environment: direct Git cloning failed and Flask / Flask-SQLAlchemy / Flask-Migrate / Flask-WTF are unavailable locally. The original private export could not be materialized; no personal sample rows are committed. Review, run tests, migration on a copy, live authorization, and smoke sync before production deployment. See docs/withings-operator.md.

## Deliberate limitations and outstanding gates

* Public Withings documentation describes HRV quality as a score without publishing an acceptance cutoff. Qualified HRV and readiness remain missing by default. Only configure an exact verified quality allowlist, not a guessed threshold. The custom readiness function is implemented and unit test cases cover bounds and missing components.
* No inferred exact wear hours, sedentary bouts, no fabricated SpO2, no fitness age. Source-reported workout duration is a load proxy. Conditional comparable pace, observed HR recovery, full-day epoch regularity, duration/readiness bands, held-out residual model and dated DEXA pairing are implemented; actual sample eligibility is unverified. TRIMP and sedentary bouts are not implemented, rather than inferring unsupported HR maxima or wear time.
* Current visualizations are native SVG trend charts, tables and bounded night drilldown; not all specified specialized visualizations or interactive accessibility checks are implemented. Health goals support daily or eligible seven-day mean cadence where meaningful; weekly-total, timing-variation and sparse VO2 goals retain source-appropriate cadence. Daily metrics are calculated from persisted source records on demand rather than materialized into a second table.
* Source unit, completeness, duplicate-device and historical coverage assumptions require confirmation against the actual export and app. Cross-source associations are descriptive, not inference or clinical advice.
* Production runtime and deployment have not been exercised. Do not declare this merge/deploy-ready until the remaining gates are accepted and tests pass. No GitHub Actions or paid services. No manual calculator.

References: https://developer.withings.com/api-reference/ and https://developer.withings.com/developer-guide/v3/integration-guide/public-health-data-api/data-api/notifications/notification-overview/ (120 requests/min application quota). 
