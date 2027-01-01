# Search

Search is hybrid: dense OpenAI embeddings supply semantic relevance and BM25
supplies keyword relevance. Qdrant fuses matching candidates using reciprocal
rank fusion (RRF); Postgres has fallback queries for a Qdrant outage. Results
with an RRF score below 0.01 are excluded on both paths. The 20-result pages
and charts use the full qualifying result set; changing pages does not rerun
the search.

The two paths deliberately use the same RRF rule: `1 / (60 + rank)` using
one-based ranks. Qdrant reports zero-based ranks, so its configured constant
is 61. Keep this relationship intact if either implementation changes.

Qdrant point ids mirror `articles.id`; the hydrated article content always
comes from Postgres. The `idx_articles_search_fts` and
`idx_articles_embedding_hnsw` indexes exist only to keep the fallback fast.

Check consistency without writing anything:

```sh
QDRANT_URL=... QDRANT_API_KEY=... python scripts/audit_qdrant.py \
  --database-url postgresql:///osipress --since 2026-09-01
```

The optional `--since` limits missing-point checks to recent articles, but
orphan detection always compares every Qdrant point with every Postgres id.
