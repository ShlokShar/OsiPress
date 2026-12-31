from google.genai import errors
import pytest
import threading
from types import SimpleNamespace

from cron.ai.article_provider import ArticleProvider, QuotaExceeded


def provider():
    service = ArticleProvider.__new__(ArticleProvider)
    service._local = threading.local()
    service._lock = threading.Lock()
    service._gemini_slots = threading.BoundedSemaphore(2)
    service.provider = 'gemini'
    service.gemini_disabled = False
    service.allow_fallback = True
    service.batch_size = 8
    return service


def test_missing_batch_item_retries_only_that_item():
    service = provider()
    calls = []
    def request(model, operation, items, fallback, **kwargs):
        calls.append((model, [item['id'] for item in items], fallback))
        return [{'id': item['id'], 'political': True} for item in items if len(items) == 1 or item['id'] == 'a']
    service._request = request
    result = service.process('classify', [{'id': 'a', 'headline': 'a', 'country': 'Iran'}, {'id': 'b', 'headline': 'b', 'country': 'Iran'}])
    assert set(result) == {'a', 'b'}
    assert calls == [('gemini', ['a', 'b'], False), ('gemini', ['b'], False)]


def test_openai_failure_falls_back_to_gpt_56_for_pack():
    service = provider()
    service.provider = 'openai'
    calls = []
    def request(model, operation, items, fallback, **kwargs):
        calls.append((model, len(items), fallback))
        if model == 'openai':
            raise ValueError('unavailable')
        return [{'id': item['id'], 'political': True} for item in items]
    service._request = request
    result = service.process('classify', [{'id': 'a', 'country': 'Iran'}, {'id': 'b', 'country': 'Iran'}])
    assert set(result) == {'a', 'b'}
    assert calls == [('openai', 2, False), ('openai_fallback', 2, True)]


def test_daily_quota_persists_across_provider_instances(tmp_path):
    first = provider()
    first.project = 'project'
    first.quota_path = tmp_path / 'quota.sqlite3'
    first.rpm = 15
    first.rpd = 1
    first._reserve()

    second = provider()
    second.project = first.project
    second.quota_path = first.quota_path
    second.rpm = first.rpm
    second.rpd = first.rpd
    with pytest.raises(QuotaExceeded):
        second._reserve()


def test_gemini_429_is_available_for_retry():
    service = provider()
    service.glossary = {}
    service.input_tokens = 0
    service.output_tokens = 0
    service.log_call = lambda record: None
    service._reserve = lambda: None
    def reject(**kwargs):
        raise errors.ClientError(429, {'error': {'message': 'quota'}})
    service.gemini = SimpleNamespace(models=SimpleNamespace(generate_content=reject))

    with pytest.raises(errors.ClientError):
        service._request('gemini', 'classify', [{'id': 'a', 'headline': 'a', 'country': 'Iran'}], False)
    assert not service.gemini_disabled


def test_article_output_validates_references_individually():
    item = {
        'id': 'a',
        'headline': {'dates': [], 'translated_headline': 'Headline'},
        'article': {'has_factual_content': True, 'dates': [], 'references': ['exact quote'],
                    'references_for_translation': ['exact quote'], 'references_dates': [[]],
                    'tags': [], 'summary': 'Summary',
                    'neutral_fact': {'actors': [], 'action': 'announced', 'target': None,
                                     'location': None, 'date': None, 'fact': 'A fact.'}},
        'translated_references': ['Translated quote'],
    }
    assert ArticleProvider._validate('process', item, {'text': 'An exact quote appears.'}).id == 'a'
    assert ArticleProvider._validate('process', item, {'text': 'Different source text.'}).article.references == []
    item['translated_references'] = []
    assert ArticleProvider._validate('process', item, {'text': 'An exact quote appears.'}).article.references == []


def test_reference_normalization_is_limited():
    assert ArticleProvider._normalize_reference('مي\u200cگويد  كتاب') == ArticleProvider._normalize_reference('میگوید کتاب')
    assert ArticleProvider._normalize_reference('first word') != ArticleProvider._normalize_reference('first different word')


def test_mixed_countries_rejected():
    service = provider()
    with pytest.raises(ValueError, match='same country'):
        service.process('classify', [{'id': 'a', 'country': 'Iran'}, {'id': 'b', 'country': 'Israel'}])



def test_rate_limit_retries_with_backoff(monkeypatch):
    import httpx
    from openai import RateLimitError
    service = provider()
    attempts = []
    waits = []
    def request(model, operation, items, fallback, **kwargs):
        attempts.append(model)
        if len(attempts) < 3:
            response = httpx.Response(429, request=httpx.Request('POST', 'https://example.com'))
            raise RateLimitError('rate limit', response=response, body=None)
        return [{'id': 'a', 'political': True}]
    service._request = request
    monkeypatch.setattr('cron.ai.article_provider.time.sleep', waits.append)
    assert service._request_with_retry('openai', 'classify', [{'id': 'a'}], False)[0]['id'] == 'a'
    assert len(attempts) == 3
    assert waits == [1, 2]


def test_bad_reference_dropped_and_mixed_script_rejected():
    item = {
        'id': 'a', 'headline': {'dates': [], 'translated_headline': 'Headline'},
        'article': {'has_factual_content': True, 'dates': [], 'references': ['missing quote', 'valid quote'],
                    'references_for_translation': ['missing quote', 'valid quote'],
                    'references_dates': [[], []], 'tags': [], 'summary': 'Summary',
                    'neutral_fact': {'actors': [], 'action': 'announced', 'target': None,
                                     'location': None, 'date': None, 'fact': 'A fact.'}},
        'translated_references': ['Missing', 'Valid'],
    }
    result = ArticleProvider._validate('process', item, {'text': 'A valid quote appears.'})
    assert result.article.references == ['valid quote']
    assert result.translated_references == ['Valid']
    assert result._dropped['not_in_source'] == 1
    item['article']['summary'] = 'A mixed فارسی summary'
    with pytest.raises(ValueError, match='Persian or Hebrew'):
        ArticleProvider._validate('process', item, {'text': 'A valid quote appears.'})


def test_both_models_failing_leaves_no_result():
    service = provider()
    service.provider = 'openai'
    def request(model, operation, items, fallback, **kwargs):
        raise ValueError('unavailable')
    service._request = request
    assert service.process('classify', [{'id': 'a', 'country': 'Iran'}]) == {}
    assert 'a' in service.item_errors


def test_fallback_call_uses_and_logs_gpt_56():
    service = provider()
    service.glossary = {}
    service.input_tokens = 0
    service.output_tokens = 0
    calls = []
    service.log_call = calls.append
    def create(**kwargs):
        assert kwargs['model'] == 'gpt-5.6-luna'
        assert kwargs['reasoning'] == {'effort': 'none'}
        return SimpleNamespace(model='gpt-5.6-luna', usage=None,
                               output_text='{"items":[{"id":"a","political":true}]}')
    service.openai = SimpleNamespace(responses=SimpleNamespace(create=create))
    result = service._request('openai_fallback', 'classify', [{'id': 'a', 'country': 'Iran'}], True)
    assert result[0]['political']
    assert calls[0]['provider'] == 'openai'
    assert calls[0]['model'] == 'gpt-5.6-luna'
    assert calls[0]['fallback'] is True
