from datetime import date, datetime, timezone

import main
import shared.models as models
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker


def test_compare_controls_work_without_a_lead(monkeypatch):
    stamp = datetime(2026, 11, 20, tzinfo=timezone.utc)
    articles = [
        {"country": country, "outlet": outlet, "leaning": "Left",
         "headline": outlet, "translated_headline": outlet, "link": "https://example.com",
         "published_at": stamp}
        for country, outlet in (("Iran", "Shargh"), ("Israel", "Haaretz"))
    ]
    events = [
        {"id": index, "title": f"Event {index}", "articles": articles, "last_seen": stamp}
        for index in (1, 2)
    ]
    monkeypatch.setattr(main, "get_events_for_day", lambda **_: (date(2026, 11, 20), events))

    page = main.app.test_client().get("/today?view=compare&countries=ir").get_data(as_text=True)
    assert 'data-action="view"' in page
    assert 'data-action="country"' in page
    assert page.count('class="osi-compare-column"') == 2
    assert "Event 1" in page and "Event 2" in page


def test_all_today_requests_articles_from_every_run(monkeypatch):
    day = date(2026, 11, 25)
    calls = []
    monkeypatch.setattr(main, 'get_events_for_day', lambda **kwargs: (day, []))
    def get_articles(**kwargs):
        calls.append(kwargs)
        return day, []
    monkeypatch.setattr(main, 'get_day_articles', get_articles)

    response = main.app.test_client().get('/today?stories=all')

    assert response.status_code == 200
    assert calls == [{'fallback_days': main.MAX_FALLBACK_DAYS, 'all_runs': True}]


def test_all_today_includes_earlier_run_when_latest_is_empty(monkeypatch):
    engine = create_engine('sqlite://')
    with engine.begin() as db:
        for model in (models.Countries, models.Sources, models.Articles,
                      models.IngestionRuns, models.ArticleAppearances):
            columns = ', '.join(f'"{column.name}"' for column in model.__table__.columns)
            db.execute(text(f'CREATE TABLE {model.__tablename__} ({columns})'))
        db.execute(text("INSERT INTO countries (id, name) VALUES (1, 'Israel')"))
        db.execute(text("INSERT INTO sources (id, country_id, name, political_leaning) VALUES (1, 1, 'Srugim', 'Right')"))
        db.execute(text("INSERT INTO articles (id, source_id, headline, translated_headline, link, summary, captured_at) VALUES (1, 1, 'Headline', 'Earlier article', 'https://example.com', 'Summary', '2026-11-25 06:00:00')"))
        db.execute(text("INSERT INTO ingestion_runs (id, started_at, status) VALUES (1, '2026-11-25 06:00:00', 'succeeded'), (2, '2026-11-25 18:00:00', 'succeeded')"))
        db.execute(text('INSERT INTO article_appearances (run_id, source_id, article_id, position) VALUES (1, 1, 1, 0)'))
    monkeypatch.setattr(models, 'SessionLocal', sessionmaker(bind=engine))

    day, articles = models.get_day_articles(date(2026, 11, 25), fallback_days=0, all_runs=True)

    assert day == date(2026, 11, 25)
    assert [article['translated_headline'] for article in articles] == ['Earlier article']
