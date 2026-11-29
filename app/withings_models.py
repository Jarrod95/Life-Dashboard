"""Local observation store, resumable coverage and explicit diary completeness."""
from app import db
from app.models import utcnow


class Observation(db.Model):
    __tablename__ = "withings_observations"
    account = db.Column(db.String(64), primary_key=True)
    dataset = db.Column(db.String(24), primary_key=True)
    key = db.Column(db.String(64), primary_key=True)
    day = db.Column(db.Date, nullable=False)
    timestamp = db.Column(db.BigInteger)
    payload = db.Column(db.JSON, nullable=False)
    origin = db.Column(db.String(12), nullable=False)
    updated = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    __table_args__ = (db.Index("ix_withings_day", "account", "dataset", "day"),
                      db.Index("ix_withings_timestamp", "account", "dataset", "timestamp"))


class Coverage(db.Model):
    __tablename__ = "withings_coverage"
    account = db.Column(db.String(64), primary_key=True)
    dataset = db.Column(db.String(24), primary_key=True)
    day = db.Column(db.Date, primary_key=True)
    status = db.Column(db.String(32), nullable=False)
    count = db.Column(db.Integer, nullable=False, default=0)
    checked = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
    last_success = db.Column(db.DateTime(timezone=True))


class DiaryComplete(db.Model):
    __tablename__ = "withings_diary_complete"
    day = db.Column(db.Date, primary_key=True)
    calories = db.Column(db.Float, nullable=False)
    confirmed = db.Column(db.DateTime(timezone=True), default=utcnow, nullable=False)
