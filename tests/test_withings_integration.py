"""Synthetic app-level tests. No network, private records, real tokens or production DB."""
from contextlib import nullcontext
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from app import create_app, db
from app.withings_models import Coverage, Observation
from app.services import withings_sync as sync
from app.services.withings_health import readiness, union_sleep, circular_sd, workout_match
from app.integrations.withings_client import WithingsError
from app.services.withings_metrics import day_bounds


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("WITHINGS_ENABLED","true")
    monkeypatch.setenv("WITHINGS_TIMEZONE","Australia/Sydney")
    monkeypatch.setenv("WITHINGS_HRV_ACCEPTED_QUALITY","")
    application=create_app({"TESTING":True,"WTF_CSRF_ENABLED":False,
        "SQLALCHEMY_DATABASE_URI":"sqlite:///"+str(tmp_path/"test.sqlite"),
        "LIFE_DATA_SOURCE":"local","MFP_DATA_DIR":str(tmp_path/"no-food")})
    application.instance_path=str(tmp_path/"instance")
    return application


class Fake:
    store=SimpleNamespace(lock=nullcontext(),load=lambda:{"userid":"synthetic"})
    def __init__(self, fail=False):
        self.fail=fail
        self.calls=[]
    def pages(self,path,action,**params):
        self.calls.append(action)
        if action=="getactivity":
            yield {"activities":[{"date":params["startdateymd"],"deviceid":"synthetic",
                                  "totalcalories":2400,"calories":400,"steps":8000,"active":3600}]}
        elif action=="getworkouts":
            if self.fail:
                raise WithingsError("permission_denied")
            yield {"series":[]}
        elif action=="getsummary":
            yield {"series":[]}
        elif action=="getmeas":
            yield {"measuregrps":[]}
        elif action=="getintradayactivity":
            yield {"series":{}}
        elif action=="get":
            yield {"series":[]}


def test_sync_partial_resume_and_idempotence(app):
    day=sync.today()-timedelta(days=3)
    with app.app_context():
        fake=Fake(True)
        first=sync.sync(day,day,api=fake)
        assert first["status"]=="partial"
        assert Observation.query.count()==1
        account=sync.bound_account()
        assert db.session.get(Coverage,(account,"workouts",day)).status=="permission_denied"
        fake=Fake()
        result=sync.sync(day,day,api=fake,resume=True)
        assert result["status"]=="success"
        assert fake.calls==["getworkouts"]
        assert Observation.query.count()==1
        assert sync.sync(day,day,api=Fake())["status"]=="success"
        assert Observation.query.count()==1
        assert sync.status()["datasets"]["activity"]["observations"]==1


def test_render_tabs_and_range(app):
    day=sync.today()-timedelta(days=3)
    with app.app_context():
        assert sync.sync(day,day,api=Fake())["status"]=="success"
    client=app.test_client()
    for name in ("overview","energy","activity","sleep","recovery","cardiovascular","insights"):
        response=client.get("/health-dashboard/"+name+"?from="+str(day)+"&to="+str(day))
        assert response.status_code==200
        assert b"Daily observations" in response.data
    result=client.get("/api/v1/health/summary?from="+str(day)+"&to="+str(day)).json["data"]
    assert result["mean"]==2400
    assert result["rows"][0]["steps"]==8000
    assert result["rows"][0]["intake"] is None
    assert client.get("/api/v1/health/summary?from=bad").status_code==400
    for path in ("/","/goals","/finance/budget","/fitness/strength","/health"):
        assert client.get(path).status_code==200


def test_goal_versions(app):
    from app.goals import save, active, version
    day=sync.today()-timedelta(days=1)
    with app.app_context():
        sync.sync(day,day,api=Fake())
        save({"key":"health_steps","target":"10000","version_id":"","direction":"increase"})
        old=active("health_steps")
        oldid=old.id
        save({"key":"health_steps","target":"12000","version_id":str(oldid),"direction":"increase"})
        assert version(old).outcome["target"]==10000
        assert float(active("health_steps").target)==12000


def test_health_pages_with_gaps_before_first_import(app):
    day=sync.today()-timedelta(days=3)
    with app.app_context():
        sync.sync(day,day,api=Fake())
    client=app.test_client()
    assert client.get("/health-dashboard/overview").status_code==200
    response=client.get("/api/v1/health/summary")
    assert response.status_code==200
    missing=next(r for r in response.json["data"]["rows"] if r["date"]==str(day-timedelta(days=1)))
    assert missing["total"] is None
    assert missing["balance"] is None
    assert missing["deficit"] is None


def test_conflicting_records_roll_back(app):
    day=sync.today()-timedelta(days=1)
    with app.app_context():
        sync.sync(day,day,api=Fake())
        class Conflict(Fake):
            def pages(self,path,action,**params):
                if action=="getactivity":
                    yield {"activities":[{"date":str(day),"deviceid":"synthetic","steps":1},
                                         {"date":str(day),"deviceid":"synthetic","steps":2}]}
                else:
                    yield from super().pages(path,action,**params)
        assert sync.sync(day,day,api=Conflict())["status"]=="partial"
        assert Observation.query.one().payload["steps"]==8000


def test_readiness_no_future_and_missing():
    base={"hrv":40,"sleep_hr":55,"sleep_hours":8,"efficiency":90}
    previous=[base.copy() for _ in range(14)]
    scored=readiness(base,previous)
    assert 0<=scored["score"]<=100
    assert readiness({**base,"hrv":60},previous)["score"]>=scored["score"]
    assert readiness({**base,"hrv":None},previous)["score"] is None
    assert readiness(base,previous[:13])["score"] is None


def test_sleep_overlap_and_clock():
    day=date(2026,7,2)
    start,_=day_bounds(day)
    main={"startdate":start-3600*6,"enddate":start+3600*2,
          "data":{"lightsleepduration":3600*4,"deepsleepduration":3600*2,"remsleepduration":3600}}
    assert union_sleep([main])[0]==main
    assert union_sleep([main,{**main,"startdate":main["startdate"]+60}])[0] is None
    assert circular_sd([1435,5,1438,2,1,3,0])<10


def test_ambiguous_workout_match():
    from datetime import datetime, timezone
    w={"startdate":100,"enddate":200}
    s=SimpleNamespace(id="a",started=datetime.fromtimestamp(100,timezone.utc),
                      ended=datetime.fromtimestamp(200,timezone.utc))
    assert workout_match([w],[s])=={0:"a"}
    assert workout_match([w,w],[s])=={0:"ambiguous",1:"ambiguous"}
