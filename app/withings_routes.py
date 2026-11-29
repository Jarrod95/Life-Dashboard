"""Existing local-admin guarded Health pages and JSON endpoints."""
from datetime import date, timedelta
from threading import Thread
from flask import Blueprint, current_app, jsonify, render_template, request, redirect
from app import db
from app.graph_routes import local_admin_guard
from app.services import withings_sync as sync
from app.services.withings_health import report, _food
from app.withings_models import DiaryComplete

pages = Blueprint("withings_pages", __name__)
api = Blueprint("withings_api", __name__, url_prefix="/api/v1/health")
TABS = {"overview":"Overview","energy":"Energy balance","activity":"Activity",
        "sleep":"Sleep","recovery":"Recovery","cardiovascular":"Cardiovascular","insights":"Insights"}


def bounds():
    end=date.fromisoformat(request.args["to"]) if request.args.get("to") else sync.today()
    period=request.args.get("period","30")
    start=date.fromisoformat(request.args["from"]) if request.args.get("from") else (
        sync.start_day() if period=="all" else end-timedelta(days=int(period)-1))
    if period not in ("7","30","90","365","all","custom") or start>end or end>sync.today() or (end-start).days>3660:
        raise ValueError("Invalid date range")
    return start,end


@pages.before_request
@api.before_request
def guard():
    return local_admin_guard()


@pages.get("/health-dashboard")
@pages.get("/health-dashboard/<tab>")
def page(tab="overview"):
    if tab not in TABS:
        return "Unknown health tab",404
    try:
        start,end=bounds()
        data=report(start,end)
    except (ValueError,OverflowError):
        return "Invalid dates",400
    return render_template("withings.html",title="Health · "+TABS[tab],section="health-dashboard",
        tabs=TABS,tab=tab,data=data,start=start,end=end,status=sync.status())


@api.get("/summary")
def summary():
    try:
        start,end=bounds()
    except (ValueError,OverflowError):
        return jsonify(error={"code":"invalid_dates"}),400
    return jsonify(data=report(start,end),meta=sync.status())


@api.get("/withings/status")
def status():
    return jsonify(data=sync.status())


@api.post("/withings/sync")
def sync_now():
    if not sync.enabled() or not sync.bound_account():
        return jsonify(error={"code":"not_connected"}),400
    app=current_app._get_current_object()
    def run():
        with app.app_context():
            try:
                sync.sync(sync.today()-timedelta(days=1),sync.today())
            except Exception:
                app.logger.warning("Withings manual sync failed; inspect CLI status")
    Thread(target=run,daemon=True,name="withings-manual").start()
    return jsonify(data={"status":"queued"}),202


@pages.post("/health-dashboard/confirm-diary")
def confirm_diary():
    try:
        day=date.fromisoformat(request.form["day"])
        if day>=sync.today():
            raise ValueError()
        entry=_food().get(day)
        from app.services.withings_metrics import number
        value=number(entry.get("calories")) if entry else None
        if value is None:
            raise ValueError()
        existing=db.session.get(DiaryComplete,day)
        if request.form.get("action")=="revoke":
            if existing:
                db.session.delete(existing)
        elif request.form.get("action")=="confirm":
            if existing:
                existing.calories=value
            else:
                db.session.add(DiaryComplete(day=day,calories=value))
        else:
            raise ValueError()
        db.session.commit()
    except (ValueError,KeyError):
        db.session.rollback()
        return "No complete historical diary available to confirm",400
    return redirect("/health-dashboard/energy")
