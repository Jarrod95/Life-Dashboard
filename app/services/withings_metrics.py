"""Pure Withings calculations. Missing observations are never imputed."""
from datetime import datetime, time, timedelta
from math import isfinite, sqrt
from statistics import mean, median, pstdev
from zoneinfo import ZoneInfo


def number(value, minimum=0):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if isfinite(value) and value >= minimum else None


def day_bounds(day, timezone="Australia/Sydney"):
    tz = ZoneInfo(timezone)
    return tuple(int(datetime.combine(d, time.min, tz).timestamp())
                 for d in (day, day + timedelta(days=1)))


def energy(rows, intake=None):
    """Only identical energy pairs may be collapsed; conflicting totals are unusable."""
    unavailable = {"total": None, "active": None, "passive": None,
                   "pal_proxy": None, "balance": None, "deficit": None}
    if not rows:
        return {"status": "missing", **unavailable}
    pairs = [(number(r.get("totalcalories")), number(r.get("calories"))) for r in rows]
    if any(pair != pairs[0] for pair in pairs):
        return {"status": "conflict", **unavailable}
    total, active = pairs[0]
    if total is None or active is None or active > total or total == 0:
        return {"status": "invalid_or_incomplete", **unavailable}
    passive = total - active
    food = number(intake)
    return {"status": "reported_not_validated", "total": total, "active": active,
            "passive": passive, "pal_proxy": total / passive if passive else None,
            "balance": food - total if food is not None else None,
            "deficit": total - food if food is not None else None}


def rolling(values, end, days, minimum=1):
    points = [v for d, v in values.items()
              if end - timedelta(days=days - 1) <= d <= end and number(v) is not None]
    return {"value": mean(points) if len(points) >= minimum else None,
            "n": len(points), "days": days}


def katch_mcardle(ffm):
    value = number(ffm)
    return 370 + 21.6 * value if value else None


def calibration(start, end, intake, expenditure, weights):
    """Intake maps dates to explicitly complete totals, not merely logged days."""
    days = (end - start).days + 1
    if not 28 <= days <= 42:
        raise ValueError("Calibration requires 28–42 calendar days")
    matched = [d for d in intake if start <= d <= end and number(intake[d]) is not None
               and number(expenditure.get(d)) not in (None, 0)]
    points = sorted((d, w) for d, w in weights.items()
                    if start <= d <= end and number(w) not in (None, 0))
    result = {"status": "insufficient_data", "matched": len(matched), "days": days,
              "weight_n": len(points), "value": None}
    if len(matched) / days < .9 or len(points) < 4:
        return result
    if ((points[0][0] - start).days > 4 or (end - points[-1][0]).days > 4
            or any((b[0] - a[0]).days > 10 for a, b in zip(points, points[1:]))):
        return result
    slopes = [(b[1] - a[1]) / (b[0] - a[0]).days
              for i, a in enumerate(points) for b in points[i+1:]]
    slope = median(slopes)
    food = mean(intake[d] for d in matched)
    wearable = mean(expenditure[d] for d in matched)
    estimate = food - 7700 * slope
    if estimate <= 0:
        return result
    return {**result, "status": "estimated", "value": estimate,
            "slope_kg_day": slope, "wearable_mean": wearable,
            "difference": estimate - wearable, "difference_pct": 100 * (estimate / wearable - 1),
            "slope_sensitivity_range": [food - 7700 * max(slopes), food - 7700 * min(slopes)]}


def sleep_duration(data):
    stages = [number(data.get(k)) for k in
              ("lightsleepduration", "deepsleepduration", "remsleepduration")]
    if any(v is None for v in stages):
        return None
    return sum(stages)


def load_stats(values):
    if len(values) != 7 or any(number(v) is None for v in values):
        return {"monotony": None, "strain": None}
    sd = pstdev(values)
    monotony = mean(values) / sd if sd else None
    return {"monotony": monotony, "strain": sum(values) * monotony if monotony else None}


def correlation(pairs):
    """Descriptive Pearson association, no independence or causal claim."""
    clean = [(x, y) for x, y in pairs if number(x, -float("inf")) is not None
             and number(y, -float("inf")) is not None]
    n = len(clean)
    result = {"n": n, "r": None, "status": "insufficient_data"}
    if n < 20:
        return result
    xs, ys = zip(*clean)
    mx, my = mean(xs), mean(ys)
    den = sqrt(sum((x-mx)**2 for x in xs) * sum((y-my)**2 for y in ys))
    if den:
        result.update(r=sum((x-mx)*(y-my) for x, y in clean)/den, status="descriptive")
    return result
