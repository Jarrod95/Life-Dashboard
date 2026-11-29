"""Add local Withings tables; preserve observations on downgrade."""
from alembic import op
from app.withings_models import Observation, Coverage, DiaryComplete

revision = "003_withings"
down_revision = "002_goal_versions"
branch_labels = None
depends_on = None


def upgrade():
    for model in (Observation, Coverage, DiaryComplete):
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    # Additive schema; retain health data on code rollback.
    pass
