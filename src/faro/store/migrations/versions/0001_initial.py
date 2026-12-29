"""Initial schema: the nine tables + append-only audit triggers.

Revision ID: 0001
Revises: None
"""

from alembic import op

from faro.store.schema import PG_AUDIT_TRIGGER, SQLITE_AUDIT_TRIGGERS, metadata

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    metadata.create_all(bind)
    if bind.dialect.name == "sqlite":
        for stmt in SQLITE_AUDIT_TRIGGERS:
            op.execute(stmt)
    elif bind.dialect.name == "postgresql":
        op.execute(PG_AUDIT_TRIGGER)


def downgrade() -> None:
    metadata.drop_all(op.get_bind())
