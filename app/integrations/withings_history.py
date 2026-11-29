"""Reuse paginated monthly summaries during a day-checkpointed historical import."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


class HistoryClient:
    """Batch summaries only. Sensor requests retain the client's 24-hour windows."""

    def __init__(self, client, start, end, timezone):
        self.client = client
        self.store = client.store
        self.start, self.end = start, end
        self.timezone = ZoneInfo(timezone)
        self.cache = {}

    def pages(self, path, action, **params):
        actions = {
            ("/v2/measure", "getactivity"): "activities",
            ("/v2/measure", "getworkouts"): "series",
            ("/v2/sleep", "getsummary"): "series",
            ("/measure", "getmeas"): "measuregrps",
        }
        field = actions.get((path, action))
        if field is None:
            yield from self.client.pages(path, action, **params)
            return
        if action == "getmeas":
            day = datetime.fromtimestamp(params["startdate"], self.timezone).date()
        else:
            day = date.fromisoformat(params["startdateymd"])
        month = day.replace(day=1)
        next_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        key = (path, action, month)
        if key not in self.cache:
            start, end = max(month, self.start), min(next_month-timedelta(days=1), self.end)
            args = dict(params)
            if action == "getmeas":
                args.update(startdate=int(datetime.combine(start, datetime.min.time(), self.timezone).timestamp()),
                            enddate=int(datetime.combine(end+timedelta(days=1), datetime.min.time(), self.timezone).timestamp())-1)
            else:
                args.update(startdateymd=str(start), enddateymd=str(end))
            grouped = {}
            for body in self.client.pages(path, action, **args):
                if not isinstance(body.get(field), list):
                    raise TypeError("Invalid historical summary response")
                for row in body[field]:
                    if action == "getactivity":
                        observed = date.fromisoformat(row["date"])
                    else:
                        stamp = row["date"] if action == "getmeas" else row[
                            "enddate" if action == "getsummary" else "startdate"]
                        observed = datetime.fromtimestamp(stamp, self.timezone).date()
                    grouped.setdefault(observed, []).append(row)
            # Keep only one month per dataset in memory.
            self.cache = {k: v for k, v in self.cache.items() if k[:2] != key[:2]}
            self.cache[key] = grouped
        yield {field: self.cache[key].get(day, [])}
