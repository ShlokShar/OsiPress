from alembic import op
import sqlalchemy as sa

revision = '0008_pending_attempts'
down_revision = '0007_add_outlets'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('pending_items', sa.Column('last_attempted_at', sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column('pending_items', 'last_attempted_at')
