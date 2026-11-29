"""Read-only Withings ingestion with per-day dataset transactions and checkpoints."""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from filelock import FileLock, Timeout
from flask import current_app
from sqlalchemy.dialects.sqlite import insert
from app import db
from app.models import DataSourceState, SyncRun, utcnow
from app.withings_models import Observation, Coverage
from app.integrations.withings_client import Client, DPAPIStore, WithingsError
from app.services.withings_ingest import archive_rows, rows_from_body, timestamp, scaled_measure
from app.services.withings_metrics import day_bounds

KEY = "withings"
VERSION = "withings-1"
DATASETS = {
    "activity": ("/v2/measure", "getactivity", "steps,distance,elevation,soft,moderate,intense,active,calories,totalcalories,hr_average,hr_min,hr_max,hr_zone_0,hr_zone_1,hr_zone_2,hr_zone_3"),
    "workouts": ("/v2/measure", "getworkouts", "calories,intensity,manual_intensity,manual_distance,manual_calories,hr_average,hr_min,hr_max,distance,steps,hr_zone_0,hr_zone_1,hr_zone_2,hr_zone_3"),
    "sleep": ("/v2/sleep", "getsummary", "sleep_score,sleep_efficiency,lightsleepduration,deepsleepduration,remsleepduration,wakeupduration,wakeupcount,durationtosleep,durationtowakeup,hr_average,hr_min,hr_max,rr_average,rr_min,rr_max,snoring,snoringepisode"),
    "measurements": ("/measure", "getmeas", ""),
    "intraday": ("/v2/measure", "getintradayactivity", "steps,distance,elevation,calories,duration,heart_rate,rmssd,sdnn1,hrv_quality,core_body_temperature,rr"),
    "sleep_detail": ("/v2/sleep", "get", "hr,rr,snoring,sdnn_1,rmssd,hrv_quality"),
}
NUMERIC = set("steps distance elevation soft moderate intense active calories totalcalories hr_average hr_min hr_max hr_zone_0 hr_zone_1 hr_zone_2 hr_zone_3 startdate enddate timestamp modified created category intensity manual_intensity manual_distance manual_calories lightsleepduration deepsleepduration remsleepduration wakeupduration wakeupcount durationtosleep durationtowakeup sleep_score sleep_efficiency rr_average rr_min rr_max raw_value unit_exponent value type duration heart_rate rmssd sdnn1 sdnn_1 hrv_quality core_body_temperature state hr rr".split())


def enabled():
    return os.getenv("WITHINGS_ENABLED", "false").lower() == "true"


def tz():
    return os.getenv("WITHINGS_TIMEZONE", "Australia/Sydney")


def today():
    return datetime.now(ZoneInfo(tz())).date()


def start_day():
    return date.fromisoformat(os.getenv("WITHINGS_BACKFILL_START", "2026-07-01"))


def interval():
    return max(5, int(os.getenv("WITHINGS_SYNC_INTERVAL_MINUTES", "60")))


def store():
    return DPAPIStore(Path(current_app.instance_path) / "withings-token.dpapi")


def client():
    return Client(os.getenv("WITHINGS_CLIENT_ID"), os.getenv("WITHINGS_CLIENT_SECRET"),
                  os.getenv("WITHINGS_REDIRECT_URI"), store())


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def account_id():
    return DataSourceState.query.filter_by(source_key=KEY).first()


def bound_account():
    state = account_id()
    return state.item_id if state else None


def bind(c):
    with c.store.lock:
        token = c.store.load()
    if not token:
        raise WithingsError("reauthorization_required")
    account = digest(str(token["userid"]))
    state = account_id()
    if state and state.item_id and state.item_id != account:
        raise WithingsError("account_mismatch")
    if state is None:
        state = DataSourceState(source_key=KEY, provider=KEY)
        db.session.add(state)
    state.item_id = account
    db.session.commit()
    return account


def typed(row):
    result = {}
    for k, v in row.items():
        if isinstance(v, dict):
            result[k] = typed(v)
        elif k in NUMERIC and isinstance(v, str):
            try:
                result[k] = float(v)
                if result[k].is_integer():
                    result[k] = int(result[k])
            except ValueError:
                raise ValueError("Invalid numeric field") from None
        else:
            result[k] = v
    return result


def canonical(dataset, row, origin, account):
    row = typed(row) if origin == "csv" else row
    if len(json.dumps(row, allow_nan=False)) > 65536:
        raise ValueError("Oversized observation")
    device = row.get("deviceid") or row.get("hash_deviceid") or row.get("model_id") or row.get("model") or "unknown"
    stamp = None
    if dataset == "activity":
        day = date.fromisoformat(row["date"])
        identity = [str(day), str(device)]
    elif dataset in ("sleep", "workouts", "sleep_detail"):
        stamp, daystr = timestamp(row["enddate"] if dataset == "sleep" else row["startdate"], tz())
        day = date.fromisoformat(daystr)
        lo, _ = timestamp(row["startdate"], tz())
        hi, _ = timestamp(row["enddate"], tz())
        if hi <= lo:
            raise ValueError("Invalid interval")
        identity = [str(device), str(row.get("id") or lo), hi if not row.get("id") else ""]
    elif dataset in ("intraday", "measurements"):
        stamp, daystr = timestamp(row["timestamp"], tz())
        day = date.fromisoformat(daystr)
        identity = [str(device), stamp] if dataset == "intraday" else [str(row["group_id"]), str(row["type"])]
        if dataset == "measurements":
            row = {**row, "value": scaled_measure(row["raw_value"], row["unit_exponent"])}
    else:
        raise ValueError("Unknown dataset")
    return dict(account=account, dataset=dataset, key=digest(identity), day=day,
                timestamp=stamp, payload=row, origin=origin, updated=utcnow())


def persist(records):
    """Upsert atomically; conflicting same-key records fail instead of last-write-wins."""
    unique = {}
    for row in records:
        key = (row["account"], row["dataset"], row["key"])
        if key in unique and unique[key]["payload"] != row["payload"]:
            raise ValueError("Conflicting natural key")
        unique[key] = row
    values = list(unique.values())
    for offset in range(0, len(values), 100):
        stmt = insert(Observation).values(values[offset:offset+100])
        # Never replace an API observation with an older offline archive.
        stmt = stmt.on_conflict_do_update(index_elements=["account", "dataset", "key"],
            set_={k: getattr(stmt.excluded, k) for k in ("day", "timestamp", "payload", "origin", "updated")},
            where=(Observation.origin != "api") | (stmt.excluded.origin == "api"))
        db.session.execute(stmt)
    return len(values)


def days_between(start, end):
    if start > end or (end-start).days > 3660 or end > today():
        raise ValueError("Invalid sync date range")
    for offset in range((end-start).days+1):
        yield start + timedelta(days=offset)


def fetch_day(c, dataset, day, account):
    path, action, fields = DATASETS[dataset]
    lo, hi = day_bounds(day, tz())
    if dataset in ("activity", "sleep", "workouts"):
        chunks = [{"startdateymd": str(day), "enddateymd": str(day)}]
    elif dataset == "measurements":
        chunks = [{"startdate": lo, "enddate": hi-1, "category": 1}]
    else:
        chunks = [{"startdate": left, "enddate": min(left+86400, hi)-1}
                  for left in range(lo, hi, 86400)]
    records = []
    for args in chunks:
        if fields:
            args["data_fields"] = fields
        for body in c.pages(path, action, **args):
            records.extend(canonical(dataset, row, "api", account) for row in rows_from_body(dataset, body))
    return records


def sync(start, end, *, resume=False, trigger="manual", api=None, progress=None):
    if not enabled():
        return {"status": "disabled"}
    days = list(days_between(start, end))
    lock = FileLock(str(Path(current_app.instance_path) / "withings-sync.lock"), timeout=0)
    Path(current_app.instance_path).mkdir(parents=True, exist_ok=True)
    try:
        lock.acquire()
    except Timeout:
        return {"status": "already_running"}
    try:
        try:
            c = api or client()
            account = bind(c)
        except WithingsError as exc:
            state = account_id()
            if state is None:
                state = DataSourceState(source_key=KEY, provider=KEY)
                db.session.add(state)
            state.status = state.last_error_code = exc.code
            state.last_checked_at = utcnow()
            db.session.commit()
            return {"status": "failed", "error": exc.code}
        state = account_id()
        run = SyncRun(source_key=KEY, trigger=trigger)
        db.session.add(run)
        state.last_checked_at = utcnow()
        db.session.commit()
        run_id = run.id
        counts, failures, skipped = 0, 0, 0
        last_error = None
        unavailable = set()
        for day in days:
            for dataset in DATASETS:
                if dataset in unavailable:
                    skipped += 1
                    continue
                coverage = db.session.get(Coverage, (account, dataset, day))
                if resume and coverage and coverage.status == "success" and day < today():
                    skipped += 1
                    continue
                try:
                    records = fetch_day(c, dataset, day, account)
                    n = persist(records)
                    if coverage is None:
                        coverage = Coverage(account=account, dataset=dataset, day=day)
                        db.session.add(coverage)
                    coverage.status, coverage.count = "success", n
                    coverage.checked = coverage.last_success = utcnow()
                    db.session.commit()
                    counts += n
                    status = "success"
                except (WithingsError, ValueError, KeyError, TypeError, OverflowError) as exc:
                    db.session.rollback()
                    status = getattr(exc, "code", "invalid_payload")
                    coverage = db.session.get(Coverage, (account, dataset, day))
                    if coverage is None:
                        coverage = Coverage(account=account, dataset=dataset, day=day)
                        db.session.add(coverage)
                    coverage.status, coverage.checked = status, utcnow()
                    db.session.commit()
                    failures += 1
                    last_error = status
                    if status == "permission_denied":
                        unavailable.add(dataset)
                if progress:
                    progress(str(day), dataset, status)
                if last_error in ("reauthorization_required", "secure_cache_unavailable", "secure_cache_write_failed", "throttled"):
                    break
            if last_error in ("reauthorization_required", "secure_cache_unavailable", "secure_cache_write_failed", "throttled"):
                break
        state = account_id()
        run = db.session.get(SyncRun, run_id)
        run.finished_at = utcnow()
        run.records_imported = counts
        run.status = state.status = "partial" if failures else "success"
        state.last_source_type = KEY
        state.importer_version = VERSION
        state.last_error_code = run.error_code = last_error
        state.last_error_summary = run.error_summary = "Some dataset requests failed; previous observations retained" if failures else None
        if not failures:
            state.last_success_at = utcnow()
        db.session.commit()
        return dict(status=run.status, records=counts, failures=failures, skipped=skipped, error=last_error)
    finally:
        lock.release()


def import_archive(path):
    """Offline archive imported only for the explicitly bound single account."""
    account = bound_account()
    if not account:
        raise WithingsError("authorize_before_import")
    lock = FileLock(str(Path(current_app.instance_path) / "withings-sync.lock"), timeout=0)
    with lock:
        records = [canonical(dataset, row, origin, account)
                   for dataset, row, origin in archive_rows(path)]
        try:
            n = persist(records)
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
    return {"status": "success", "records": n, "coverage": "archive observations only; API checkpoints unchanged"}


def status():
    state = account_id()
    account = bound_account()
    rows = Coverage.query.filter_by(account=account).all() if account else []
    result = {k: {"successful_days": 0, "failed_days": 0, "latest": None} for k in DATASETS}
    for row in rows:
        item = result[row.dataset]
        if row.status == "success":
            item["successful_days"] += 1
            item["latest"] = max(item["latest"] or "", str(row.day))
        else:
            item["failed_days"] += 1
    next_run = None
    if state and state.last_checked_at:
        next_run = (state.last_checked_at.replace(tzinfo=timezone.utc) + timedelta(minutes=interval())).isoformat()
    if account:
        for dataset, earliest, latest, n in db.session.query(Observation.dataset, db.func.min(Observation.day), db.func.max(Observation.day), db.func.count(Observation.key)).filter_by(account=account).group_by(Observation.dataset):
            if dataset in result:
                result[dataset].update(observations=n, first_observation=str(earliest), last_observation=str(latest))
    return dict(enabled=enabled(), status=state.status if state else "not_connected",
                bound=bool(account), last_checked=state.last_checked_at.isoformat() if state and state.last_checked_at else None,
                last_success=state.last_success_at.isoformat() if state and state.last_success_at else None,
                next_run_estimate=next_run, error=state.last_error_code if state else None, datasets=result)


def scheduled():
    # Hourly current and previous day; once per local day, reconcile trailing week.
    state = account_id()
    last = state.last_checked_at if state else None
    day = today()
    reconcile = not last or last.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz())).date() < day
    count = max(2, min(30, int(os.getenv("WITHINGS_RECONCILE_DAYS", "7")))) if reconcile else 2
    return sync(max(start_day(), day-timedelta(days=count-1)), day, trigger="scheduled")


def start_scheduler(app):
    from threading import Thread
    from time import sleep
    def worker():
        sleep(5)
        while True:
            with app.app_context():
                try:
                    if enabled() and bound_account():
                        scheduled()
                except Exception:
                    db.session.rollback()
                    app.logger.warning("Withings scheduled sync incomplete; inspect status")
            sleep(interval()*60)
    Thread(target=worker, name="withings-sync", daemon=True).start()
