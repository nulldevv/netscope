"""Persist Telegram commands and device notification preferences."""

import sqlalchemy as sa
from alembic import op

revision = "0008_telegram_controls"
down_revision = "0007_telegram_settings"
branch_labels = None
depends_on = None


def upgrade():
    existing = set() if op.get_context().as_sql else {
        column["name"] for column in sa.inspect(op.get_bind()).get_columns("telegram_settings")
    }
    for column in (
        sa.Column("last_update_id", sa.BigInteger()),
        sa.Column("last_update_at", sa.DateTime(timezone=True)),
        sa.Column("device_alerts_after", sa.Integer(), nullable=False, server_default="0"),
    ):
        if column.name not in existing:
            op.add_column("telegram_settings", column)


def downgrade():
    for name in ("device_alerts_after", "last_update_at", "last_update_id"):
        op.drop_column("telegram_settings", name)
