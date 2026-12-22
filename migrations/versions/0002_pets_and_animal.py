"""Pet registry, event animal and event-to-pet assignment.

Explicit DDL mirroring services/backend/db.py, following the 0001 revision's
conventions. ``events.animal`` records which COCO class the detector saw;
``events.pet_id`` is the manual review assignment and is set to NULL when a
pet is deleted.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_pets_and_animal"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pets",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False, unique=True),
        sa.Column("species", sa.String(40), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    # Batch mode because SQLite cannot ALTER TABLE ADD COLUMN with a foreign key.
    with op.batch_alter_table("events") as batch:
        batch.add_column(sa.Column("animal", sa.String(40), nullable=True))
        batch.add_column(
            sa.Column(
                "pet_id",
                sa.String(36),
                sa.ForeignKey("pets.id", ondelete="SET NULL", name="fk_events_pet_id"),
                nullable=True,
            )
        )
    op.create_index("ix_events_pet_id", "events", ["pet_id"])


def downgrade() -> None:
    op.drop_index("ix_events_pet_id", table_name="events")
    with op.batch_alter_table("events") as batch:
        batch.drop_column("pet_id")
        batch.drop_column("animal")
    op.drop_table("pets")
