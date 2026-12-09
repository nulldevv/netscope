"""Persist OpenWrt connection settings."""

import sqlalchemy as sa
from alembic import op

revision = "0005_openwrt_monitoring"
down_revision = "0004_snmp_monitoring"
branch_labels = None
depends_on = None


def upgrade():
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("routers")
        if any(column["name"] == "openwrt_options" for column in columns):
            return
    op.add_column("routers", sa.Column("openwrt_options", sa.JSON()))


def downgrade():
    op.drop_column("routers", "openwrt_options")
