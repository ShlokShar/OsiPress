import json
import re
import unicodedata
import os
import sqlite3
import time
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from google import genai
from google.genai import errors, types
from openai import OpenAI, APIConnectionError, APIStatusError, pydantic_function_tool
from pydantic import ValidationError

from cron.ai.prompts import CLASSIFY_INSTRUCTIONS, SUMMARIZE_INSTRUCTIONS, TRANSLATE_INSTRUCTIONS
from cron.ai.schemas import ClassifiedItem, ClassificationBatch, ProcessedItem, ProcessedBatch, IranianDate
from cron.ai.tools import handle_iranian_date_text, handle_iranian_date_references


class QuotaExceeded(Exception):
    pass


class ArticleProvider:
    def __init__(self, provider=None, log_call=None, allow_fallback=True):
        self.provider = provider or os.getenv('PRIMARY_LLM_PROVIDER', 'openai')
        if self.provider not in ('openai', 'gemini'):
            raise ValueError('PRIMARY_LLM_PROVIDER must be openai or gemini')
        self.batch_size = int(os.getenv('LLM_BATCH_SIZE', '8'))
        if not 5 <= self.batch_size <= 10:
            raise ValueError('LLM_BATCH_SIZE must be between 5 and 10')
        self.rpm = int(os.getenv('GEMINI_REQUESTS_PER_MINUTE', '15'))
        self.rpd = int(os.getenv('GEMINI_REQUESTS_PER_DAY', '500'))
        if self.rpm < 1 or self.rpd < 1:
            raise ValueError('Gemini request limits must be positive')
        self.project = 'ai-studio'
        self.quota_path = Path(os.getenv('GEMINI_QUOTA_FILE', str(Path.home() / '.cache/osipress/gemini_quota.sqlite3')))
        glossary_text = Path(os.getenv('LLM_NAMES_FILE', str(Path(__file__).with_name('names.txt')))).read_text(encoding='utf-8')
        self.glossary = {}
        country = None
        for line in glossary_text.splitlines():
            line = line.strip()
            if line.startswith('[') and line.endswith(']'):
                country = line[1:-1]
                self.glossary[country] = []
            elif line and country:
                self.glossary[country].append(line)
        self._lock = threading.Lock()
        self._gemini_slots = threading.BoundedSemaphore(2)
        self._local = threading.local()
        self.log_call = log_call or (lambda data: None)
        self.allow_fallback = allow_fallback
        self.openai = OpenAI(max_retries=0)
        self.gemini = None
        self.gemini_disabled = False
        self.input_tokens = 0
        self.output_tokens = 0

    def _reserve(self):
        self.quota_path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            now = time.time()
            day = datetime.fromtimestamp(now, ZoneInfo('America/Los_Angeles')).date().isoformat()
            with sqlite3.connect(self.quota_path, timeout=30) as db:
                db.execute('CREATE TABLE IF NOT EXISTS requests (project TEXT NOT NULL, day TEXT NOT NULL, timestamp REAL NOT NULL)')
                db.execute('BEGIN IMMEDIATE')
                total = db.execute('SELECT count(*) FROM requests WHERE project=? AND day=?', (self.project, day)).fetchone()[0]
                if total >= self.rpd:
                    raise QuotaExceeded('Gemini daily request limit reached')
                recent = db.execute('SELECT timestamp FROM requests WHERE project=? AND timestamp>? ORDER BY timestamp', (self.project, now - 60)).fetchall()
                if len(recent) < self.rpm:
                    db.execute('INSERT INTO requests VALUES (?, ?, ?)', (self.project, day, now))
                    db.commit()
                    return
                delay = max(0.05, 60 - (now - recent[0][0]))
            time.sleep(delay)

    @property
    def item_errors(self):
        return getattr(self._local, 'item_errors', {})

    @item_errors.setter
    def item_errors(self, value):
        self._local.item_errors = value

    def _request_with_retry(self, provider, operation, items, fallback, retry=False):
        for attempt in range(3):
            try:
                if provider == 'gemini':
                    with self._gemini_slots:
                        return self._request(provider, operation, items, fallback, retry=retry or attempt > 0)
                return self._request(provider, operation, items, fallback, retry=retry or attempt > 0)
            except (APIConnectionError, APIStatusError, errors.APIError) as exception:
                status = getattr(exception, 'status_code', getattr(exception, 'code', None))
                if attempt == 2:
                    raise
                if status is not None and status != 429 and status < 500:
                    raise
                time.sleep(2 ** attempt)

    def _request(self, provider, operation, items, fallback, retry=False):
        model = ('gemini-3.1-flash-lite' if provider == 'gemini' else
                 'gpt-5.6-luna' if provider == 'openai_fallback' else 'gpt-6-luna')
        batch_model = ClassificationBatch if operation == 'classify' else ProcessedBatch
        instructions = CLASSIFY_INSTRUCTIONS if operation == 'classify' else (
            TRANSLATE_INSTRUCTIONS + '\n\n' + SUMMARIZE_INSTRUCTIONS +
            '\n\nFor each item return headline and article as separate objects. Translate each original reference faithfully into English in translated_references, preserving DATE placeholders from references_for_translation. Return exactly one translated reference per original reference.'
        )
        names = self.glossary.get(items[0]['country'], [])
        instructions += ('\n\nUse only person names appearing in the original headline or article text. '
                         'Never infer or substitute a name. The glossary only fixes spelling for names '
                         'already present in the source. Country glossary:\n' + '\n'.join(names))
        instructions += '\n\nProcess each item independently. Return an items list and copy each input id exactly.'
        payload = json.dumps(items, ensure_ascii=False)
        record = {'provider': 'openai' if provider == 'openai_fallback' else provider, 'model': model, 'operation': operation,
                  'article_count': len(items), 'fallback': fallback, 'input_tokens': None,
                  'output_tokens': None, 'reasoning_tokens': None, 'error': None,
                  'retry': retry, 'mode': 'sync'}
        try:
            if provider == 'gemini':
                self._reserve()
                with self._lock:
                    if self.gemini is None:
                        self.gemini = genai.Client(
                            api_key=os.environ['GEMINI_API_KEY'],
                            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
                        )
                response = self.gemini.models.generate_content(
                    model=model, contents=payload,
                    config=types.GenerateContentConfig(
                        system_instruction=instructions, response_mime_type='application/json',
                        response_json_schema=batch_model.model_json_schema(),
                        thinking_config=types.ThinkingConfig(thinking_level='minimal'),
                    ),
                )
                usage = response.usage_metadata
                if usage:
                    record.update(input_tokens=usage.prompt_token_count,
                                  output_tokens=usage.candidates_token_count,
                                  reasoning_tokens=usage.thoughts_token_count)
                record['model'] = response.model_version or model
                raw = response.text
            else:
                body = dict(model=model, reasoning={'effort': 'none'}, instructions=instructions, input=payload,
                            text={'format': {'type': 'json_schema', 'name': 'article_batch',
                                  'schema': pydantic_function_tool(batch_model)['function']['parameters'], 'strict': True}})
                response = self.openai.responses.create(**body)
                if response.usage:
                    record.update(input_tokens=response.usage.input_tokens,
                                  output_tokens=response.usage.output_tokens,
                                  reasoning_tokens=getattr(response.usage.output_tokens_details, 'reasoning_tokens', None))
                record['model'] = response.model
                raw = response.output_text
            return json.loads(raw)['items']
        except Exception as exception:
            if provider == 'gemini':
                status = getattr(exception, 'status_code', getattr(exception, 'code', None))
                record['error'] = f'{type(exception).__name__} (status={status}): {exception}'
                if isinstance(exception, QuotaExceeded):
                    self.gemini_disabled = True
            else:
                record['error'] = type(exception).__name__
            raise
        finally:
            with self._lock:
                self.input_tokens += record['input_tokens'] or 0
                self.output_tokens += record['output_tokens'] or 0
            self.log_call(record)

    @staticmethod
    def _normalize_reference(text):
        text = ''.join(c for c in text if unicodedata.category(c) != 'Cf')
        text = text.translate(str.maketrans({'ي': 'ی', 'ك': 'ک'}))
        return re.sub(r'\s+', ' ', text).strip()

    @staticmethod
    def _validate(operation, value, source):
        if operation == 'classify':
            return ClassifiedItem.model_validate(value)
        value = dict(value)
        article_data = dict(value['article'])
        lists = [article_data.get('references', []), article_data.get('references_for_translation', []),
                 article_data.get('references_dates', []), value.get('translated_references', [])]
        kept = [[], [], [], []]
        dropped = {'too_long': 0, 'not_in_source': 0, 'invalid_reference': 0, 'over_limit': 0}
        source_text = ArticleProvider._normalize_reference(source['text'])
        for index, reference in enumerate(lists[0]):
            normalized = ArticleProvider._normalize_reference(reference)
            reason = ('too_long' if len(normalized.split()) > 40 else
                      'not_in_source' if not normalized or normalized not in source_text else
                      'invalid_reference' if any(index >= len(group) for group in lists[1:]) else
                      'over_limit' if len(kept[0]) >= 3 else None)
            if reason is None and re.search(r'[\u0590-\u05ff\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb1d-\ufdff\ufe70-\ufeff]', lists[3][index]):
                reason = 'invalid_reference'
            if reason is None:
                try:
                    handle_iranian_date_references([IranianDate.model_validate(d) for d in lists[2][index]], lists[3][index])
                except Exception:
                    reason = 'invalid_reference'
            if reason:
                dropped[reason] += 1
                continue
            for dest, group in zip(kept, lists):
                dest.append(group[index])
        article_data['references'], article_data['references_for_translation'], article_data['references_dates'] = kept[:3]
        value['article'], value['translated_references'] = article_data, kept[3]
        item = ProcessedItem.model_validate(value)
        item._dropped = dropped
        article = item.article
        if source['text'].strip() == source.get('headline', '').strip():
            article.has_factual_content = False
            article.neutral_fact.fact_line = None
        english = [item.headline.translated_headline, article.summary, article.neutral_fact.fact_line or '',
                   article.neutral_fact.action, article.neutral_fact.target or '', article.neutral_fact.location or '',
                   article.neutral_fact.date or '', *article.neutral_fact.actors]
        if any(re.search(r'[\u0590-\u05ff\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb1d-\ufdff\ufe70-\ufeff]', field) for field in english):
            raise ValueError('English output contains Persian or Hebrew characters')
        item.headline.translated_headline = handle_iranian_date_text(item.headline.dates, item.headline.translated_headline)
        article.summary = handle_iranian_date_text(article.dates, article.summary)
        item.translated_references = [handle_iranian_date_references(dates, quote)
                                      for dates, quote in zip(article.references_dates, item.translated_references)]
        return item

    def process(self, operation, items):
        if operation not in ('classify', 'process') or not items or len(items) > self.batch_size:
            raise ValueError('Invalid article operation or batch size')
        if any(not item.get('country') for item in items) or len({item['country'] for item in items}) != 1:
            raise ValueError('All articles must have the same country')
        sources = {item['id']: item for item in items}
        if len(sources) != len(items):
            raise ValueError('Article IDs must be unique')
        results = {}
        self.item_errors = {}
        returned_ids = set()
        provider = self.provider
        if provider == 'gemini' and self.gemini_disabled:
            return results
        try:
            raw = self._request_with_retry(provider, operation, items, False)
        except Exception as exception:
            for item_id in sources:
                self.item_errors[item_id] = type(exception).__name__
            raw = []
            if provider == 'openai' and self.allow_fallback:
                try:
                    raw = self._request_with_retry('openai_fallback', operation, items, True)
                    provider = 'openai_fallback'
                except Exception as fallback_error:
                    for item_id in sources:
                        self.item_errors[item_id] = type(fallback_error).__name__
                    return results
            else:
                return results
        duplicates = set()
        for value in raw:
            item_id = value.get('id') if isinstance(value, dict) else None
            if item_id not in sources:
                continue
            if item_id in returned_ids:
                duplicates.add(item_id)
                continue
            returned_ids.add(item_id)
            try:
                results[item_id] = self._validate(operation, value, sources[item_id])
            except (ValueError, TypeError, OverflowError, KeyError, ValidationError) as exception:
                self.item_errors[item_id] = (type(exception).__name__ if isinstance(exception, ValidationError)
                                             else str(exception)[:200])
                continue
        for item_id in duplicates:
            results.pop(item_id, None)
            self.item_errors[item_id] = 'Duplicate item ID'
        for item_id, source in sources.items():
            if item_id in results:
                continue
            attempts = [provider]
            if provider == 'openai' and self.allow_fallback:
                attempts.append('openai_fallback')
            for candidate in attempts:
                try:
                    retry = self._request_with_retry(candidate, operation, [source], candidate != self.provider, retry=True)
                    if len(retry) == 1 and retry[0].get('id') == item_id:
                        results[item_id] = self._validate(operation, retry[0], source)
                        break
                except Exception as exception:
                    self.item_errors[item_id] = (type(exception).__name__ if isinstance(exception, ValidationError)
                                                 else str(exception)[:200])
        for item_id in results:
            self.item_errors.pop(item_id, None)
        return results
