"""Eligibility-gated exploratory health analytics. No clinical interpretations."""
from datetime import date
from statistics import mean
from app.services.withings_metrics import number, correlation

CATEGORIES={1:"Walk",2:"Run",3:"Hike",6:"Cycling",7:"Swimming",16:"Weights",
            17:"Fitness",18:"Elliptical",187:"Rowing",306:"Indoor walk",
            307:"Indoor run",308:"Indoor cycling",498:"Trail run"}
CARDIO={1,2,3,6,7,18,187,306,307,308,498}


def efficiency_percent(value):
    # Withings exports can report fractions; reject impossible values.
    v=number(value)
    if v is None or v>100:
        return None
    return v*100 if v<=1 else v


def recovery(samples, end, other_intervals=()):
    """Observed HR at end and +60/+120 seconds, with ±10s tolerance; no interpolation."""
    def nearest(t):
        points=[(abs(ts-t),ts,v) for ts,v in samples.items()
                if abs(ts-t)<=10 and number(v,1) is not None]
        return min(points)[2] if points else None
    endpoint=nearest(end)
    out={}
    for minutes in (1,2):
        target=end+60*minutes
        value=nearest(target)
        occupied=any(a<target+10 and b>end+10 for a,b in other_intervals)
        out["hrr"+str(minutes)]=endpoint-value if endpoint is not None and value is not None and not occupied else None
    return out


def pace_group(category, distance_m, duration_min):
    # Compare within activity type and 0.5 km/h speed bins; no manual distance.
    if category not in CARDIO or number(distance_m,1) is None or number(duration_min,1) is None:
        return None
    speed=distance_m/1000/(duration_min/60)
    return (category,round(speed*2)/2)


def regularity(segments):
    """Compare observed sleep/wake classifications 24h apart; ≥90% full-day coverage.
    UTC 5-min bins; call only for days without local DST transitions. No off-wrist inference.
    """
    slots={}
    for lo,hi,state in segments:
        if state not in (0,1,2,3) or hi<=lo:
            continue
        for slot in range((lo+299)//300,hi//300):
            slots.setdefault(slot,set()).add(int(state!=0))
    valid={k:next(iter(v)) for k,v in slots.items() if len(v)==1}
    paired=[(v,valid[k-288]) for k,v in valid.items() if k-288 in valid]
    # Seven complete-day equivalents; partial sleep-only nights cannot qualify.
    days={k//288 for k in valid}
    if len(days)<8 or len(valid)<.9*288*len(days) or len(paired)<.9*288*7:
        return {"value":None,"pairs":len(paired),"status":"insufficient_full_day_epochs"}
    return {"value":200*mean(a==b for a,b in paired)-100,"pairs":len(paired),"status":"estimated"}


def sleep_window(rows):
    """Predeclared duration bands; report descriptive means only."""
    groups={label:[] for label in ("under 7h","7–8h","8–9h","9h or more")}
    for sleep,score in rows:
        if sleep is None or score is None:
            continue
        label="under 7h" if sleep<7 else "7–8h" if sleep<8 else "8–9h" if sleep<9 else "9h or more"
        groups[label].append(score)
    result=[{"band":k,"n":len(v),"mean":mean(v) if len(v)>=10 else None} for k,v in groups.items()]
    return {"groups":result,"status":"descriptive" if sum(x["mean"] is not None for x in result)>=2 else "insufficient_data"}


def residual_model(rows):
    """Fit expenditure ~ dated weight + activity minutes, validate chronologically.
    Descriptive residual drift only when held-out MAE beats training-mean benchmark.
    """
    clean=[(w,a,e) for w,a,e in rows if all(number(v,1) is not None for v in (w,a,e))]
    result={"status":"insufficient_data","n":len(clean),"residual_change":None}
    if len(clean)<80:
        return result
    train,test=clean[:-20],clean[-20:]
    mw,ma,me=(mean(c) for c in zip(*train))
    xx=sum((w-mw)**2 for w,a,e in train)
    yy=sum((a-ma)**2 for w,a,e in train)
    xy=sum((w-mw)*(a-ma) for w,a,e in train)
    xe=sum((w-mw)*(e-me) for w,a,e in train)
    ye=sum((a-ma)*(e-me) for w,a,e in train)
    den=xx*yy-xy*xy
    if den<=1e-9:
        return result
    bw,ba=(xe*yy-ye*xy)/den,(ye*xx-xe*xy)/den
    residuals=[e-(me+bw*(w-mw)+ba*(a-ma)) for w,a,e in test]
    mae=mean(abs(x) for x in residuals)
    benchmark=mean(abs(e-me) for w,a,e in test)
    result.update(mae=mae,benchmark_mae=benchmark)
    if mae>=benchmark:
        return {**result,"status":"model_not_validated"}
    return {**result,"status":"descriptive","residual_change":mean(residuals[-10:])-mean(residuals[:10])}


def scan_associations(scans, rows):
    """Adjacent dated scan intervals, no lookahead; coverage-gated."""
    by_day={date.fromisoformat(r["date"]):r for r in rows if not r["partial"]}
    fat_pairs=[]
    vo2_pairs=[]
    for i,(d,ffm,fat) in enumerate(scans):
        prior=[(day,r["vo2max"]) for day,r in by_day.items()
               if 0<=(d-day).days<=30 and r["vo2max"] is not None]
        if ffm is not None and prior:
            vo2_pairs.append((ffm,max(prior)[1]))
        if i==0:
            continue
        start,_,previous_fat=scans[i-1]
        length=(d-start).days
        if length<28 or previous_fat is None or fat is None:
            continue
        vals=[r["total"] for day,r in by_day.items() if start<day<=d and r["total"] is not None]
        if len(vals)>=.9*length:
            fat_pairs.append((mean(vals),(fat-previous_fat)*30/length))
    return [dict(name="Mean expenditure vs subsequent DEXA fat change per 30 days",**correlation(fat_pairs)),
            dict(name="DEXA fat-free mass vs prior VO₂ max",**correlation(vo2_pairs))]
