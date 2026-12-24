import importlib

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text


def test_downgrade_preserves_preexisting_outlet(monkeypatch):
    migration = importlib.import_module('migrations.versions.0007_add_outlets')
    engine = create_engine('sqlite://')
    with engine.begin() as db:
        db.execute(text('CREATE TABLE countries (id INTEGER PRIMARY KEY, name TEXT NOT NULL)'))
        db.execute(text('CREATE TABLE sources (id INTEGER PRIMARY KEY, country_id INTEGER, name TEXT, political_leaning TEXT, link TEXT)'))
        db.execute(text('CREATE TABLE articles (id INTEGER PRIMARY KEY, source_id INTEGER)'))
        db.execute(text("INSERT INTO countries VALUES (1, 'Iran'), (2, 'Israel')"))
        db.execute(text("INSERT INTO sources VALUES (1, 2, 'Srugim', 'Right', 'existing')"))
        monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(db)))

        migration.upgrade()
        assert db.execute(text('SELECT count(*) FROM sources')).scalar_one() == 4
        migration.downgrade()

        assert db.execute(text('SELECT id, name, link FROM sources')).all() == [(1, 'Srugim', 'existing')]
