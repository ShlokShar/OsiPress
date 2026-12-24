from alembic import op
import sqlalchemy as sa

revision = '0007_add_outlets'
down_revision = '0006_article_text_llm_calls'
branch_labels = None
depends_on = None


OUTLETS = (
    ('Iran', 'Entekhab', 'Reform-leaning', 'https://www.entekhab.ir/fa/rss/allnews'),
    ('Iran', 'Khabar Online', 'Centrist', 'https://www.khabaronline.ir/rss'),
    ('Israel', 'N12 (Channel 12)', 'Centre-left', 'https://rcs.mako.co.il/rss/news-israel.xml'),
    ('Israel', 'Srugim', 'Right', 'https://www.srugim.co.il/feed'),
)


def upgrade():
    db = op.get_bind()
    op.create_table('migration_0007_sources', sa.Column('source_id', sa.Integer, primary_key=True))
    for country, name, leaning, link in OUTLETS:
        inserted = db.execute(sa.text('''INSERT INTO sources (country_id, name, political_leaning, link)
            SELECT id, :name, :leaning, :link FROM countries c WHERE c.name = :country
            AND NOT EXISTS (SELECT 1 FROM sources s WHERE s.country_id = c.id AND s.name = :name)
            RETURNING id'''), dict(country=country, name=name, leaning=leaning, link=link)).scalar_one_or_none()
        if inserted is not None:
            db.execute(sa.text('INSERT INTO migration_0007_sources (source_id) VALUES (:id)'), {'id': inserted})
    db.execute(sa.text("UPDATE sources SET political_leaning = 'Conservative' WHERE name = 'Hamshahri' AND country_id IN (SELECT id FROM countries WHERE name = 'Iran')"))


def downgrade():
    db = op.get_bind()
    refs = db.execute(sa.text('''SELECT count(*) FROM articles
        WHERE source_id IN (SELECT source_id FROM migration_0007_sources)''')).scalar_one()
    if refs:
        raise RuntimeError('Cannot remove an outlet with articles')
    db.execute(sa.text('DELETE FROM sources WHERE id IN (SELECT source_id FROM migration_0007_sources)'))
    op.drop_table('migration_0007_sources')
    db.execute(sa.text("UPDATE sources SET political_leaning = 'Center' WHERE name = 'Hamshahri' AND country_id IN (SELECT id FROM countries WHERE name = 'Iran')"))
