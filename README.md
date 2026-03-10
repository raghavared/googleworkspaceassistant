# RxAssistant – Agentic Google Workspace Orchestrator

An intelligent orchestrator that executes natural language queries across Gmail, Google Calendar, and Google Drive. The system classifies intent via LLM, builds execution DAGs, routes to service agents in parallel, performs semantic search with pgvector, and synthesizes natural language responses.

## Architecture

```
User Query
    ↓
Intent Classifier (OpenAI gpt-4o-mini / Gemini fallback)
    ↓
Query Planner (DAG with parallel + sequential steps)
    ↓
Service Orchestrator (asyncio.gather for parallel execution)
├→ Gmail Agent  (search, read, send, draft, labels)
├→ GCal Agent   (search, create, update, delete events)
└→ Drive Agent  (search, read, share, create folder, move)
    ↓
Embedding & Search (pgvector cosine similarity + metadata filters)
    ↓
Response Synthesizer (LLM-generated natural language)
```

## Stack

| Component | Technology |
|-----------|-----------|
| API Framework | FastAPI (async) |
| Database | PostgreSQL 16 + pgvector |
| Cache / Broker | Redis 7 |
| Task Queue | Celery |
| LLM (primary) | OpenAI gpt-4o-mini |
| LLM (fallback) | Google Gemini 2.0 Flash |
| Embeddings | text-embedding-3-small (1536d) |
| Vector Search | pgvector IVFFlat |
| Auth | Google OAuth2 |
| Container | Docker Compose |

## Quick Start

### Prerequisites

- Docker & Docker Compose
- Google Cloud project with OAuth2 credentials
- OpenAI API key
- (Optional) Google Gemini API key for fallback

### 1. Clone & Configure

```bash
cp .env.example .env
# Edit .env with your API keys and Google OAuth credentials
```

### 2. Start Services

```bash
docker compose up -d
```

This starts PostgreSQL (pgvector), Redis, the FastAPI app, Celery worker, and Celery beat.

### 3. Run Migrations

```bash
docker compose exec app alembic upgrade head
```

### 4. Authenticate

Open `http://localhost:8000/api/v1/auth/google` in your browser to complete OAuth2 flow. Save the returned `user_id`.

### 5. Query

```bash
curl -X POST http://localhost:8000/api/v1/query \
  -H "Content-Type: application/json" \
  -H "X-User-Id: YOUR_USER_ID" \
  -d '{"query": "What'\''s on my calendar next week?"}'
```

### 6. Trigger Sync

```bash
curl -X POST http://localhost:8000/api/v1/sync/trigger \
  -H "X-User-Id: YOUR_USER_ID"
```

## Development (without Docker)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Start Postgres and Redis separately, then:
uvicorn app.main:app --reload

# In another terminal:
celery -A app.workers.celery_app worker --loglevel=info
celery -A app.workers.celery_app beat --loglevel=info
```

## Running Tests

```bash
pip install -r requirements.txt
pytest -v
```

## API Docs

- Interactive docs: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`
- See [API.md](API.md) for endpoint reference.

## Key Design Decisions

1. **No LangChain/LlamaIndex** – orchestration built from scratch with custom DAG execution
2. **Fallback LLM** – OpenAI primary, Gemini auto-fallback on any failure
3. **Hybrid search** – pgvector cosine similarity combined with metadata filters (date, sender, attendees)
4. **Async everywhere** – FastAPI + asyncpg + asyncio.gather for true parallelism
5. **Conversation context** – Last 5 queries stored in Redis for resolving references like "that email"

See [DESIGN.md](DESIGN.md) for scaling strategy and architectural details.
