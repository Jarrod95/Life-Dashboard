"""Schema-based normalisation of discovery API pages and safe private ZIP reading."""
from datetime import datetime
import csv
import io
import json
from pathlib import PurePosixPath
import re
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from app.services.withings_metrics import number

RAW = re.compile(r"^(activity|workouts|sleep|intraday|sleep_detail)_(\d{4}-\d{2}(?:-\d{2})?)(?:_\d+)?\.json$")
CSV = {"daily_activity.csv": "activity", "workouts.csv": "workouts",
       "sleep_summary.csv": "sleep", "measurements.csv": "measurements",
       "intraday.csv": "intraday", "sleep_detail.csv": "sleep_detail"}


def timestamp(value, tz="Australia/Sydney"):
    if isinstance(value, bool):
        raise ValueError("Invalid timestamp")
    t = int(value)
    if float(value) != t or not 0 <= t <= 4102444800:
        raise ValueError("Invalid timestamp")
    return t, datetime.fromtimestamp(t, ZoneInfo(tz)).date().isoformat()


def scaled_measure(raw, unit):
    if (isinstance(unit, bool) or not isinstance(unit, int) or not -12 <= unit <= 12
            or number(raw, -float("inf")) is None):
        raise ValueError("Invalid measurement scaling")
    return raw * 10**unit


def rows_from_body(dataset, body):
    if not isinstance(body, dict):
        raise ValueError("Invalid response body")
    if dataset == "intraday":
        series = body.get("series")
        if not isinstance(series, dict):
            raise ValueError("Invalid intraday series")
        for key, value in series.items():
            if not isinstance(value, dict):
                raise ValueError("Invalid intraday row")
            yield {**value, "timestamp": int(key)}
        return
    if dataset == "measurements":
        groups = body.get("measuregrps")
        if not isinstance(groups, list):
            raise ValueError("Invalid measurement groups")
        for group in groups:
            for m in group["measures"]:
                yield {"group_id": group["grpid"], "timestamp": group["date"],
                       "type": m["type"], "raw_value": m["value"], "unit_exponent": m["unit"],
                       "value": scaled_measure(m["value"], m["unit"]),
                       "deviceid": group.get("deviceid"), "modified": group.get("modified")}
        return
    key = "activities" if dataset == "activity" else "series"
    series = body.get(key)
    if not isinstance(series, list):
        raise ValueError("Invalid response series")
    for row in series:
        if not isinstance(row, dict):
            raise ValueError("Invalid response row")
        yield row


def parse_csv_value(value):
    if value is None or value == "":
        return None
    # CSV fallback retains text identifiers and parses numeric fields separately.
    return value


def csv_rows(raw):
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
        if None in row:
            raise ValueError("Invalid CSV row")
        result = {}
        for key, value in row.items():
            value = parse_csv_value(value)
            if key.startswith("data."):
                result.setdefault("data", {})[key[5:]] = value
            else:
                result[key] = value
        yield result


def archive_rows(path, limit=250_000_000):
    """Read known export members without extraction. Raw API pages take precedence.

    A failed/malformed raw dataset is not silently replaced with a CSV.
    CSV fallback is intentionally typed as text until field-specific validation.
    """
    with ZipFile(path) as z:
        infos = z.infolist()
        if len(infos) > 20000 or sum(i.file_size for i in infos) > limit:
            raise ValueError("Archive exceeds safety limit")
        names = set()
        raw_files, csv_files = [], []
        for info in infos:
            # Windows ZipInfo normalises separators in filename; inspect the original.
            original = info.orig_filename
            if "\\" in original or "\x00" in original:
                raise ValueError("Unsafe archive member")
            name = info.filename
            p = PurePosixPath(name)
            if (not name or "\\" in name or p.is_absolute() or ".." in p.parts
                    or ":" in name or name in names or info.flag_bits & 1
                    or (info.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError("Unsafe archive member")
            names.add(name)
            if info.is_dir():
                continue
            if len(p.parts) >= 2 and p.parts[-2] == "raw":
                match = RAW.fullmatch(p.name)
                dataset = match[1] if match else (
                    "measurements" if p.name == "measurements.json" else None)
                if dataset:
                    raw_files.append((dataset, info))
            elif p.name in CSV:
                csv_files.append((CSV[p.name], info))
        raw_datasets = {dataset for dataset, _ in raw_files}
        for dataset, info in sorted(raw_files, key=lambda pair: pair[1].filename):
            pages = json.loads(z.read(info))
            if not isinstance(pages, list) or not pages:
                raise ValueError("Missing raw API pages")
            for page in pages:
                if not isinstance(page, dict) or page.get("status") != 0:
                    raise ValueError("Unsuccessful raw API page")
                yield from ((dataset, row, "raw")
                            for row in rows_from_body(dataset, page.get("body")))
        for dataset, info in csv_files:
            if dataset not in raw_datasets:
                yield from ((dataset, row, "csv") for row in csv_rows(z.read(info)))
