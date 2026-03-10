# Design Document – Scaling to 1M Users

## Current Architecture

```
                        ┌──────────────┐
                        │   Client     │
                        └──────┬───────┘
                               │
                        ┌──────▼───────┐
                        │ Load Balancer│
                        └──────┬───────┘
                               │
              ┌────────────────┼────────────────┐
              │                │                │
       ┌──────▼──────┐  ┌──────▼──────┐ ┌───────▼─────┐
       │ API Server  │  │ API Server  │ │ API Server  │
       │ (FastAPI)   │  │ (FastAPI)   │ │ (FastAPI)   │
       └──────┬──────┘  └──────┬──────┘ └─────-─┬─────┘
              │                │                │
     ┌────────┴────────────────┴────────────────┴────────┐
     │                                                   │
┌────▼────┐                                        ┌─────▼─────┐
│  Redis  │                                        │ PostgreSQL│
│ (Cache) │                                        │ (pgvector)│
└────┬────┘                                        └─────┬─────┘
     │                                                   │
┌────▼──────────────────┐                                │
│   Celery Workers      │────────────────────────────────┘
│   (Background Sync)   │
└───────────┬───────────┘
            │
     ┌──────▼──────┐
     │ Google APIs  │
     │ + LLM APIs   │
     └─────────────┘
```

## Scaling Strategy

### 1. Horizontal API Scaling

- FastAPI servers are stateless – scale behind a load balancer (ALB/NGINX)
- Target: 50-100 API instances behind round-robin LB
- Each instance handles ~200 concurrent connections
- Health checks on `/health` endpoint

### 2. Database Sharding

**User-based partitioning** across multiple PostgreSQL instances:

```
User ID hash → Shard assignment
Shard 0: user_ids where hash(id) % N == 0
Shard 1: user_ids where hash(id) % N == 1
...
```

- All cache tables (gmail_cache, gcal_cache, gdrive_cache) partitioned by `user_id`
- Conversations table partitioned by `user_id`
- Each shard runs its own pgvector indexes
- Connection pooling via PgBouncer (200 connections per shard)

### 3. Caching Layers

**L1 – In-Process Cache (per API instance)**
- LRU cache for hot intent classifications
- TTL: 5 minutes, max 1000 entries

**L2 – Redis Cluster**
- Intent classifications: 1hr TTL
- Embeddings: 1hr TTL
- Conversation context: 24hr TTL, last 5 queries
- Rate limit counters: sliding window
- Target cache hit rate: >80%

**L3 – Database**
- Persistent storage for all cache tables
- Full-text search fallback when vector search is slow

### 4. Task Queue Scaling

- Celery workers scaled independently (10-50 workers per region)
- Dedicated queues: `sync-gmail`, `sync-gcal`, `sync-drive`, `query-execution`
- Priority queue for user-initiated syncs vs. background periodic syncs
- Rate-limited consumer groups to respect Google API quotas (250 units/sec shared)

### 5. Background Sync Architecture

```
Celery Beat (every 15 min)
    ↓
Enqueue sync tasks for active users (staggered)
    ↓
Celery Workers (concurrent, rate-limited)
├→ Fetch new emails (Gmail API)
├→ Fetch recent events (Calendar API)
└→ Fetch modified files (Drive API)
    ↓
Generate embeddings (batch, via LLM API)
    ↓
Upsert into cache tables with embeddings
```

- Incremental sync: only fetch items newer than `last_synced_at`
- Batch embedding: up to 512 texts per API call
- Staggered scheduling: spread 1M users across 15-minute window

### 6. Rate Limiting

| Layer | Limit | Implementation |
|-------|-------|---------------|
| Per-user API | 100 req/hr | Redis sorted set sliding window |
| Google API global | 250 units/sec | Token bucket per service |
| LLM API | Based on tier | Retry with exponential backoff |
| Embedding API | 3000 RPM | Request queue with backpressure |

### 7. Multi-Region Deployment

```
US-East    ←→  EU-West    ←→  APAC-Southeast
(primary)     (replica)      (replica)

Each region:
- API servers (autoscaling group)
- Redis cluster (regional)
- PostgreSQL (read replica)
- Celery workers
```

- GeoDNS routes users to nearest region
- Write operations route to primary region
- Read-heavy cache operations served locally
- Cross-region replication lag target: <5 seconds

### 8. Embedding Strategy

**What to embed:**
- Emails: `subject + body_preview` (first 500 chars)
- Events: `title + description + location`
- Files: `name + content_preview` (first 500 chars, extracted from Docs/Sheets/text)

**Chunking:**
- Email threads: embed each message separately
- Long documents: chunk at 500-char boundaries with 50-char overlap

**Temporal decay:**
- More recent items get slight boost in similarity score
- `adjusted_score = cosine_sim * (1 + 0.1 * recency_factor)`

**Index strategy:**
- IVFFlat for < 1M vectors per shard (good balance of speed vs. accuracy)
- Consider HNSW for > 1M vectors (better recall at higher memory cost)
- Probes: 10 for IVFFlat (tuned for Precision@5 > 0.8)

### 9. Observability

**Metrics to monitor:**
| Metric | Target | Alert Threshold |
|--------|--------|----------------|
| P99 query latency | <2s | >3s |
| P50 query latency | <500ms | >1s |
| Cache hit rate | >80% | <60% |
| Google API error rate | <0.1% | >1% |
| Embedding freshness | <15min lag | >30min |
| LLM fallback rate | <5% | >20% |

**Stack:** Prometheus + Grafana for metrics, structured JSON logging, distributed tracing with OpenTelemetry.

### 10. Security

- OAuth tokens encrypted at rest (AES-256)
- Multi-tenant isolation: all queries filtered by `user_id`
- Audit log for all write operations (send email, create event, share file)
- JWT for API authentication between services
- Secrets managed via environment variables / vault

## Cost Estimation (1M Users)

| Resource | Monthly Cost (est.) |
|----------|-------------------|
| PostgreSQL (3 shards, r6g.xlarge) | $2,400 |
| Redis Cluster (3 nodes, r6g.large) | $1,200 |
| API Servers (20x c6g.large) | $2,000 |
| Celery Workers (10x c6g.large) | $1,000 |
| OpenAI API (embeddings + chat) | $3,000-5,000 |
| Google API (Calendar, Gmail, Drive) | Included in Workspace |
| Load Balancer + networking | $500 |
| **Total** | **~$10,000-12,000/mo** |
