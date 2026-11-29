"""Versioned, local-only analytics. Source gaps are represented by null."""
from collections import defaultdict
import os
from datetime import date, datetime, timedelta, timezone
from math import cos, pi, sin, sqrt
from statistics import mean, median, pstdev
from zoneinfo import ZoneInfo
from flask import g as app_context
from app import db
from app.withings_models import Observation, DiaryComplete
from app.services.withings_sync import bound_account, today, tz
from app.services.withings_metrics import (number, energy, rolling, calibration,
                                          katch_mcardle, sleep_duration, load_stats, correlation, day_bounds)

from app.services.withings_advanced import (CATEGORIES, CARDIO, efficiency_percent, recovery,
    pace_group, regularity, sleep_window, residual_model, scan_associations)

VERSION = "health-v2"
GOALS = {
    "health_steps": ("Daily steps", "steps", "steps", 10000),
    "health_sleep": ("Sleep duration", "h", "sleep_hours", 8),
    "health_moderate": ("Weekly moderate activity", "min", "weekly_moderate", 150),
    "health_vo2": ("VO₂ max", "mL/kg/min", "vo2max", 50),
    "health_consistency": ("Sleep timing variation", "min", "bedtime_variability", 60),
    "health_efficiency": ("Sleep efficiency", "%", "efficiency", 90),
    "health_hr": ("Sleeping HR (resting proxy)", "bpm", "sleep_hr", None),
    "health_hrv": ("Overnight RMSSD", "ms", "hrv", None),
}
WEIGHTS = {"hrv": 30, "sleep_hr": 20, "sleep_hours": 20, "efficiency": 10,
           "load": 10, "temperature": 5, "respiration": 5}


def avg(values):
    values = [v for v in values if v is not None]
    return mean(values) if values else None


def med(values):
    values = [v for v in values if v is not None]
    return median(values) if values else None


def unique(rows, field):
    values = {number(r.get(field)) for r in rows}
    return next(iter(values)) if len(values) == 1 else None


def clip(value):
    return max(0, min(100, value))


def readiness(row, previous, target=8):
    components = {}
    for field, weight in WEIGHTS.items():
        value = row.get(field)
        baseline = [r[field] for r in previous[-28:] if r.get(field) is not None]
        if value is None or len(baseline) < 14:
            continue
        center = median(baseline)
        mad = median(abs(v-center) for v in baseline)
        # Stable absolute floors avoid division by zero on constant series.
        floor = {"hrv": 5, "sleep_hr": 3, "sleep_hours": .5, "efficiency": 3,
                 "load": 15, "temperature": .2, "respiration": 1}[field]
        z = (value-center)/max(floor, 1.4826*mad)
        if field == "sleep_hours":
            score = clip(100*value/target)
        elif field in ("hrv", "efficiency"):
            score = clip(75+15*z)
        elif field in ("temperature", "respiration"):
            score = clip(85-20*abs(z))
        else:
            score = clip(85-20*max(0,z))
        components[field] = dict(score=round(score, 1), baseline=center, n=len(baseline), weight=weight)
    weight = sum(x["weight"] for x in components.values())
    required = {"hrv", "sleep_hr", "sleep_hours"}
    score = (sum(x["score"]*x["weight"] for x in components.values())/weight
             if weight >= 70 and required.issubset(components) else None)
    return {"score": round(score, 1) if score is not None else None,
            "weight": weight, "components": components,
            "missing": sorted(set(WEIGHTS)-set(components))}


def circular_sd(minutes):
    if len(minutes) < 7:
        return None
    radians = [m*2*pi/1440 for m in minutes]
    resultant = min(1, sqrt(mean(cos(x) for x in radians)**2+mean(sin(x) for x in radians)**2))
    if resultant <= 0:
        return None
    from math import log
    return sqrt(-2*log(resultant))*1440/(2*pi)


def local_minute(stamp):
    dt = datetime.fromtimestamp(stamp, ZoneInfo(tz()))
    return dt.hour*60+dt.minute


def union_sleep(sessions):
    """Select longest non-conflicting main session; overlapping summaries are ambiguous."""
    eligible = []
    for row in sessions:
        duration = sleep_duration(row.get("data", {}))
        if duration is not None and duration > 0 and duration <= row["enddate"]-row["startdate"]:
            eligible.append((duration, row))
    if not eligible:
        return None, [], "missing"
    eligible.sort(key=lambda p: p[0], reverse=True)
    duration, main = eligible[0]
    naps = []
    for seconds, row in eligible[1:]:
        if any(max(row["startdate"], other["startdate"]) < min(row["enddate"], other["enddate"])
               for other in [main, *naps]):
            return None, [], "overlapping_sessions"
        naps.append(row)
    return main, naps, "longest_session_proxy"


def _food():
    from app.mfp import load
    try:
        rows = load("daily")
    except (OSError, ValueError):
        return {}
    grouped = defaultdict(list)
    for row in rows:
        grouped[date.fromisoformat(row["date"])].append(row)
    return {d: rs[0] for d, rs in grouped.items() if len(rs)==1}


def _weights():
    from app.mfp import load
    from app.body_composition import rows
    grouped = defaultdict(list)
    try:
        for row in load("weight"):
            if number(row.get("weight_kg")) not in (None,0):
                grouped[date.fromisoformat(row["date"])].append(row["weight_kg"])
    except (OSError, ValueError):
        pass
    manual = {date.fromisoformat(r["date"]):r.get("Weight") for r in rows("manual")}
    # Use a single source for calibration; no blending of potentially different scales.
    if grouped:
        return {d:median(v) for d,v in grouped.items()}, "MyFitnessPal"
    return {d:v for d,v in manual.items() if number(v) not in (None,0)}, "Manual workbook"


def _ffm():
    from app.body_composition import rows
    result = {}
    for r in rows("dexa"):
        w, f = number(r.get("Total Mass")), number(r.get("Fat Mass"))
        if w is not None and f is not None and w > f:
            result[date.fromisoformat(r["date"])] = w-f
    return result


def _training(start, end):
    from app.gymday import GymSession, GymSessionExercise, GymExercise, GymSet, e1rm, set_volume
    sessions = GymSession.query.filter(GymSession.active.is_(True),
        GymSession.local_date.between(start,end)).all()
    days = defaultdict(lambda: {"sessions": [], "volume": 0, "exercises": {}, "legs": False})
    for s in sessions:
        days[s.local_date]["sessions"].append(s)
    q = db.session.query(GymSession, GymExercise, GymSet).select_from(GymSession).join(
        GymSessionExercise, GymSessionExercise.session_id==GymSession.id).join(
        GymExercise, GymExercise.id==GymSessionExercise.exercise_id).join(
        GymSet, GymSet.session_exercise_id==GymSessionExercise.id).filter(
        GymSession.active.is_(True), GymSession.local_date.between(start,end),
        GymSet.complete.is_(True), GymSet.warmup.is_(False), GymSet.drop_set.is_(False))
    for s, e, st in q:
        row = days[s.local_date]
        row["volume"] += set_volume(st)
        estimate = e1rm(st)
        if estimate is not None:
            row["exercises"][e.name+" ("+str(e.id)+")"] = max(estimate, row["exercises"].get(e.name+" ("+str(e.id)+")",0))
        if any(x in str(e.primary_muscles).lower() for x in ("quad","hamstring","glute","calf")):
            row["legs"] = True
    return days


def _epoch(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).timestamp() if value.tzinfo is None else value.timestamp()


def workout_match(workouts, gym):
    candidates = []
    for i,w in enumerate(workouts):
        for j,s in enumerate(gym):
            a,b = _epoch(s.started),_epoch(s.ended)
            if a is None or b is None or b<=a:
                continue
            overlap = min(w["enddate"],b)-max(w["startdate"],a)
            if overlap>0 and overlap/max(w["enddate"]-w["startdate"],b-a)>=.5:
                candidates.append((i,j))
    return {i: (gym[j].id if sum(a==i for a,b in candidates)==1
                 and sum(b==j for a,b in candidates)==1 else "ambiguous")
            for i,j in candidates}


def daily(start, end, *, details=True, regularity_from=None):
    account = bound_account()
    if not account:
        return []
    food = _food()
    weights, weight_source = _weights()
    ffm = _ffm()
    training = _training(start,end)
    confirmed = {r.day:r.calories for r in DiaryComplete.query.filter(DiaryComplete.day.between(start,end))}
    q = Observation.query.filter_by(account=account).filter(
        Observation.day.between(start-timedelta(days=1),end))
    grouped = defaultdict(lambda:defaultdict(list))
    # Group summaries; sensor rows are streamed separately and reduced to daily aggregates.
    for obs in q.filter(Observation.dataset.in_(("activity","sleep","workouts","measurements"))).yield_per(500):
        grouped[obs.day][obs.dataset].append(obs.payload)
    nights = {}
    for d, g in grouped.items():
        nights[d] = union_sleep(g["sleep"])
    sensors = defaultdict(lambda: defaultdict(list))
    hrv_points=defaultdict(lambda:defaultdict(dict))
    step_points=defaultdict(dict)
    heart_points=defaultdict(dict)
    interval_points=defaultdict(dict)
    sleep_epochs=[]
    try:
        accepted_quality={float(x.strip()) for x in os.getenv("WITHINGS_HRV_ACCEPTED_QUALITY","").split(",") if x.strip()}
    except ValueError:
        accepted_quality=set()
    bins = defaultdict(set)
    hours = defaultdict(lambda: defaultdict(float))
    if details:
        for obs in q.filter(Observation.dataset.in_(("intraday","sleep_detail"))).yield_per(500):
            row = obs.payload
            if obs.timestamp is None:
                continue
            if obs.dataset=="intraday":
                bins[obs.day].add(obs.timestamp//3600)
                dt = datetime.fromtimestamp(obs.timestamp, ZoneInfo(tz()))
                steps = number(row.get("steps"))
                if steps is not None:
                    key=(obs.timestamp,dt.hour)
                    values=step_points[obs.day].setdefault(key,set())
                    values.add(steps)
                for field in ("heart_rate",):
                    v=number(row.get(field),1)
                    if v is not None:
                        sensors[obs.day][field].append(v)
                        heart_points[obs.day].setdefault(obs.timestamp,set()).add(v)
                length=number(row.get("duration"),1)
                if length is not None and length<=3600 and steps is not None:
                    interval_points[obs.day].setdefault((obs.timestamp,length),set()).add(steps)
            elif obs.dataset=="sleep_detail" and row.get("state") in (0,1,2,3):
                sleep_epochs.append((row["startdate"],row["enddate"],row["state"]))
            for d in (obs.day,obs.day+timedelta(days=1)):
                main = nights.get(d,(None,[],None))[0]
                if not main or not main["startdate"]<=obs.timestamp<main["enddate"]:
                    continue
                for field in ("core_body_temperature","rr"):
                    v = number(row.get(field),1)
                    if v is not None:
                        sensors[d][field].append(v)
                # Official API calls this a quality score without a published cutoff.
                # An explicitly verified provider-quality allowlist is opt-in; never guess a threshold.
                for field in ("rmssd","sdnn1","sdnn_1"):
                    v=number(row.get(field),1)
                    if v is not None:
                        sensors[d][field+"_unqualified"].append(v)
                        quality=number(row.get("hrv_quality"))
                        if quality is not None and quality in accepted_quality:
                            normalized="sdnn" if field in ("sdnn1","sdnn_1") else "hrv"
                            hrv_points[d][normalized].setdefault(obs.timestamp,set()).add(v)
                break
    for day, points in step_points.items():
        for (_,hour),values in points.items():
            if len(values)==1:
                hours[day][hour]+=next(iter(values))
    def qualified(day,field):
        values=[next(iter(v)) for v in hrv_points[day][field].values() if len(v)==1]
        return median(values) if len(values)>=5 else None
    result = []
    d = start
    while d<=end:
        g = grouped[d]
        activity = g["activity"]
        food_row = food.get(d,{})
        intake = number(food_row.get("calories"))
        e = energy(activity,intake)
        main,naps,sleep_status = nights.get(d,(None,[],"missing"))
        sleep = main.get("data",{}) if main else {}
        duration = sleep_duration(sleep)
        sleep_hr = number(sleep.get("hr_average"),1)
        ffm_date = max((x for x in ffm if x<=d),default=None)
        mass = ffm.get(ffm_date)
        t = training.get(d)
        sessions = t["sessions"] if t else []
        workouts = g["workouts"]
        match = workout_match(workouts,sessions)
        workout_rows=[]
        heart={ts:next(iter(v)) for dd in (d,d+timedelta(days=1)) for ts,v in heart_points[dd].items() if len(v)==1}
        for i,w in enumerate(workouts):
            data=w.get("data",{})
            minutes=(w["enddate"]-w["startdate"])/60
            kcal=number(data.get("calories"))
            category=w.get("category")
            distance=number(data.get("distance"),1)
            pace=pace_group(category,distance,minutes)
            other=[(x["startdate"],x["enddate"]) for j,x in enumerate(workouts) if j!=i]
            workout_rows.append(dict(category=category,category_name=CATEGORIES.get(category,"Provider "+str(category)),minutes=minutes,kcal=kcal,
                distance_m=distance,speed_bin=pace[1] if pace else None,**recovery(heart,w["enddate"],other),
                kcal_min=kcal/minutes if kcal is not None and minutes else None,
                hr=number(data.get("hr_average"),1),intensity=data.get("intensity"),
                matched=match.get(i),start=w["startdate"],end=w["enddate"]))
        vo2=[number(m.get("value"),1) for m in g["measurements"] if m.get("type")==123]
        # Seconds and floors are retained in the provider's original units.
        active=unique(activity,"active")
        moderate=unique(activity,"moderate")
        intense=unique(activity,"intense")
        valid_food=intake is not None and confirmed.get(d)==intake
        complete=d<today()
        covered=len(bins[d])>=12 and bool(sensors[d]["heart_rate"])
        nonworkout=[]
        for (ts,length),values in interval_points[d].items():
            if len(values)==1 and not any(ts<w["enddate"] and ts+length>w["startdate"] for w in workouts):
                nonworkout.append((ts,ts+length,next(iter(values))))
        nonworkout.sort()
        # Overlapping sensor intervals are not summed.
        nonworkout_steps=sum(v for _,_,v in nonworkout) if nonworkout and all(a[1]<=b[0] for a,b in zip(nonworkout,nonworkout[1:])) else None
        record=dict(date=str(d),partial=not complete,**e,steps=unique(activity,"steps"),
            nonworkout_steps=nonworkout_steps,nonworkout_observed_intervals=len(nonworkout),
            distance_km=(v/1000 if (v:=unique(activity,"distance")) is not None else None),
            floors=unique(activity,"elevation"),active_min=active/60 if active is not None else None,
            moderate_min=moderate/60 if moderate is not None else None,
            intense_min=intense/60 if intense is not None else None,
            soft_min=(v/60 if (v:=unique(activity,"soft")) is not None else None),
            hr_avg=unique(activity,"hr_average"),hr_min=unique(activity,"hr_min"),
            hr_max=unique(activity,"hr_max"),hr_zones=[unique(activity,"hr_zone_"+str(i)) for i in range(4)],
            bins=len(bins[d]),hr_samples=len(sensors[d]["heart_rate"]),qualified=covered and complete,
            hourly_steps=dict(hours[d]),intake=intake,food_confirmed=valid_food,
            protein=number(food_row.get("protein_g")),weight=weights.get(d),weight_source=weight_source,
            ffm=mass,ffm_date=str(ffm_date) if ffm_date else None,bmr=katch_mcardle(mass),
            training="recorded GymDay session" if t else "no recorded training",
            volume=t["volume"] if t else None,exercises=t["exercises"] if t else {},legs=t["legs"] if t else False,
            density=(t["volume"]/(sum(s.duration for s in sessions)/60)
                     if t and all(s.duration and s.duration>0 for s in sessions) else None),
            workouts=workout_rows,load=active/60 if active is not None else None,
            sleep_status=sleep_status,sleep_hours=duration/3600 if duration is not None else None,
            stages={k:number(sleep.get(k+"sleepduration")) for k in ("light","deep","rem")},
            awake=number(sleep.get("wakeupduration")),awakenings=number(sleep.get("wakeupcount")),
            latency=number(sleep.get("durationtosleep")),sleep_score=number(sleep.get("sleep_score")),
            efficiency=efficiency_percent(sleep.get("sleep_efficiency")),
            sleep_hr=sleep_hr,respiration=number(sleep.get("rr_average"),1),
            wake_ts=main["enddate"] if main else None,
            earliest_gym=min((_epoch(s.started) for s in sessions if s.started),default=None),
            bedtime=local_minute(main["startdate"]) if main else None,
            wake=local_minute(main["enddate"]) if main else None,
            midpoint=local_minute((main["startdate"]+main["enddate"])/2) if main else None,
            naps=len(naps),hrv=qualified(d,"hrv"),sdnn=qualified(d,"sdnn"),hrv_raw=med(sensors[d]["rmssd_unqualified"]),
            hrv_samples=len(sensors[d]["rmssd_unqualified"]),temperature=med(sensors[d]["core_body_temperature"]),
            vo2max=med(vo2),hrr1=med([w["hrr1"] for w in workout_rows]),hrr2=med([w["hrr2"] for w in workout_rows]))
        result.append(record)
        d+=timedelta(days=1)
    # Store only the aggregate regularity result in the app context, never raw sensor detail in JSON.
    if regularity_from is not None:
        last=min(end,today()-timedelta(days=1))
        dates=[regularity_from+timedelta(days=i) for i in range(max(0,(last-regularity_from).days+1))]
        if dates and all(day_bounds(d,tz())[1]-day_bounds(d,tz())[0]==86400 for d in dates):
            lo,hi=day_bounds(dates[0],tz())[0],day_bounds(dates[-1],tz())[1]
            app_context.withings_regularity=regularity([(max(a,lo),min(b,hi),state) for a,b,state in sleep_epochs if a<hi and b>lo])
        else:
            app_context.withings_regularity={"value":None,"pairs":0,"status":"dst_or_empty_range"}
    return result


def goal_series(key, end, cadence=None):
    account=bound_account()
    if not account:
        return []
    first=db.session.query(db.func.min(Observation.day)).filter_by(account=account).scalar()
    if not first or first>end:
        return []
    field=GOALS[key][2]
    cache_key=(first,end)
    cache=app_context.setdefault("withings_goal_cache", {})
    if cache_key not in cache:
        cache[cache_key]=daily(first,end,details=bool(os.getenv("WITHINGS_HRV_ACCEPTED_QUALITY","").strip()))
    data=cache[cache_key]
    result=[]
    for i,row in enumerate(data):
        if row["partial"]:
            continue
        value=row.get(field)
        if field=="weekly_moderate":
            vals=[r["moderate_min"] for r in data[max(0,i-6):i+1]]
            value=sum(vals) if len(vals)==7 and all(v is not None for v in vals) else None
        elif field=="bedtime_variability":
            value=circular_sd([r["bedtime"] for r in data[max(0,i-6):i+1] if r["bedtime"] is not None])
        if cadence=="rolling_7_mean" and field not in ("weekly_moderate","bedtime_variability","vo2max"):
            vals=[r.get(field) for r in data[max(0,i-6):i+1]]
            value=avg(vals) if len(vals)==7 and sum(v is not None for v in vals)>=5 else None
        if value is not None:
            result.append((date.fromisoformat(row["date"]),value))
    return result


def report(start,end):
    # Lookback for causal historical baselines and 42-day calibration.
    records=daily(start-timedelta(days=42),end,regularity_from=start)
    sri=app_context.get("withings_regularity",{"value":None,"pairs":0,"status":"insufficient_data"})
    from app.models import Goal
    sleep_goal=Goal.query.filter_by(metric_key="health_sleep",status="active").first()
    target=float(sleep_goal.target) if sleep_goal else 8
    for i,row in enumerate(records):
        previous=records[max(0,i-28):i]
        row["readiness"]=readiness(row,previous,target) if not row["partial"] else {"score":None,"weight":0,"components":{},"missing":list(WEIGHTS)}
        row["sleep_debt"]=max(0,target-row["sleep_hours"]) if row["sleep_hours"] is not None and not row["partial"] else None
        last7=records[max(0,i-6):i+1]
        last28=records[max(0,i-27):i+1]
        loads=[r["load"] for r in last7]
        chronic=[r["load"] for r in last28]
        row.update(load_stats(loads))
        row["acute"]=avg(loads) if len(loads)==7 and None not in loads and not row["partial"] else None
        row["chronic"]=avg(chronic) if len(chronic)==28 and None not in chronic and not row["partial"] else None
        row["acute_chronic_ratio"]=row["acute"]/row["chronic"] if row["acute"] is not None and row["chronic"] else None
        if row["partial"]:
            row["monotony"]=row["strain"]=None
        row["stage_light_pct"],row["stage_deep_pct"],row["stage_rem_pct"]=[(100*row["stages"][k]/(row["sleep_hours"]*3600) if row["sleep_hours"] and row["stages"][k] is not None else None) for k in ("light","deep","rem")]
        row["energy_availability"]=(row["intake"]-sum(w["kcal"] for w in row["workouts"]))/row["ffm"] if row["food_confirmed"] and row["ffm"] and row["workouts"] and all(w["kcal"] is not None for w in row["workouts"]) else None
        for n in (7,14,30):
            row["tdee"+str(n)]=rolling({date.fromisoformat(x["date"]):x["total"]
                for x in records[max(0,i-n+1):i+1] if not x["partial"]},
                date.fromisoformat(row["date"]),n,minimum=max(1,int(n*.7)))["value"]
    selected=[r for r in records if r["date"]>=str(start)]
    historic=[r for r in selected if not r["partial"]]
    totals=[r["total"] for r in historic if r["total"] is not None]
    matched=[r for r in historic if r["balance"] is not None]
    cumulative=0
    for row in selected:
        if row["balance"] is not None and not row["partial"]:
            cumulative+=row["deficit"]
            row["cumulative_deficit"]=cumulative
        else:
            row["cumulative_deficit"]=None
    anchor=min(end,today()-timedelta(days=1))
    calib=calibration(anchor-timedelta(days=34),anchor,
        {date.fromisoformat(r["date"]):r["intake"] for r in records if r["food_confirmed"]},
        {date.fromisoformat(r["date"]):r["total"] for r in records},
        {date.fromisoformat(r["date"]):r["weight"] for r in records})
    insights=[]
    for name,x,y in (("Sleep vs intake","sleep_hours","intake"),("HRV vs training volume","hrv","volume"),
                     ("Steps vs weight","steps","weight"),("Expenditure vs weight","total","weight")):
        pairs=[(r[x],r[y]) for r in historic]
        insights.append(dict(name=name,**correlation(pairs)))
    exercises=defaultdict(list)
    for r in historic:
        for name,value in r["exercises"].items():
            exercises[name].append((r,value))
    for name, points in sorted(exercises.items()):
        for field,label in (("sleep_hours","Sleep"),("protein","Protein"),("deficit","Deficit")):
            # Previous-day food/energy, current wake-night sleep before most sessions.
            by_date={r["date"]:r for r in records}
            pairs=[]
            for row,value in points:
                prior=by_date.get(str(date.fromisoformat(row["date"])-timedelta(days=1)),{})
                if field=="sleep_hours" and (row["wake_ts"] is None or row["earliest_gym"] is None or row["earliest_gym"]<row["wake_ts"]):
                    continue
                pairs.append(((row if field=="sleep_hours" else prior).get(field),value))
            insights.append(dict(name=label+" vs "+name+" e1RM",**correlation(pairs)))
    by_date={r["date"]:r for r in records}
    insights.append(dict(name="Previous-day recorded cardio minutes vs subsequent leg-session volume",
        **correlation([(sum(w["minutes"] for w in prior["workouts"] if w["category"] in CARDIO),r["volume"])
            for r in historic if r["legs"] and (prior:=by_date.get(str(date.fromisoformat(r["date"])-timedelta(days=1)))) and any(w["category"] in CARDIO for w in prior["workouts"])])))
    insights.append(dict(name="Recovery vs estimated energy availability",**correlation([(r["readiness"]["score"],r["energy_availability"]) for r in historic])))
    from app.body_composition import rows as composition_rows
    scans=[]
    for scan in composition_rows("dexa",start=start,end=end):
        w=number(scan.get("Total Mass"))
        f=number(scan.get("Fat Mass"))
        scans.append((date.fromisoformat(scan["date"]),w-f if w is not None and f is not None and w>f else None,f))
    insights.extend(scan_associations(sorted(scans),historic))
    insights.append(dict(name="Steps vs observed seven-day weight change",
        **correlation([(row["steps"],row["weight"]-prior["weight"])
            for row in historic if row["weight"] is not None and (prior:=by_date.get(str(date.fromisoformat(row["date"])-timedelta(days=7)))) and prior["weight"] is not None])))
    pace_groups=defaultdict(list)
    for row in historic:
        for w in row["workouts"]:
            if w["speed_bin"] is not None and w["hr"] is not None:
                pace_groups[(w["category_name"],w["speed_bin"])].append(w["hr"])
    pace_report=[{"category":k[0],"speed_kmh":k[1],"mean_hr":mean(v) if len(v)>=5 else None,"n":len(v)} for k,v in sorted(pace_groups.items())]
    optimal=sleep_window([(row["sleep_hours"],row["readiness"]["score"]) for row in historic])
    residual=residual_model([(row["weight"],row["active_min"],row["total"]) for row in historic if row["qualified"]])
    weekdays=defaultdict(list)
    months=defaultdict(list)
    hourly=defaultdict(list)
    for row in historic:
        day=date.fromisoformat(row["date"])
        if row["total"] is not None:
            weekdays[day.weekday()].append(row["total"])
            months[row["date"][:7]].append(row["total"])
        for hour,steps in row["hourly_steps"].items():
            hourly[(day.weekday(),hour)].append(steps)
    steps=[r["steps"] for r in historic if r["steps"] is not None]
    latest=next((r for r in reversed(historic) if r["total"] is not None),None)
    return dict(version=VERSION,rows=selected,latest=latest,days=len(historic),valid_days=len(totals),
        mean=avg(totals),median=med(totals),range=[min(totals),max(totals)] if totals else None,
        qualified_mean=avg([r["total"] for r in historic if r["qualified"]]),
        qualified_days=sum(r["qualified"] and r["total"] is not None for r in historic),
        matched_days=len(matched),deficit=sum(r["deficit"] for r in matched) if matched else None,
        theoretical_weight_change=-sum(r["deficit"] for r in matched)/7700 if matched else None,
        training_mean=avg([r["total"] for r in historic if r["training"]=="recorded GymDay session"]),
        no_training_mean=avg([r["total"] for r in historic if r["training"]=="no recorded training"]),
        weekday_tdee=[{"day":k,"mean":mean(v),"n":len(v)} for k,v in sorted(weekdays.items())],
        monthly_tdee=[{"month":k,"mean":mean(v),"n":len(v)} for k,v in sorted(months.items())],
        hourly_heatmap=[{"weekday":k[0],"hour":k[1],"steps":mean(v),"n":len(v)} for k,v in sorted(hourly.items())],
        steps_cv=pstdev(steps)/mean(steps) if len(steps)>1 and mean(steps)>0 else None,
        regularity=sri,optimal_sleep=optimal,residual_model=residual,pace_report=pace_report,
        calibration=calib,insights=insights,sleep_target=target,sleep_debt=sum(r["sleep_debt"] for r in historic if r["sleep_debt"] is not None) if any(r["sleep_debt"] is not None for r in historic) else None,
        sleep_n=sum(r["sleep_hours"] is not None for r in historic),
        bedtime_variability=circular_sd([r["bedtime"] for r in historic if r["bedtime"] is not None]))
