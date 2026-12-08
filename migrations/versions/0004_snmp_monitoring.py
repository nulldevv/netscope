"""Persist SNMP credentials, interfaces and traffic origins."""

import sqlalchemy as sa
from alembic import op

revision = "0004_snmp_monitoring"
down_revision = "0003_connectivity_incidents"
branch_labels = None
depends_on = None


def columns():
    return {
        "routers": [sa.Column("snmp_options", sa.JSON())],
        "router_credentials": [sa.Column("snmp_auth_encrypted", sa.Text()), sa.Column("snmp_privacy_encrypted", sa.Text())],
        "network_interfaces": [sa.Column("snmp_sample", sa.JSON())],
        "traffic_metrics": [sa.Column("counter_origin", sa.String(80))],
    }


def upgrade():
    context = op.get_context()
    for table, additions in columns().items():
        existing = set() if context.as_sql else {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}
        for column in additions:
            if column.name not in existing:
                op.add_column(table, column)
    if context.dialect.name == "postgresql":
        for name in ("total_download_bytes", "total_upload_bytes"):
            op.alter_column("traffic_metrics", name, existing_type=sa.Integer(), type_=sa.BigInteger())


def downgrade():
    for table, additions in columns().items():
        for column in additions:
            op.drop_column(table, column.name)
