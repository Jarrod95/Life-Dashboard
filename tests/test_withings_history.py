from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.integrations.withings_history import HistoryClient


def epoch(day, hour=12):
    return int(datetime(2026, 7, day, hour, tzinfo=ZoneInfo("Australia/Sydney")).timestamp())


@pytest.mark.parametrize("path,action,field,rows", [
    ("/v2/measure", "getactivity", "activities", [{"date": "2026-07-01"}, {"date": "2026-07-02"}]),
    ("/v2/measure", "getworkouts", "series", [{"startdate": epoch(1)}, {"startdate": epoch(2)}]),
    ("/v2/sleep", "getsummary", "series", [{"enddate": epoch(1)}, {"enddate": epoch(2)}]),
    ("/measure", "getmeas", "measuregrps", [{"date": epoch(1)}, {"date": epoch(2)}]),
])
def test_monthly_pages_are_partitioned_without_extra_requests(path, action, field, rows):
    calls = []
    def pages(*args, **kwargs):
        calls.append((args, kwargs))
        yield {field: rows[:1]}
        yield {field: rows[1:]}
    provider = SimpleNamespace(store=object(), pages=pages)
    history = HistoryClient(provider, date(2026, 7, 1), date(2026, 7, 31), "Australia/Sydney")
    for day in (1, 2, 3):
        params = {"startdate": epoch(day, 0), "enddate": epoch(day+1, 0)-1} if action == "getmeas" else {
            "startdateymd": f"2026-07-{day:02}", "enddateymd": f"2026-07-{day:02}"}
        assert list(history.pages(path, action, **params)) == [{field: rows[day-1:day]}]
    assert len(calls) == 1
    assert history.store is provider.store
    if action == "getmeas":
        assert calls[0][1]["startdate"] == epoch(1, 0)
    else:
        assert calls[0][1]["enddateymd"] == "2026-07-31"


def test_sensor_windows_are_unchanged():
    calls = []
    def pages(*args, **kwargs):
        calls.append((args, kwargs))
        yield {"series": {}}
    history = HistoryClient(SimpleNamespace(store=None, pages=pages),
                            date(2026, 7, 1), date(2026, 7, 31), "Australia/Sydney")
    params = {"startdate": epoch(1, 0), "enddate": epoch(2, 0)-1}
    assert list(history.pages("/v2/measure", "getintradayactivity", **params)) == [{"series": {}}]
    assert calls == [(("/v2/measure", "getintradayactivity"), params)]


def test_failed_month_is_not_cached():
    def pages(*args, **kwargs):
        yield {"activities": [{"date": "2026-07-01"}]}
        raise ValueError("synthetic pagination failure")
    history = HistoryClient(SimpleNamespace(store=None, pages=pages),
                            date(2026, 7, 1), date(2026, 7, 31), "Australia/Sydney")
    with pytest.raises(ValueError):
        list(history.pages("/v2/measure", "getactivity", startdateymd="2026-07-01", enddateymd="2026-07-01"))
    assert not history.cache


def test_month_boundaries_are_clipped_to_requested_history():
    calls = []
    def pages(*args, **kwargs):
        calls.append(kwargs)
        yield {"activities": []}
    history = HistoryClient(SimpleNamespace(store=None, pages=pages),
                            date(2026, 7, 20), date(2026, 8, 4), "Australia/Sydney")
    for day in ("2026-07-20", "2026-07-31", "2026-08-01", "2026-08-04"):
        assert list(history.pages("/v2/measure", "getactivity",
                                  startdateymd=day, enddateymd=day)) == [{"activities": []}]
    assert calls == [{"startdateymd": "2026-07-20", "enddateymd": "2026-07-31"},
                     {"startdateymd": "2026-08-01", "enddateymd": "2026-08-04"}]
    assert len(history.cache) == 1
