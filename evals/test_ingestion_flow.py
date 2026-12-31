from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import cron.script as ingestion
from cron.ai.service import AIService


class Session:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get(self, *args):
        return None


def run_feed(monkeypatch, entries, info, pending=None, fetch=None, cap=1, upsert=None):
    seen = []
    logs = []
    queued = {item.guid: (item, article) for item, article in (pending or [])}
    ai = SimpleNamespace(input_tokens=0, output_tokens=0,
                         classify=lambda title: title != 'sport')
    vectors = SimpleNamespace(input_tokens=0)
    class Provider:
        batch_size = 8
        input_tokens = 0
        output_tokens = 0

        def __init__(self, **kwargs):
            pass

        def process(self, operation, items):
            if operation == 'classify':
                return {item['id']: SimpleNamespace(political=item['headline'] != 'sport')
                        for item in items}
            output = {}
            for item in items:
                item_entry = next(entry for entry in entries if entry.title == item['headline'])
                result = info(item_entry)
                if result:
                    fact = SimpleNamespace(model_dump=lambda **kwargs: result[9])
                    output[item['id']] = SimpleNamespace(
                        headline=SimpleNamespace(translated_headline=result[1]),
                        article=SimpleNamespace(summary=result[3], references=result[4],
                                                has_factual_content=result[9].get('_has_factual_content', True),
                                                tags=result[6], neutral_fact=fact),
                        translated_references=result[5],
                    )
            return output
    monkeypatch.setattr(ingestion, 'ArticleProvider', Provider)
    monkeypatch.setattr(ingestion, 'is_safe_article_url', lambda *args: True)
    monkeypatch.setattr(ingestion, 'get_article_content', fetch or (lambda *args: 'test article'))
    vectors.embed = lambda *args: None
    monkeypatch.setattr(ingestion, 'setup', lambda: (ai, vectors, datetime.now(timezone.utc),
                                                     {'Iran': {'one': {}}}))
    monkeypatch.setattr(ingestion, 'get_country', lambda country: SimpleNamespace(id=1))
    monkeypatch.setattr(ingestion, 'get_source', lambda *args: (SimpleNamespace(id=1), 'outlet', 'feed'))
    monkeypatch.setattr(ingestion, 'validate_feed', lambda *args: SimpleNamespace(entries=entries))
    monkeypatch.setattr(ingestion, 'get_seen_items', lambda *args: (set(), False))
    monkeypatch.setattr(ingestion, 'get_feed_pending', lambda outlet, guids: {
        guid: queued[guid][0] for guid in guids if guid in queued
    })
    monkeypatch.setattr(ingestion, 'get_pending_items', lambda outlet, guids, before: (
        item for guid, (item, _) in queued.items() if guid not in guids
    ))
    def queue(outlet, guid, run_id, first_seen, link, headline, published_at, description=None):
        queued.setdefault(guid, (SimpleNamespace(guid=guid, link=link, headline=headline,
                                                 published_at=published_at, political=False,
                                                 article_id=None, description=description, run_id=run_id), None))
    monkeypatch.setattr(ingestion, 'queue_item', queue)
    monkeypatch.setattr(ingestion, 'mark_pending_political', lambda outlet, guid: setattr(queued[guid][0], 'political', True))
    monkeypatch.setattr(ingestion, 'mark_pending_attempted', lambda outlet, guid, at: setattr(queued[guid][0], 'last_attempted_at', at))
    monkeypatch.setattr(ingestion, 'find_article_by_url', lambda *args: None)
    class FeedSession(Session):
        def get(self, model, key):
            if model is ingestion.Articles:
                return next((article for _, article in queued.values()
                             if article is not None and article.id == key), None)
            return None
    monkeypatch.setattr(ingestion, 'SessionLocal', FeedSession)
    monkeypatch.setattr(ingestion, 'start_ingestion_run', lambda *args: 1)
    monkeypatch.setattr(ingestion, 'complete_ingestion_run', lambda *args: True)
    monkeypatch.setattr(ingestion, 'setup_event_clusterer', lambda *args: None)
    monkeypatch.setattr(ingestion, 'MAX_ITEMS_PER_OUTLET_PER_RUN', cap)
    monkeypatch.setattr(ingestion, 'EVENT_CLUSTERING_ENABLED', False)
    monkeypatch.setattr(ingestion, 'mark_item_seen', lambda outlet, guid, now: seen.append(guid))
    monkeypatch.setattr(ingestion, 'complete_pending_item', lambda outlet, guid: seen.append(guid))
    monkeypatch.setattr(ingestion, 'save_outlet_run_log', lambda log: logs.append(log) or False)
    monkeypatch.setattr(ingestion, 'stage_pending_item', lambda *args: None)
    monkeypatch.setattr(ingestion, 'stage_appearance', lambda *args: True)
    monkeypatch.setattr(ingestion, 'upsert_article', upsert or (lambda *args: None))
    monkeypatch.setattr(ingestion, 'add_canonical_article', lambda article, *args, **kwargs: article)
    monkeypatch.setattr(ingestion, 'add_log', lambda *args: None)
    ingestion.main()
    return seen, logs[0]


def entry(name, day):
    return SimpleNamespace(id=name, title=name, link=f'https://example.com/{name}',
                           published_parsed=(2026, 11, day, 0, 0, 0))


def test_failed_and_deferred_items_remain_unseen(monkeypatch):
    seen, log = run_feed(monkeypatch, [entry('old', 1), entry('sport', 2), entry('failed', 3)],
                         lambda *args, **kwargs: None)
    assert seen == ['sport']
    assert (log.new_items, log.political, log.processed, log.skipped_by_cap) == (3, 2, 0, 0)


def test_empty_fetch_uses_headline_fallback(monkeypatch):
    def info(item, *args, **kwargs):
        return (item.title, item.title, item.link, 'summary', [], [], [], None, None, {'fact': 'fact'})

    seen, log = run_feed(monkeypatch, [entry('deferred', 1), entry('success', 2), entry('empty', 3)],
                         info, fetch=lambda url: 'empty article.' if url.endswith('/empty') else 'article')
    assert seen == ['empty']
    assert (log.processed, log.skipped_by_cap) == (1, 2)


def test_processing_failure_does_not_use_cap(monkeypatch):
    def info(item, *args, **kwargs):
        if item.title == 'failed':
            return None
        return (item.title, item.title, item.link, 'summary', [], [], [], None, None, {'fact': 'fact'})

    seen, log = run_feed(monkeypatch, [entry('deferred', 1), entry('success', 2), entry('failed', 3)], info)
    assert seen == ['success']
    assert (log.processed, log.skipped_by_cap) == (1, 1)


def test_batch_failures_release_slots_without_exceeding_cap(monkeypatch):
    def info(item, *args, **kwargs):
        return (item.title, item.title, item.link, 'summary', [], [], [], None, None, {'fact': 'fact'})

    entries = [entry(f'article-{day}', day) for day in range(1, 26)]
    seen, log = run_feed(monkeypatch, entries, info, cap=20,
                         fetch=lambda url: 'empty article.' if url.endswith(('-25', '-24', '-23')) else 'article')
    assert len(seen) == 20
    assert (log.processed, log.skipped_by_cap) == (20, 5)


def test_attempt_limit_defers_backlog_when_every_fetch_fails(monkeypatch):
    attempted = []

    def fetch(url):
        attempted.append(url)
        return 'empty article.'

    seen, log = run_feed(monkeypatch, [entry(str(day), day) for day in range(1, 7)],
                         lambda item: None, fetch=fetch, cap=2)
    assert len(attempted) == 4
    assert seen == []
    assert (log.processed, log.skipped_by_cap) == (0, 2)


def test_untried_articles_are_processed_before_failed_retries(monkeypatch):
    entries = [entry(str(day), day) for day in range(1, 7)]
    pending = [(SimpleNamespace(guid=item.id, link=item.link, headline=item.title,
                                published_at=datetime(2026, 11, day, tzinfo=timezone.utc),
                                political=True, article_id=None, last_attempted_at=None), None)
               for day, item in enumerate(entries, 1)]
    run_feed(monkeypatch, entries, lambda item: None, pending=pending,
             fetch=lambda url: 'empty article.', cap=2)
    attempted = []

    def fetch(url):
        attempted.append(url)
        return 'article'

    def info(item):
        return (item.title, item.title, item.link, 'summary', [], [], [], None, None, {'fact': 'fact'})

    seen, log = run_feed(monkeypatch, entries, info, pending=pending, fetch=fetch, cap=2)
    assert attempted == ['https://example.com/2', 'https://example.com/1']
    assert seen == ['2', '1']
    assert log.processed == 2


def test_saved_article_keeps_cap_slot_when_indexing_fails(monkeypatch):
    calls = []

    def info(item):
        return (item.title, item.title, item.link, 'summary', [], [], [], None, None, {'fact': 'fact'})

    def upsert(article, vectors):
        calls.append(article.headline)
        raise RuntimeError('index unavailable')

    seen, log = run_feed(monkeypatch, [entry('deferred', 1), entry('saved', 2)], info, upsert=upsert)
    assert calls == ['saved']
    assert seen == []
    assert (log.processed, log.skipped_by_cap) == (0, 1)


def test_successful_item_is_marked_seen(monkeypatch):
    def info(entry, *args, **kwargs):
        return (entry.title, entry.title, entry.link, 'summary', [], [], [], None, None, {'fact': 'fact'})
    seen, log = run_feed(monkeypatch, [entry('success', 1)], info)
    assert seen == ['success']
    assert log.processed == 1


def test_new_article_without_factual_content_is_counted(monkeypatch):
    def info(item):
        return (item.title, item.title, item.link, 'summary', [], [], [], None, None,
                {'fact': None, '_has_factual_content': False})

    _, log = run_feed(monkeypatch, [entry('headline-only', 1)], info)
    assert log.processed == 1
    assert log.no_factual_content == 1


def test_empty_headline_is_a_retryable_failure():
    with pytest.raises(ValueError, match='empty headline'):
        AIService.classify(None, '')


def test_pending_article_missing_from_feed_is_retried_without_reclassification(monkeypatch):
    article = SimpleNamespace(id=42, link='https://example.com/missing', headline='sport',
                              published_at=None, captured_at=datetime.now(timezone.utc),
                              neutral_fact={'fact': 'fact'}, unclusterable=False)
    item = SimpleNamespace(guid='opaque-guid', link=article.link, headline=article.headline,
                           published_at=None, political=True, article_id=article.id, run_id=0)
    seen, log = run_feed(monkeypatch, [], lambda *args, **kwargs: None,
                         pending=[(item, article)])
    assert seen == ['opaque-guid']
    assert (log.processed, log.cheap_pass_calls, log.new_items) == (1, 0, 0)


def test_finalization_runs_when_all_feeds_are_empty(monkeypatch):
    finalized = []
    ai = SimpleNamespace(input_tokens=0, output_tokens=0)
    vectors = SimpleNamespace(input_tokens=0)
    session = SimpleNamespace(commit=lambda: None, close=lambda: None, rollback=lambda: None)
    clusterer = SimpleNamespace(session=session, finalize=lambda: finalized.append(True))
    monkeypatch.setattr(ingestion, 'setup', lambda: (ai, vectors, datetime.now(timezone.utc),
                                                     {'Iran': {'one': {}}}))
    monkeypatch.setattr(ingestion, 'ArticleProvider', lambda **kwargs: SimpleNamespace(batch_size=8, input_tokens=0, output_tokens=0))
    monkeypatch.setattr(ingestion, 'start_ingestion_run', lambda *args: 1)
    monkeypatch.setattr(ingestion, 'setup_event_clusterer', lambda *args: clusterer)
    monkeypatch.setattr(ingestion, 'get_country', lambda *args: object())
    monkeypatch.setattr(ingestion, 'get_source', lambda *args: (SimpleNamespace(id=1), 'outlet', 'url'))
    monkeypatch.setattr(ingestion, 'validate_feed', lambda *args: SimpleNamespace(entries=[]))
    monkeypatch.setattr(ingestion, 'get_seen_items', lambda *args: (set(), False))
    monkeypatch.setattr(ingestion, 'get_feed_pending', lambda *args: {})
    monkeypatch.setattr(ingestion, 'get_pending_items', lambda *args: iter(()))
    monkeypatch.setattr(ingestion, 'save_outlet_run_log', lambda *args: False)
    monkeypatch.setattr(ingestion, 'fail_ingestion_run', lambda *args: None)
    monkeypatch.setattr(ingestion, 'add_log', lambda *args: None)
    with pytest.raises(RuntimeError, match='no successfully fetched feeds'):
        ingestion.main()
    assert finalized == [True]


def test_classification_runs_up_to_six_packs_concurrently():
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    lock = threading.Lock()
    active = 0
    peak = 0
    class Provider:
        batch_size = 8
        item_errors = {}
        def process(self, operation, items):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return {item['id']: SimpleNamespace(political=True) for item in items}
    items = [(entry(str(i), 1), str(i), str(i), None, None) for i in range(48)]
    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(ingestion.classified_items(items, 1, set(), Provider(), 'Iran', executor))
    assert len(results) == 48
    assert peak == 6


def test_classification_limit_defers_remaining_items():
    from concurrent.futures import ThreadPoolExecutor

    calls = []
    class Provider:
        batch_size = 2
        item_errors = {}
        def process(self, operation, items):
            calls.extend(items)
            return {item['id']: SimpleNamespace(political=True) for item in items}
    items = [(entry(str(i), 1), str(i), str(i), None, None) for i in range(7)]
    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(ingestion.classified_items(items, 1, set(), Provider(), 'Iran', executor, limit=3))
    assert len(calls) == 3
    assert sum(item[-1] is ingestion.CLASSIFICATION_DEFERRED for item in results) == 4
