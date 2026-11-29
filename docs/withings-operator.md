# Windows VPS runbook — Withings

Main only; no Actions. This runbook is for the review/testing stage; do not deploy until tests pass and remaining limitations in withings-implementation-status.md have been accepted. Use the same Windows account that runs the dashboard. Keep the VPS listener loopback-only; existing Tailscale :8443 forwards to 5051.

## 1. Review, backup and pull

Review https://github.com/Jarrod95/Life-Dashboard/pull/35 and its Files changed. No actual credentials or health rows should appear. Once ready and merged by you:

```powershell
Set-Location C:\Users\Administrator\Documents\Life-Dashboard
$ErrorActionPreference = 'Stop'
$env:LIFE_PORT = '5051'
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
git status --short
git branch --show-current
git rev-parse HEAD
```
Stop if checkout dirty or not main. Back up configuration, actual configured SQLite path and DPAPI state. The following resolves LIFE_DATABASE_PATH using the same dotenv conventions without printing secrets.

```powershell
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = Join-Path (Get-Location) "data\backups\withings-$stamp"
New-Item -ItemType Directory -Force $backup | Out-Null
$backup = (Resolve-Path $backup).Path
$me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
icacls $backup /inheritance:r /grant:r "$($me):(OI)(CI)F" "SYSTEM:(OI)(CI)F"
if ($LASTEXITCODE -ne 0) { throw 'Backup ACL failed' }
.\scripts\Stop-Dashboard.ps1
if (Get-NetTCPConnection -LocalPort 5051 -State Listen -ErrorAction SilentlyContinue) { throw 'Port 5051 still occupied; identify owner, do not kill blindly' }
git rev-parse HEAD | Set-Content (Join-Path $backup 'previous-commit.txt')
Copy-Item .env (Join-Path $backup '.env')
$db = & $python -c "from dotenv import load_dotenv; import os; from pathlib import Path; load_dotenv(); print(Path(os.getenv('LIFE_DATABASE_PATH','data/life-dashboard.sqlite')).resolve())"
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $db)) { throw 'Database path unresolved' }
$db | Set-Content (Join-Path $backup 'database-path.txt')
& $python -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); assert d.execute('pragma integrity_check').fetchone()[0]=='ok'; d.close(); s.close()" $db (Join-Path $backup 'database.sqlite')
if ($LASTEXITCODE -ne 0) { throw 'Database backup failed' }
if (Test-Path .\instance) { Copy-Item .\instance (Join-Path $backup 'instance') -Recurse }
Write-Host "Protected backup: $backup"
git fetch origin main
if ($LASTEXITCODE -ne 0) { throw 'Fetch failed' }
git merge --ff-only origin/main
if ($LASTEXITCODE -ne 0) { throw 'Fast-forward failed; do not reset' }
& $python -m pip install -e '.[dev]'
if ($LASTEXITCODE -ne 0) { throw 'Dependencies failed' }
```

## 2. Test and migrate a copy first

No API calls are made by the synthetic tests. Do not overwrite the production DB during tests.

```powershell
& $python -m pytest -q tests/test_withings_metrics.py tests/test_withings_client.py tests/test_withings_ingest.py tests/test_withings_advanced.py tests/test_withings_integration.py
if ($LASTEXITCODE -ne 0) { throw 'Withings tests failed' }
& $python -m pytest -q
if ($LASTEXITCODE -ne 0) { throw 'Regression tests failed' }
$copy = Join-Path $backup 'migration-test.sqlite'
Copy-Item (Join-Path $backup 'database.sqlite') $copy
$oldPath = $env:LIFE_DATABASE_PATH
$env:LIFE_DATABASE_PATH = $copy
$oldSource = $env:LIFE_DATA_SOURCE
$env:LIFE_DATA_SOURCE = 'onedrive'
$oldStartup = $env:LIFE_SYNC_ON_STARTUP
$env:LIFE_SYNC_ON_STARTUP = 'false'
try {
  & $python -m flask --app app:create_app db upgrade
  if ($LASTEXITCODE -ne 0) { throw 'Copy migration failed' }
  & $python -m flask --app app:create_app db current
  & $python -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(c.execute('pragma integrity_check').fetchone()[0]); print(c.execute('select count(*) from withings_observations').fetchone()[0])" $copy
} finally {
  $env:LIFE_DATABASE_PATH = $oldPath
  $env:LIFE_DATA_SOURCE = $oldSource
  $env:LIFE_SYNC_ON_STARTUP = $oldStartup
}
```
Expected: pytest zero failures, Alembic current 003_withings, integrity ok, zero new Withings observations (unless already imported). If anything fails, stop before touching production.

## 3. Secure configuration and production migration

```powershell
notepad .env
```
Retain all unrelated settings. Set WITHINGS_ENABLED=true (already set if you have done so), WITHINGS_CLIENT_ID, WITHINGS_CLIENT_SECRET, WITHINGS_REDIRECT_URI (exact registered callback), WITHINGS_TIMEZONE=Australia/Sydney, WITHINGS_BACKFILL_START=2026-07-01, WITHINGS_SYNC_INTERVAL_MINUTES=60, WITHINGS_RECONCILE_DAYS=7, LIFE_PORT=5051. Leave WITHINGS_HRV_ACCEPTED_QUALITY empty until verified. Do not paste credentials into chat, commands or logs. Secure instance and dotenv ACLs:

```powershell
New-Item -ItemType Directory -Force .\instance | Out-Null
icacls .\instance /inheritance:r /grant:r "$($me):(OI)(CI)F" "SYSTEM:(OI)(CI)F"
if ($LASTEXITCODE -ne 0) { throw 'Instance ACL failed' }
icacls .env /inheritance:r /grant:r "$($me):F" "SYSTEM:F"
if ($LASTEXITCODE -ne 0) { throw 'Configuration ACL failed' }
$env:LIFE_SYNC_ON_STARTUP = 'false'
& $python -m flask --app app:create_app db upgrade
if ($LASTEXITCODE -ne 0) { throw 'Production migration failed; restore backup' }
& $python -m flask --app app:create_app db current
```
Migration is additive. Existing app factory also creates missing tables. The copied database migration is required before production.

## 4. Authorize and smoke test

```powershell
& $python -m flask --app app:create_app withings authorize
& $python -m flask --app app:create_app withings status
& $python -m flask --app app:create_app withings devices
```
Use a browser in the VPS session, same Windows identity. The default authorize command opens a temporary loopback listener for an HTTP callback configured with localhost or 127.0.0.1 (for example http://localhost:5000/get_token). Approve the Withings consent in that browser; the command captures the callback automatically and exchanges the code immediately. No paste or Enter is needed. The listener closes after the callback or a five-minute timeout; the dashboard port stays unchanged. The registered Withings Callback URL must exactly match WITHINGS_REDIRECT_URI.

If that callback port is occupied or you use a non-loopback callback, run `withings authorize --method manual` and immediately paste the complete redirected URL into the hidden prompt, even if the browser displays a connection error. `--method clipboard` retains the Windows clipboard workflow: copy the URL and press any key in the terminal. Always start a fresh authorize attempt; each attempt generates a new state, and the code expires after 30 seconds. Status should show bound=true; device access should show status success. Do not send callback URL or token contents to anyone. Encrypted cache in instance\withings-token.dpapi is user-bound; reauthorization may be needed after moving Windows accounts.

```powershell
& $python -m flask --app app:create_app withings sync --from 2026-07-01 --to 2026-07-02
& $python -m flask --app app:create_app withings status
& $python -m flask --app app:create_app withings sync --from 2026-07-01 --to 2026-07-02 --resume
```
Each successful dataset/day prints success. On the repeat, completed historical days are skipped. Compare source app/export totals, sleep, dates, and stored counts before expanding. API permission errors and missing observations are not zero. A partial or failed run exits nonzero. If using the original archive, keep it on the VPS in a protected folder, verify it belongs to the same account, then optionally run:

```powershell
& $python -m flask --app app:create_app withings import-zip "C:\private\withings-export.zip"
```
Replace with your real path. Archive data cannot overwrite API rows; imported observations do not mark an API day complete. No extraction into repository.

## 5. Backfill July onward

```powershell
& $python -m flask --app app:create_app withings backfill --from 2026-07-01
& $python -m flask --app app:create_app withings status
```
Default end is today's Sydney date. Each successful historical day/dataset is checkpointed. If interrupted, rerun identical backfill; completed historical days skip, today's partial day refreshes. Withings quota is 120 requests/min across the app; no simultaneous discovery exports or second processes. 429/backoff and permission errors may require retry. Do not assume every successful response contains readings.

Backfill fetches paginated activity, workout, sleep-summary and measurement responses in monthly ranges, then partitions them by the same local dates used by the observation store. Sensor data retains daily requests and the 24-hour cap, including split requests on a 25-hour DST day. This reduces repeated summary calls while keeping per-day checkpoints and resumability. Omit `--from` to use the configured WITHINGS_BACKFILL_START. Hourly sync refreshes recent days; it does not populate earlier history automatically.

## 6. Launch and verify

```powershell
Remove-Item Env:LIFE_SYNC_ON_STARTUP -ErrorAction SilentlyContinue
$env:LIFE_PORT = '5051'
.\scripts\Start-Dashboard.ps1
.\scripts\Status-Dashboard.ps1
Invoke-RestMethod http://127.0.0.1:5051/health
Invoke-RestMethod http://127.0.0.1:5051/api/v1/health/withings/status
tailscale serve status
```
Expected: running on 5051, health status ok, Withings bound and recent successful datasets. Check your existing private Tailscale HTTPS address on :8443/health-dashboard from your tailnet, not public internet. Validate all seven tabs, goals revision history, food and strength links, existing finance/fitness, both themes and mobile viewport. Confirm status advances after the hourly interval and the following local day reconciles the trailing seven days. Restart and verify encrypted token reuse. Inspect data\dashboard.stderr.log locally; do not share raw log contents if private. No raw readings or tokens should be logged.

## Troubleshooting and rollback

* Invalid grant or authorization_failed: rerun authorize, use same account and exact registered callback. A code cannot be reused. Never delete a cache casually; refresh tokens rotate.
* DPAPI error: same Windows user, check instance ACL and pywin32. Never use plaintext fallback.
* Throttled / partial: stop simultaneous fetches, wait for provider Retry-After, retry backfill. Permission-denied dataset is skipped for the rest of that run; verify consent/scopes before retry.
* Missing/zero: check per-dataset successful request and observed counts separately. Readiness defaults unavailable pending verified HRV quality. Diary completeness is explicit; do not mark incomplete diaries complete.
* Port conflict: inspect listener and verified dashboard PID. Do not kill Obsidian or change 5051.
* For a code-only operational rollback, edit WITHINGS_ENABLED=false, stop/start dashboard on 5051. Existing tables remain additive and historical data is retained. If code must be reverted, create/review a revert PR on GitHub and merge it; fast-forward main only, do not switch VPS to a branch.
* If database restore is required: stop dashboard and all sync/CLI processes, make a second protected backup of current DB, verify $db and $backup point to the intended paths, remove WAL/SHM files ONLY when no SQLite process is open, replace DB with $backup\database.sqlite, restore .env privately, set WITHINGS_ENABLED=false, restart and verify. Restoring loses writes after backup; preserve current snapshot first. Do not restore stale rotated token as if valid; reauthorize when needed.
