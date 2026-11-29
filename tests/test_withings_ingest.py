from io import BytesIO
import json
from zipfile import ZipFile
import pytest
from app.services.withings_ingest import archive_rows, rows_from_body, scaled_measure, timestamp


def archive(files):
    out = BytesIO()
    with ZipFile(out, "w") as z:
        for key, value in files.items():
            z.writestr(key, value)
    out.seek(0)
    return out


def test_raw_preferred_and_missing_csv():
    raw = json.dumps([{"status": 0, "body": {"series": {"1782864000": {"steps": 0}}}}])
    z = archive({"raw/intraday_2026-07-01_1782864000.json": raw,
                 "intraday.csv": "timestamp,steps\n1782864000,8\n",
                 "daily_activity.csv": "date,steps\n2026-07-01,0\n"})
    rows = list(archive_rows(z))
    assert rows[0] == ("intraday", {"timestamp": 1782864000, "steps": 0}, "raw")
    assert rows[1] == ("activity", {"date": "2026-07-01", "steps": "0"}, "csv")


@pytest.mark.parametrize("name", ["../bad", "/bad", "C:/bad", "raw\\bad"])
def test_reject_paths(name):
    with pytest.raises(ValueError, match="Unsafe"):
        # Patch equal-length names in both ZIP headers to bypass Windows writer normalization.
        safe = name.replace("\\", "/")
        raw = archive({safe: "x"}).getvalue()
        raw = raw.replace(safe.encode(), name.encode())
        list(archive_rows(BytesIO(raw)))


def test_invalid_raw_not_fallback():
    with pytest.raises(ValueError, match="Unsuccessful"):
        list(archive_rows(archive({"raw/activity_2026-07.json": '[{"status":401}]',
                                  "daily_activity.csv": "date,steps\n2026-07-01,1"})))


def test_measurement_scaling():
    result = list(rows_from_body("measurements", {"measuregrps": [
        {"grpid": 123, "date": 1782864000, "measures": [
            {"type": 123, "value": 521, "unit": -1}]}]}))
    assert result[0]["value"] == pytest.approx(52.1)
    with pytest.raises(ValueError):
        scaled_measure(1, 999)
    with pytest.raises(ValueError):
        timestamp(-1)
