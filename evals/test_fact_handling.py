from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import numpy

from cron.ai.schemas import NeutralFact, Parsed
from cron.script import retry_missing_fact
from cron.util.backfill_vectors import build_points


@pytest.mark.parametrize('fact', [None, '', 'This article cannot be summarized.',
    'The provided text does not contain a substantive political development to summarize.'])
def test_missing_and_refusal_facts_are_null(fact):
    result = NeutralFact(actors=[], action='', target=None, location=None, date=None, fact_line=fact)
    assert result.fact_line is None
    assert result.model_dump(by_alias=True)['fact'] is None


def test_no_factual_content_clears_fact_line():
    value = Parsed(has_factual_content=False, dates=[], references=[],
                   references_for_translation=[], references_dates=[], tags=[], summary='',
                   neutral_fact={'actors': [], 'action': '', 'target': None, 'location': None,
                                 'date': None, 'fact_line': 'A political development.'})
    assert value.neutral_fact.fact_line is None
    assert next(iter(Parsed.model_json_schema()['properties'])) == 'has_factual_content'


@pytest.mark.parametrize(('fact_line', 'unclusterable'), [(None, True), ('A factual development.', False)])
def test_fact_retry_uses_description_and_runs_once(monkeypatch, fact_line, unclusterable):
    article = SimpleNamespace(id=12, neutral_fact={'fact': None}, unclusterable=False,
                              fact_retry_started=False)
    pending = SimpleNamespace(headline='Headline', description='RSS description')
    calls = []

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def query(self, *args):
            return self

        def filter_by(self, **kwargs):
            return self

        def with_for_update(self):
            return self

        def one(self):
            return article

        def get(self, model, key):
            return article if model.__name__ == 'Articles' else None

        def commit(self):
            pass

        def refresh(self, value):
            pass

    def request(provider, operation, items):
        calls.append(items[0])
        fact = NeutralFact(actors=[], action='', target=None, location=None, date=None, fact_line=fact_line)
        return {str(article.id): SimpleNamespace(article=SimpleNamespace(neutral_fact=fact,
                                        has_factual_content=fact_line is not None))}, {}

    monkeypatch.setattr('cron.script.SessionLocal', Session)
    monkeypatch.setattr('cron.script.provider_request', request)
    retry_missing_fact(article, pending, object(), 'Iran')
    retry_missing_fact(article, pending, object(), 'Iran')
    assert len(calls) == 1
    assert calls[0]['text'] == 'RSS description'
    assert article.unclusterable is unclusterable
    assert article.has_factual_content is (fact_line is not None)


def test_missing_fact_keeps_search_vectors_without_fact_embedding():
    article = SimpleNamespace(id=1, link='https://example.com', source_id=1, captured_at=datetime.now(timezone.utc),
                              tags=[], embedding=[0.1, 0.2], neutral_fact={'fact': None},
                              unclusterable=True, embedding_text=lambda: 'headline summary')
    sparse = SimpleNamespace(passage_embed=lambda texts: iter([
        SimpleNamespace(indices=numpy.array([1]), values=numpy.array([0.5]))
    ]))
    service = SimpleNamespace(embed=lambda text: pytest.fail('missing fact must not be embedded'))
    point = build_points([article], service, sparse)[0]
    assert set(point.vector) == {'dense', 'sparse'}
