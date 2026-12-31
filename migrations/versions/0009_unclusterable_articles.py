from alembic import op
import sqlalchemy as sa

revision = '0009_unclusterable'
down_revision = '0008_pending_attempts'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('articles', sa.Column('unclusterable', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('articles', sa.Column('fact_retry_started', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('pending_items', sa.Column('description', sa.Text(), nullable=True))


def downgrade():
    op.drop_column('pending_items', 'description')
    op.drop_column('articles', 'fact_retry_started')
    op.drop_column('articles', 'unclusterable')
