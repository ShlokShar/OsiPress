from alembic import op
import sqlalchemy as sa

revision = '0006_article_text_llm_calls'
down_revision = '0005_seen_items'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'article_text',
        sa.Column('article_id', sa.Integer, sa.ForeignKey('articles.id'), primary_key=True),
        sa.Column('raw_text', sa.Text, nullable=False),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        'llm_calls',
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('run_id', sa.Integer, sa.ForeignKey('ingestion_runs.id')),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('provider', sa.Text, nullable=False),
        sa.Column('model', sa.Text, nullable=False),
        sa.Column('operation', sa.Text, nullable=False),
        sa.Column('article_count', sa.Integer, nullable=False),
        sa.Column('input_tokens', sa.Integer),
        sa.Column('output_tokens', sa.Integer),
        sa.Column('reasoning_tokens', sa.Integer),
        sa.Column('fallback', sa.Boolean, nullable=False),
        sa.Column('error', sa.Text),
        sa.Column('retry', sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column('mode', sa.Text, nullable=False, server_default='sync'),
    )


def downgrade():
    op.drop_table('llm_calls')
    op.drop_table('article_text')
