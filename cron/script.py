
import json
import heapq
import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from datetime import (
    datetime,
    timezone
)
from pathlib import Path
from types import SimpleNamespace
from typing import (
    Optional,
    TypedDict,
)

import feedparser
import requests
from feedparser.util import FeedParserDict
from sqlalchemy import func, tuple_

from cron.ai.service import AIService
from cron.ai.article_provider import ArticleProvider
from cron.ai.schemas import NeutralFact
from cron.events.cluster import EventClusterer, ReplayArticle
from cron.events.config import EVENTS_COLLECTION
from cron.events.vector_store import EventVectorStore
from cron.util.article import (
    REQUEST_HEADERS,
    get_article_content,
    is_safe_article_url
)
from cron.util.backfill_vectors import upsert_article
from cron.util.log import add_log
from cron.util.url import normalize_article_url, normalize_item_guid
from shared.database import SessionLocal
from shared.models import (
    Articles,
    ArticleText,
    ArticleAppearances,
    ArticleEvents,
    Countries,
    OutletRunLog,
    PendingItem,
    Sources,
    add_outlet_token_usage,
    add_canonical_article,
    log_llm_call,
    complete_ingestion_run,
    fail_ingestion_run,
    find_article_by_url,
    complete_pending_item,
    get_seen_items,
    get_pending_items,
    get_feed_pending,
    queue_item,
    mark_pending_political,
    mark_pending_attempted,
    mark_item_seen,
    save_outlet_run_log,
    stage_appearance,
    stage_pending_item,
    start_ingestion_run,
)
from shared.search_service import SearchService


class SourceConfig(TypedDict, total=False):
    name: str
    url: str
    rss: bool


SourcesData = dict[str, dict[str, SourceConfig]]
SetupResult = tuple[AIService, SearchService, datetime, SourcesData]
SourceResult = tuple[Sources, str, str]

MAX_ITEMS_PER_OUTLET_PER_RUN = int(os.getenv("MAX_ITEMS_PER_OUTLET_PER_RUN", "20"))
MAX_CLASSIFICATIONS_PER_OUTLET_PER_RUN = int(os.getenv("MAX_CLASSIFICATIONS_PER_OUTLET_PER_RUN", "40"))
SOURCES_PATH = Path(__file__).resolve().parent / "sources.json"
FEED_TIMEOUT = (5, 20)
FEED_ATTEMPTS = 2
EVENT_CLUSTERING_ENABLED = os.getenv("EVENT_CLUSTERING_ENABLED") == "1"


def setup() -> SetupResult:
    """
    Initiates and declares the ai_service and vector_service. Opens the JSON
    file and saves it as data and sets the run time for the script.

    :return: the ai_service and vector_service instances, run_time and data
    variables
    """

    try:
        ai_service = AIService()
        vector_service = SearchService()
    except Exception as exception:
        add_log(
            f"AI or Vector Service failed to initialize "
            f"({type(exception).__name__}): {exception}"
        )
        raise

    run_time = datetime.now(timezone.utc)
    try:
        with SOURCES_PATH.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except Exception as exception:
        add_log(
            f"Sources file failed to load "
            f"({type(exception).__name__}): {exception}"
        )
        raise

    return ai_service, vector_service, run_time, data


def get_country(country: str) -> Optional[Countries]:
    """
    Finds the country object in the database from the name in the JSON data.

    :param country: the country name as per the JSON data
    :return: the matching country database object, or None if not found
    """

    try:
        country_object = Countries.get_country(country)
    except Exception as exception:
        add_log(
            f"{country}: failed to load country from database "
            f"({type(exception).__name__}): {exception}"
        )
        return None

    if not country_object:
        add_log(f"{country}: country is missing from database")
        return None
    return country_object


def get_source(
    country_object: Countries,
    country: str,
    source: str,
    config: SourceConfig,
) -> Optional[SourceResult]:
    """
    Gets the source object from the database based on the country name.

    :param country_object: the country object from the database
    :param country: the country name as per the JSON data
    :param source: the source name as per the JSON data
    :param config: the SourceConfig instance
    :return: the source object, or None if not found
    """

    try:
        source_name = config["name"]
        url = config["url"]
    except (KeyError, TypeError) as exception:
        add_log(
            f"{country} / {source}: invalid source configuration "
            f"({type(exception).__name__}): {exception}"
        )
        return None

    try:
        source_object = Sources.get_source_by_name(
            country_object.id,
            source_name
        )
    except Exception as exception:
        add_log(
            f"{country} / {source_name}: failed to load source from "
            f"database ({type(exception).__name__}): {exception}"
        )
        return None

    if not source_object:
        add_log(
            f"{country} / {source_name}: source is missing from database"
        )
        return None

    return source_object, source_name, url


def validate_feed(
    url: str,
    country: str,
    source_name: str,
) -> Optional[FeedParserDict]:
    """
    Gets the feed information and checks if the request / response was valid.

    :param url: the RSS feed URL
    :param country: the country name as per the JSON data
    :param source_name: the source name as per the JSON data
    :return: the feed object, or None if not found
    """

    for attempt in range(1, FEED_ATTEMPTS + 1):
        try:
            response = requests.get(
                url,
                headers=REQUEST_HEADERS,
                timeout=FEED_TIMEOUT,
            )
        except requests.RequestException as exception:
            if attempt == FEED_ATTEMPTS:
                add_log(
                    f"{country} / {source_name}: feed failed to load "
                    f"({type(exception).__name__}): {exception}"
                )
                return None
            add_log(
                f"{country} / {source_name}: feed request failed; retrying "
                f"({type(exception).__name__}): {exception}"
            )
            time.sleep(1)
            continue

        try:
            if response.status_code == 200:
                try:
                    feed = feedparser.parse(response.content)
                except Exception as exception:
                    add_log(
                        f"{country} / {source_name}: feed failed to parse "
                        f"({type(exception).__name__}): {exception}"
                    )
                    return None
                break

            if response.status_code < 500 or attempt == FEED_ATTEMPTS:
                add_log(
                    f"{country} / {source_name}: feed returned status "
                    f"{response.status_code}"
                )
                return None

            add_log(
                f"{country} / {source_name}: feed returned status "
                f"{response.status_code}; retrying"
            )
        finally:
            response.close()

        time.sleep(1)

    if not feed.entries:
        add_log(f"{country} / {source_name}: feed returned no articles")
    return feed


def item_published_at(entry: FeedParserDict) -> Optional[datetime]:
    published = getattr(entry, "published_parsed", None)
    if not published:
        return None
    try:
        return datetime(*published[:6], tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def setup_event_clusterer(
    ai_service: AIService,
    run_id: int,
) -> EventClusterer | None:
    if not EVENT_CLUSTERING_ENABLED:
        return None
    try:
        vectors = EventVectorStore(EVENTS_COLLECTION)
        vectors.ensure()
        session = SessionLocal()
        return EventClusterer(session, vectors, ai_service, run_id)
    except Exception as exception:
        add_log(
            f"event clustering failed to initialize "
            f"({type(exception).__name__}): {exception}"
        )
        return None


def cluster_new_article(
    clusterer: EventClusterer,
    article: Articles,
    country: str,
) -> bool:
    try:
        fact = NeutralFact.reject_refusals((article.neutral_fact or {}).get("fact"))
        vectors = clusterer.vectors.article_vectors([article.id])
        vector = vectors.get(article.id)
        if article.unclusterable or not fact or not vector:
            add_log(
                f"event clustering skipped article {article.id}: "
                f"missing fact vector"
            )
            return False
        clusterer.process(ReplayArticle(
            id=article.id,
            source_id=article.source_id,
            country=country,
            fact=article.neutral_fact,
            vector=vector,
            observed_at=article.published_at or article.captured_at,
        ))
        clusterer.session.commit()
        return True
    except Exception as exception:
        clusterer.session.rollback()
        add_log(
            f"event clustering failed for article {article.id} "
            f"({type(exception).__name__}): {exception}"
        )
        return False


def pending_cluster_articles(run_id: int):
    observed = func.coalesce(Articles.published_at, Articles.captured_at)
    ordering = (observed, Articles.id, PendingItem.outlet_id, PendingItem.guid)
    cursor = None
    while True:
        with SessionLocal() as session:
            query = (
                session.query(PendingItem, Articles, Countries.name)
                .join(Articles, Articles.id == PendingItem.article_id)
                .join(Sources, Sources.id == PendingItem.outlet_id)
                .join(Countries, Countries.id == Sources.country_id)
                .join(ArticleAppearances, (ArticleAppearances.run_id == PendingItem.run_id) &
                      (ArticleAppearances.source_id == PendingItem.outlet_id) &
                      (ArticleAppearances.article_id == PendingItem.article_id))
                .filter(PendingItem.run_id == run_id)
            )
            if cursor is not None:
                query = query.filter(tuple_(*ordering) > tuple_(*cursor))
            batch = query.order_by(*ordering).limit(25).all()
        if not batch:
            return
        pending, article, _ = batch[-1]
        cursor = (article.published_at or article.captured_at, article.id,
                  pending.outlet_id, pending.guid)
        yield from batch


def provider_request(provider, operation, items):
    try:
        results = provider.process(operation, items)
        return results, dict(getattr(provider, 'item_errors', {}))
    except Exception as exception:
        return {}, {item['id']: type(exception).__name__ for item in items}


def retry_missing_fact(article, pending, provider, country):
    with SessionLocal() as session:
        stored = session.query(Articles).filter_by(id=article.id).with_for_update().one()
        if stored.unclusterable or (stored.neutral_fact or {}).get('fact'):
            return stored
        if stored.fact_retry_started:
            stored.unclusterable = True
            session.commit()
            session.refresh(stored)
            return stored
        stored.fact_retry_started = True
        session.commit()
        stored_text = session.get(ArticleText, article.id)
        source = pending.description or (stored_text.raw_text if stored_text else pending.headline)
    item_id = str(article.id)
    results, failures = provider_request(provider, 'process', [{
        'id': item_id, 'headline': pending.headline, 'text': source, 'country': country,
    }])
    result = results.get(item_id)
    fact = result.article.neutral_fact.model_dump(by_alias=True) if result else {'fact': None}
    if not result:
        add_log(f'fact retry failed for article {article.id}: {failures.get(item_id, "missing output")}')
    with SessionLocal() as session:
        stored = session.get(Articles, article.id)
        stored.neutral_fact = fact
        if result:
            stored.has_factual_content = result.article.has_factual_content
        stored.unclusterable = not bool(fact.get('fact'))
        session.commit()
        session.refresh(stored)
        return stored


CLASSIFICATION_DEFERRED = object()


def classified_items(items, source_id, seen, provider, country, executor, limit=None):
    iterator = iter(items)
    classified = 0
    while True:
        pending = []
        for _ in range(6):
            batch = list(islice(iterator, provider.batch_size))
            if not batch:
                break
            candidates = {}
            deferred = set()
            for entry, guid, normalized, _, item_pending in batch:
                known = item_pending is None and (guid in seen or normalized in seen)
                if not known and not (item_pending and item_pending.political) and (getattr(entry, 'title', '') or '').strip():
                    item_id = hashlib.sha256(f'{source_id}:{guid}'.encode()).hexdigest()
                    if item_id not in candidates:
                        if limit is not None and classified >= limit:
                            deferred.add(item_id)
                        else:
                            candidates[item_id] = {'id': item_id, 'headline': entry.title, 'country': country}
                            classified += 1
            future = executor.submit(provider_request, provider, 'classify', list(candidates.values())) if candidates else None
            pending.append((batch, future, deferred))
        if not pending:
            return
        completed = [(batch, future.result() if future else ({}, {}), deferred) for batch, future, deferred in pending]
        for batch, (results, failures), deferred in completed:
            provider.item_errors = failures
            for item in batch:
                item_id = hashlib.sha256(f'{source_id}:{item[1]}'.encode()).hexdigest()
                yield (*item, CLASSIFICATION_DEFERRED if item_id in deferred else results.get(item_id))


def main() -> None:
    if MAX_ITEMS_PER_OUTLET_PER_RUN < 1 or MAX_CLASSIFICATIONS_PER_OUTLET_PER_RUN < 1:
        raise ValueError("Ingestion limits must be positive")

    ai_service, vector_service, run_time, data = setup()
    article_provider = ArticleProvider(provider='openai')
    executor = ThreadPoolExecutor(max_workers=6)
    run_id = start_ingestion_run(run_time)
    def record_call(record):
        try:
            log_llm_call(run_id, record)
        except Exception as exception:
            add_log(f'LLM call log failed ({type(exception).__name__}): {exception}')
    article_provider.log_call = record_call
    ai_service.log_call = record_call
    configured_sources = sum(len(sources) for sources in data.values())
    successful_sources = 0
    event_clusterer = setup_event_clusterer(ai_service, run_id)
    completed = False

    try:
        for country, sources in data.items():
            country_object = get_country(country)
            if not country_object:
                continue
            for source, config in sources.items():
                source_result = get_source(country_object, country, source, config)
                if not source_result:
                    continue
                source_object, source_name, url = source_result
                log = OutletRunLog(
                    run_id=run_id, outlet_id=source_object.id, feed_size=0,
                    new_items=0, political=0, processed=0, skipped_by_cap=0,
                    no_factual_content=0,
                    gap=False, cheap_pass_calls=0, full_pass_calls=0,
                    input_tokens=0, output_tokens=0,
                )
                input_start = ai_service.input_tokens + vector_service.input_tokens + article_provider.input_tokens
                output_start = ai_service.output_tokens + article_provider.output_tokens
                pending_batches = []
                try:
                    feed = validate_feed(url, country, source_name)
                    entries = feed.entries if feed is not None else []
                    if entries:
                        successful_sources += 1
                    log.feed_size = len(entries)
                    items = []
                    for entry in entries:
                        try:
                            link = getattr(entry, "link", "")
                            guid = normalize_item_guid(getattr(entry, "id", ""), link)
                            normalized = normalize_article_url(link)
                            items.append((entry, guid, normalized, item_published_at(entry)))
                        except (ValueError, TypeError, AttributeError) as exception:
                            add_log(f"{country} / {source_name}: invalid feed item ({exception})")
                    seen, has_history = get_seen_items(
                        source_object.id,
                        list({key for _, guid, link, _ in items for key in (guid, link)}),
                    )
                    log.gap = feed is not None and has_history and not any(
                        guid in seen or link in seen for _, guid, link, _ in items
                    )
                    if log.gap:
                        add_log(f"WARNING: {country} / {source_name}: no known feed items; possible ingestion gap")
                    for entry, guid, normalized, published_at in items:
                        if guid not in seen and normalized not in seen:
                            try:
                                queue_item(source_object.id, guid, run_id, run_time,
                                           getattr(entry, 'link', ''),
                                           getattr(entry, 'title', '') or '', published_at,
                                           getattr(entry, 'summary', '') or '')
                            except Exception as exception:
                                add_log(f"{country} / {source_name}: could not queue item "
                                        f"({type(exception).__name__}): {exception}")
                    feed_guids = {guid for _, guid, _, _ in items}
                    feed_pending = get_feed_pending(source_object.id, feed_guids)
                    def queued_items():
                        for pending in get_pending_items(source_object.id, feed_guids, run_time):
                            entry = SimpleNamespace(
                                link=pending.link, title=pending.headline,
                                summary=getattr(pending, 'description', None) or '',
                                published_parsed=(pending.published_at.utctimetuple()
                                                  if pending.published_at else None),
                            )
                            yield (entry, pending.guid, normalize_article_url(pending.link),
                                   pending.published_at, pending)
                    minimum = datetime.min.replace(tzinfo=timezone.utc)
                    maximum = datetime.max.replace(tzinfo=timezone.utc)
                    def priority(item):
                        pending = item[4]
                        return (getattr(pending, 'last_attempted_at', None) or minimum,
                                maximum - (item[3] or minimum), item[1])
                    feed_items = ((entry, guid, normalized, published_at, feed_pending.get(guid))
                                  for entry, guid, normalized, published_at in items)
                    feed_items = sorted(feed_items, key=priority)
                    ordered_items = heapq.merge(feed_items, queued_items(),
                                                key=priority)
                    position = 0
                    accepted = 0
                    attempts = 0
                    attempt_deferred = 0
                    classification_deferred = 0
                    keys = set()
                    ready = []
                    pending_batches = []
                    def flush_articles():
                        nonlocal accepted, successful_sources
                        batch = ready[:]
                        ready.clear()
                        inputs = []
                        fetched = {}
                        for item_entry, item_guid, item_normalized, item_position in batch:
                            item_id = hashlib.sha256(f'{source_object.id}:{item_guid}'.encode()).hexdigest()
                            try:
                                if not is_safe_article_url(item_entry.link):
                                    raise ValueError('Unsafe article URL')
                                try:
                                    content = get_article_content(item_entry.link)
                                except Exception as exception:
                                    add_log(f'{country} / {source_name}: article fetch failed ({type(exception).__name__}): {exception}')
                                    content = ''
                                body_available = bool(content and content.strip() and content != 'empty article.')
                                if not body_available:
                                    content = getattr(item_entry, 'summary', '') or item_entry.title
                                fetched[item_id] = (item_entry, item_guid, item_normalized,
                                                    item_position, content, datetime.now(timezone.utc), body_available)
                                inputs.append({'id': item_id, 'headline': item_entry.title, 'text': content, 'country': country})
                            except Exception as exception:
                                accepted -= 1
                                add_log(f'{country} / {source_name}: article fetch failed ({type(exception).__name__}): {exception}')
                        if not inputs:
                            return
                        future = executor.submit(provider_request, article_provider, 'process', inputs)
                        pending_batches.append((future, inputs, fetched))
                        if len(pending_batches) >= 6:
                            finish_batch()
                    def finish_batch():
                        nonlocal accepted, successful_sources
                        future, inputs, fetched = pending_batches.pop(0)
                        results, failures = future.result()
                        for item in inputs:
                            item_id = item['id']
                            result = results.get(item_id)
                            if result is None:
                                accepted -= 1
                                reason = failures.get(item_id, 'missing output')
                                add_log(f'{country} / {source_name}: article processing failed ({reason})')
                                continue
                            item_entry, item_guid, item_normalized, item_position, content, fetched_at, body_available = fetched[item_id]
                            saved = False
                            try:
                                processed = result.article
                                overview = f'{result.headline.translated_headline}:{processed.summary}'
                                try:
                                    vector = vector_service.embed(overview)
                                except Exception as exception:
                                    add_log(f'{country} / {source_name}: embedding failed ({type(exception).__name__}): {exception}')
                                    vector = None
                                article = Articles(
                                    source_id=source_object.id, headline=item_entry.title,
                                    translated_headline=result.headline.translated_headline,
                                    link=item_entry.link, summary=processed.summary if body_available else 'This article could not be summarized.',
                                    references_original=processed.references if body_available else [],
                                    references_translated=result.translated_references if body_available else [],
                                    tags=processed.tags, embedding=vector,
                                    published_at=item_published_at(item_entry),
                                    has_factual_content=processed.has_factual_content,
                                    neutral_fact=processed.neutral_fact.model_dump(by_alias=True), captured_at=run_time,
                                )
                                new_article = article
                                article = add_canonical_article(
                                    new_article, item_normalized,
                                    pending={'outlet_id': source_object.id, 'guid': item_guid,
                                             'run_id': run_id, 'first_seen': run_time},
                                    raw_text=content if body_available else None, fetched_at=fetched_at,
                                )
                                saved = True
                                if article is new_article and article.has_factual_content is False:
                                    log.no_factual_content += 1
                                stage_pending_item(source_object.id, item_guid, article.id, run_id, run_time)
                                upsert_article(article, vector_service)
                                if stage_appearance(run_id, source_object.id, article.id, item_position):
                                    if not entries:
                                        successful_sources += 1
                                if not EVENT_CLUSTERING_ENABLED and (article.neutral_fact or {}).get('fact'):
                                    complete_pending_item(source_object.id, item_guid)
                                log.processed += 1
                            except Exception as exception:
                                if not saved:
                                    accepted -= 1
                                add_log(f'{country} / {source_name}: item failed ({type(exception).__name__}): {exception}')
                    for entry, guid, normalized, published_at, pending, classification in classified_items(
                        ordered_items, source_object.id, seen, article_provider, country, executor,
                        limit=MAX_CLASSIFICATIONS_PER_OUTLET_PER_RUN,
                    ):
                        if guid in feed_guids:
                            if guid in keys:
                                continue
                            keys.add(guid)
                        reserved = False
                        try:
                            link = getattr(entry, "link", "")
                            article = None
                            if pending is not None and pending.article_id is not None:
                                with SessionLocal() as session:
                                    article = session.get(Articles, pending.article_id)
                            known = pending is None and (guid in seen or normalized in seen)
                            if article is None:
                                article = find_article_by_url(normalized, link)
                            if not known and guid in feed_guids:
                                log.new_items += 1
                            if known:
                                if guid not in seen:
                                    mark_item_seen(source_object.id, guid, run_time)
                                    seen.add(guid)
                                if article and stage_appearance(run_id, source_object.id, article.id, position):
                                    position += 1
                                continue

                            retrying = pending is not None and pending.political
                            if not retrying and article is not None:
                                with SessionLocal() as session:
                                    retrying = (
                                        session.query(PendingItem.article_id)
                                        .filter_by(article_id=article.id).first() is not None
                                    )

                            if article and not retrying and (pending is None or pending.article_id is None):
                                if pending is None:
                                    mark_item_seen(source_object.id, guid, run_time)
                                else:
                                    complete_pending_item(source_object.id, guid)
                                seen.add(guid)
                                if stage_appearance(run_id, source_object.id, article.id, position):
                                    position += 1
                                continue

                            if pending is None:
                                queue_item(source_object.id, guid, run_id, run_time, link,
                                           getattr(entry, 'title', '') or '', published_at,
                                           getattr(entry, 'summary', '') or '')
                            if not retrying:
                                if classification is CLASSIFICATION_DEFERRED:
                                    classification_deferred += 1
                                    continue
                                log.cheap_pass_calls += 1
                                if classification is None:
                                    mark_pending_attempted(source_object.id, guid, datetime.now(timezone.utc))
                                    item_id = hashlib.sha256(f'{source_object.id}:{guid}'.encode()).hexdigest()
                                    reason = getattr(article_provider, 'item_errors', {}).get(item_id, 'missing output')
                                    add_log(f"{country} / {source_name}: headline classification failed ({reason})")
                                    continue
                                if not classification.political:
                                    complete_pending_item(source_object.id, guid)
                                    seen.add(guid)
                                    continue
                                mark_pending_political(source_object.id, guid)
                            elif pending is None:
                                mark_pending_political(source_object.id, guid)
                            log.political += 1
                            if accepted >= MAX_ITEMS_PER_OUTLET_PER_RUN:
                                if ready:
                                    flush_articles()
                                while pending_batches:
                                    finish_batch()
                            if accepted >= MAX_ITEMS_PER_OUTLET_PER_RUN:
                                log.skipped_by_cap += 1
                                continue
                            if attempts >= 2 * MAX_ITEMS_PER_OUTLET_PER_RUN:
                                log.skipped_by_cap += 1
                                attempt_deferred += 1
                                continue
                            mark_pending_attempted(source_object.id, guid, datetime.now(timezone.utc))
                            attempts += 1
                            accepted += 1
                            reserved = True
                            if article is None:
                                log.full_pass_calls += 1
                                ready.append((entry, guid, normalized, position))
                                position += 1
                                if len(ready) == article_provider.batch_size:
                                    flush_articles()
                                continue
                            if pending and pending.run_id != run_id and not article.unclusterable and not (article.neutral_fact or {}).get('fact'):
                                article = retry_missing_fact(article, pending, article_provider, country)
                            stage_pending_item(source_object.id, guid, article.id, run_id, run_time)
                            upsert_article(article, vector_service)
                            if stage_appearance(run_id, source_object.id, article.id, position):
                                position += 1
                                if not entries:
                                    successful_sources += 1
                            if article.unclusterable or (not EVENT_CLUSTERING_ENABLED and (article.neutral_fact or {}).get('fact')):
                                complete_pending_item(source_object.id, guid)
                            log.processed += 1
                        except Exception as exception:
                            if reserved:
                                accepted -= 1
                            add_log(f"{country} / {source_name}: item failed ({type(exception).__name__}): {exception}")
                    if ready:
                        flush_articles()
                    while pending_batches:
                        finish_batch()
                    if log.skipped_by_cap > attempt_deferred:
                        add_log(f"{country} / {source_name}: cap hit; {log.skipped_by_cap - attempt_deferred} political items deferred")
                    if attempt_deferred:
                        add_log(f"{country} / {source_name}: attempt limit hit; {attempt_deferred} political items deferred")
                    if classification_deferred:
                        add_log(f"{country} / {source_name}: classification limit hit; {classification_deferred} items deferred")
                except Exception as exception:
                    add_log(f"{country} / {source_name}: feed failed ({type(exception).__name__}): {exception}")
                finally:
                    for future, _, _ in pending_batches:
                        future.result()
                    pending_batches = []
                    log.input_tokens = ai_service.input_tokens + vector_service.input_tokens + article_provider.input_tokens - input_start
                    log.output_tokens = ai_service.output_tokens + article_provider.output_tokens - output_start
                    try:
                        if save_outlet_run_log(log):
                            add_log(f"WARNING: {country} / {source_name}: cap or attempt limit hit for three consecutive runs")
                    except Exception as exception:
                        add_log(f"{country} / {source_name}: run log failed ({type(exception).__name__}): {exception}")

        if configured_sources == 0 or successful_sources == 0:
            raise RuntimeError("Ingestion run has no successfully fetched feeds")
        complete_ingestion_run(run_id, [])
        completed = True
    except Exception:
        fail_ingestion_run(run_id)
        raise
    finally:
        executor.shutdown(wait=True)
        if event_clusterer:
            try:
                if completed:
                    for pending, article, country in pending_cluster_articles(run_id):
                        with SessionLocal() as session:
                            already_clustered = session.get(ArticleEvents, article.id) is not None
                        input_start = ai_service.input_tokens
                        output_start = ai_service.output_tokens
                        clustered = already_clustered or cluster_new_article(event_clusterer, article, country)
                        add_outlet_token_usage(run_id, pending.outlet_id,
                                               ai_service.input_tokens - input_start,
                                               ai_service.output_tokens - output_start)
                        if clustered:
                            complete_pending_item(pending.outlet_id, pending.guid)
                input_start = ai_service.input_tokens
                output_start = ai_service.output_tokens
                event_clusterer.finalize()
                event_clusterer.session.commit()
                add_log(f"event finalization tokens: input={ai_service.input_tokens - input_start}, "
                        f"output={ai_service.output_tokens - output_start}")
            except Exception as exception:
                event_clusterer.session.rollback()
                add_log(f"event clustering failed to finalize ({type(exception).__name__}): {exception}")
        if event_clusterer:
            event_clusterer.session.close()


if __name__ == "__main__":
    main()
