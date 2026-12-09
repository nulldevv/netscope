"""Persist local web API settings for ASUS and Keenetic."""

import sqlalchemy as sa
from alembic import op

revision = "0006_router_web_monitoring"
down_revision = "0005_openwrt_monitoring"
branch_labels = None
depends_on = None


def upgrade():
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("routers")
        if any(column["name"] == "web_options" for column in columns):
            return
    op.add_column("routers", sa.Column("web_options", sa.JSON()))


def downgrade():
    op.drop_column("routers", "web_options")
