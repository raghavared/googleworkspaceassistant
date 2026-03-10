from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.services.redis_service import redis_client

logger = logging.getLogger(__name__)


def _validate_config() -> None:
    warnings = []
    if not settings.OPENAI_API_KEY:
        warnings.append("OPENAI_API_KEY is not set – primary LLM will fail")
    if not settings.GOOGLE_GEMINI_API_KEY:
        warnings.append("GOOGLE_GEMINI_API_KEY is not set – fallback LLM will fail")
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        warnings.append("Google OAuth credentials not set – auth flow will fail")
    if settings.SECRET_KEY == "change-me-to-a-random-string":
        warnings.append("SECRET_KEY is still the default – change it for production")
    for w in warnings:
        logger.warning("CONFIG: %s", w)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=getattr(logging, settings.LOG_LEVEL),
        format="%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    _validate_config()
    logger.info("Starting up – connecting to Redis at %s", settings.REDIS_URL)
    try:
        await redis_client.initialize()
        logger.info("Redis connected")
    except Exception as exc:
        logger.error("Redis connection failed: %s – continuing without cache", exc)
    yield
    logger.info("Shutting down – closing Redis...")
    await redis_client.close()
    logger.info("Shutdown complete")


app = FastAPI(
    title="RxAssistant – Google Workspace Orchestrator",
    description="Agentic orchestrator for Gmail, Google Calendar, and Google Drive via natural language",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_middleware(request: Request, call_next):
    request_id = str(uuid.uuid4())[:8]
    request.state.request_id = request_id

    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000

    response.headers["X-Request-Id"] = request_id
    response.headers["X-Response-Time-Ms"] = f"{elapsed_ms:.1f}"

    logger.info(
        "%s %s %d %.1fms [%s]",
        request.method,
        request.url.path,
        response.status_code,
        elapsed_ms,
        request_id,
    )

    if request.method in ("POST", "PUT", "DELETE", "PATCH") and request.url.path.startswith("/api/"):
        user_id = request.headers.get("x-user-id", "anonymous")
        logger.info(
            "AUDIT user=%s method=%s path=%s status=%d request_id=%s",
            user_id,
            request.method,
            request.url.path,
            response.status_code,
            request_id,
        )

    return response


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", "unknown")
    logger.exception("Unhandled error [%s]: %s", request_id, exc)
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error",
            "request_id": request_id,
        },
    )


from app.api.routes import auth, query, sync  # noqa: E402
from app.api.websocket import router as ws_router  # noqa: E402

app.include_router(query.router, prefix="/api/v1", tags=["query"])
app.include_router(auth.router, prefix="/api/v1/auth", tags=["auth"])
app.include_router(sync.router, prefix="/api/v1/sync", tags=["sync"])
app.include_router(ws_router, prefix="/api/v1", tags=["websocket"])


@app.get("/health")
async def health():
    redis_ok = False
    try:
        await redis_client.r.ping()
        redis_ok = True
    except Exception:
        pass
    return {
        "status": "ok" if redis_ok else "degraded",
        "redis": "connected" if redis_ok else "disconnected",
        "version": "1.0.0",
    }
