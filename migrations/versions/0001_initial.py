"""Initial event and configuration tables.

Explicit DDL mirroring services/backend/db.py. Earlier revisions called
``Base.metadata.create_all`` here, which silently tracked whatever models the
live application code defined; explicit statements keep the migration stable
as the models evolve. Databases created by ``create_all`` keep this revision
stamp — the emitted schema is identical. No server defaults are declared
because ``create_all`` never emitted them either; the ORM supplies defaults.
"""

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("camera_id", sa.String(80), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("rule_label", sa.String(40), nullable=False),
        sa.Column("reviewed_label", sa.String(40), nullable=True),
        sa.Column("review_status", sa.String(20), nullable=False),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("zone_dwell_ms", sa.Integer(), nullable=False),
        sa.Column("max_confidence", sa.Float(), nullable=False),
        sa.Column("detector_version", sa.String(120), nullable=False),
        sa.Column("interruption_reason", sa.Text(), nullable=True),
    )
    op.create_index("ix_events_started_at", "events", ["started_at"])
    op.create_index("ix_events_status", "events", ["status"])
    op.create_index("ix_events_review_status", "events", ["review_status"])
    op.create_table(
        "media",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "event_id",
            sa.String(36),
            sa.ForeignKey("events.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("bytes", sa.Integer(), nullable=False),
    )
    op.create_table(
        "zones",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("camera_id", sa.String(80), nullable=False, index=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("polygon_json", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "settings",
        sa.Column("key", sa.String(120), primary_key=True),
        sa.Column("value_json", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("settings")
    op.drop_table("zones")
    op.drop_table("media")
    op.drop_table("events")
