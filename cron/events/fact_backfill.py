from datetime import datetime, timezone

from qdrant_client import models
from sqlalchemy.dialects.postgresql import insert

from cron.ai.article_provider import ArticleProvider
from cron.ai.schemas import NeutralFact
from cron.util.article import get_article_content
from cron.util.backfill_vectors import (
    FACT_VECTOR,
    create_collection,
    get_client,
    upsert_article,
)
from cron.util.log import add_log
from shared.database import SessionLocal
from shared.models import Articles, ArticleText, Countries, Sources, log_llm_call
from shared.search_service import COLLECTION, SearchService


def backfill_facts() -> int:
    def record_call(record):
        try:
            log_llm_call(None, record)
        except Exception as exception:
            add_log(f'LLM call log failed ({type(exception).__name__}): {exception}')

    provider = ArticleProvider(log_call=record_call)
    search_service = SearchService()
    client = get_client()
    create_collection(client)
    completed = 0
    with SessionLocal() as session:
        countries = [row[0] for row in session.query(Countries.name).order_by(Countries.id).all()]

    for country in countries:
        cursor = 0
        while True:
            with SessionLocal() as session:
                batch = (session.query(Articles).join(Sources, Sources.id == Articles.source_id)
                         .join(Countries, Countries.id == Sources.country_id)
                         .filter(Articles.id > cursor, Countries.name == country)
                         .order_by(Articles.id).limit(provider.batch_size).all())
            if not batch:
                break
            cursor = batch[-1].id
            inputs = []
            fetched = {}
            for article in batch:
                if article.unclusterable:
                    continue
                if NeutralFact.reject_refusals((article.neutral_fact or {}).get('fact')):
                    continue
                try:
                    content = get_article_content(article.link)
                    if content == 'empty article.':
                        continue
                    item_id = str(article.id)
                    fetched[item_id] = (content, datetime.now(timezone.utc))
                    inputs.append({'id': item_id, 'headline': article.headline, 'text': content, 'country': country})
                except Exception as exception:
                    add_log(f'fact backfill article {article.id}: fetch failed ({type(exception).__name__}): {exception}')
            results = provider.process('process', inputs) if inputs else {}

            for article in batch:
                if article.unclusterable:
                    continue
                fact = NeutralFact.reject_refusals((article.neutral_fact or {}).get('fact'))
                if not fact:
                    item_id = str(article.id)
                    result = results.get(item_id)
                    if result is None:
                        reason = provider.item_errors.get(item_id, 'missing output')
                        add_log(f'fact backfill article {article.id}: processing failed ({reason})')
                        continue
                    content, fetched_at = fetched[item_id]
                    fact_data = result.article.neutral_fact.model_dump(by_alias=True)
                    with SessionLocal() as session:
                        stored = session.get(Articles, article.id)
                        stored.neutral_fact = fact_data
                        stored.has_factual_content = result.article.has_factual_content
                        session.execute(insert(ArticleText).values(article_id=article.id,
                                        raw_text=content, fetched_at=fetched_at).on_conflict_do_nothing())
                        session.commit()
                    article.neutral_fact = fact_data
                    fact = fact_data['fact']
                    if not fact:
                        continue
                try:
                    record = client.retrieve(
                        COLLECTION,
                        [article.id],
                        with_payload=False,
                        with_vectors=[FACT_VECTOR],
                    )
                    if record and FACT_VECTOR in (record[0].vector or {}):
                        continue
                    if not record:
                        upsert_article(article, search_service)
                    else:
                        client.update_vectors(
                            COLLECTION,
                            [models.PointVectors(id=article.id, vector={
                                FACT_VECTOR: search_service.embed(fact),
                            })],
                            wait=True,
                        )
                except Exception as exception:
                    add_log(f'fact backfill article {article.id}: Qdrant update failed ({type(exception).__name__}): {exception}')
                    continue
                completed += 1
                print(f'backfilled {completed}: article {article.id}')

    return completed


if __name__ == '__main__':
    print(f'backfilled {backfill_facts()} facts')
