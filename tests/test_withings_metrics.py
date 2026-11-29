from datetime import date, timedelta
import pytest
from app.services.withings_metrics import (calibration, correlation, day_bounds, energy,
                                           katch_mcardle, load_stats, rolling, sleep_duration)


def test_energy():
    assert energy([])["total"] is None
    row = {"totalcalories": 2500, "calories": 0}
    assert energy([row, row], 2000)["deficit"] == 500
    assert energy([row], 2000)["balance"] == -500
    assert energy([row], 0)["balance"] == -2500
    assert energy([row, {"totalcalories": 2000, "calories": 0}])["status"] == "conflict"
    assert energy([{"totalcalories": 1, "calories": 2}])["total"] is None


@pytest.mark.parametrize("day,hours", [(date(2026, 4, 5), 25), (date(2026, 10, 4), 23)])
def test_dst(day, hours):
    lo, hi = day_bounds(day)
    assert hi-lo == hours*3600


def test_rolling_is_calendar_based():
    d = date(2026, 7, 8)
    assert rolling({d: 20, d-timedelta(days=7): 100}, d, 7) == {
        "value": 20, "n": 1, "days": 7}


def test_calibration():
    d = date(2026, 7, 1)
    end = d + timedelta(days=29)
    intake = {d+timedelta(days=i): 2200 for i in range(30)}
    expenditure = {k: 2500 for k in intake}
    weights = {d+timedelta(days=i): 90-.05*i for i in (0, 7, 14, 21, 29)}
    result = calibration(d, end, intake, expenditure, weights)
    assert result["value"] == pytest.approx(2585)
    assert calibration(d, end, {}, expenditure, weights)["value"] is None
    assert calibration(d, end, intake, expenditure, {})["value"] is None


def test_other_metrics():
    assert katch_mcardle(75) == pytest.approx(1990)
    assert sleep_duration({"lightsleepduration": 100, "deepsleepduration": 0,
                           "remsleepduration": 50}) == 150
    assert sleep_duration({"lightsleepduration": 100}) is None
    assert load_stats([1]*7)["monotony"] is None
    assert correlation([(i, i) for i in range(19)])["r"] is None
    assert correlation([(i, i) for i in range(20)])["r"] == pytest.approx(1)
