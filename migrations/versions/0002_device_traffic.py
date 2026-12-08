"""Store per-device traffic samples."""

import sqlalchemy as sa
from alembic import op

revision = "0002_device_traffic"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table("device_traffic_metrics"):
        return
    op.create_table(
        "device_traffic_metrics",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("device_id", sa.Integer(), sa.ForeignKey("network_devices.id", ondelete="CASCADE"), nullable=False),
        sa.Column("download_bps", sa.Float()),
        sa.Column("upload_bps", sa.Float()),
        sa.Column("total_download_bytes", sa.BigInteger()),
        sa.Column("total_upload_bytes", sa.BigInteger()),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_device_traffic_device_recorded", "device_traffic_metrics", ["device_id", "recorded_at", "id"])


def downgrade():
    op.drop_table("device_traffic_metrics")
