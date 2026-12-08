"""Store connectivity incidents."""

import sqlalchemy as sa
from alembic import op

revision = "0003_connectivity_incidents"
down_revision = "0002_device_traffic"
branch_labels = None
depends_on = None


def upgrade():
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table("connectivity_incidents"):
        return
    op.create_table(
        "connectivity_incidents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("target", sa.String(80), nullable=False),
        sa.Column("scope", sa.String(20), nullable=False),
        sa.Column("subject", sa.String(120), nullable=False),
        sa.Column("router_id", sa.Integer(), sa.ForeignKey("routers.id", ondelete="SET NULL")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("ended_reason", sa.String(20)),
    )
    op.create_index("ix_connectivity_incidents_started_at", "connectivity_incidents", ["started_at"])
    op.create_index(
        "ux_incident_active_target", "connectivity_incidents", ["target"], unique=True,
        sqlite_where=sa.text("ended_at IS NULL"), postgresql_where=sa.text("ended_at IS NULL"),
    )


def downgrade():
    op.drop_table("connectivity_incidents")
