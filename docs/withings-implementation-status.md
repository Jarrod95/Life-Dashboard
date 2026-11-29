# Withings implementation — draft, do not merge or deploy

This commit adds isolated, read-only transport, archive parsing and calculation foundations. It deliberately does not activate any sync worker or change the serving application. The operator has enabled Withings in the VPS environment; no production changes have been made.

## Evidence and limits

18 isolated pytest cases passed against equivalent standalone copies of the three modules (package imports adjusted for isolation). Direct Git cloning failed due to DNS and the original private export could not be materialised. Tests against the actual integrated repository, Windows DPAPI and real Withings account have not run. No GitHub Actions, private sample rows, credentials or manual calculator.

Reference: https://developer.withings.com/api-reference/ and public-health-data-api OAuth documentation. Provider quality-score semantics are not established by the field name; no HRV readiness score is fabricated.

## Remaining acceptance gates

- Database models and migration, account/device binding, durable idempotent upserts, transactional dataset checkpoints, CSV typed mapping and historical import.
- OAuth operator bootstrap, secure Windows ACL verification, concurrent refresh tests, initial and scheduled sync with reconciliation, data sources status, safe manual background sync.
- Full health UI and date filters, daily coverage logic, food/Gym Day/weight/DEXA adapters, complete TDEE views and calibration confidence, activity/load, sleep timeline, readiness, cardiovascular, insights and editable goals.
- Full test suite, migration on a copy, frontend light/dark/responsive checks, actual private export validation, live VPS smoke tests.
- Final operator runbook and rollback after commands exist. Do not attempt unimplemented Withings commands.

## Existing repository commands (not deployment instructions for this draft)

The current repository includes scripts/Backup-Data.ps1 (SQLite backup API, default data/life-dashboard.sqlite), scripts/Test-Dashboard.ps1 (pytest and ruff), scripts/Start-Dashboard.ps1 and scripts/Stop-Dashboard.ps1. The start script checks LIFE_PORT in the process environment, defaulting to 5050; the VPS must explicitly retain LIFE_PORT=5051. Check the actual configured database path before backing up. Keep main unchanged until all acceptance gates pass.
