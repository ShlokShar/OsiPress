from alembic import op
import sqlalchemy as sa

revision = '0010_factual_content'
down_revision = '0009_unclusterable'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('articles', sa.Column('has_factual_content', sa.Boolean(), nullable=True))
    op.add_column('outlet_run_log', sa.Column('no_factual_content', sa.Integer(), nullable=True))


def downgrade():
    op.drop_column('outlet_run_log', 'no_factual_content')
    op.drop_column('articles', 'has_factual_content')
