import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.routes import documents, health, shares
from app.core.config import get_settings
from app.database.session import Base, engine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("zguard")


def _ensure_sqlite_columns() -> None:
    """Apply idempotent additive column migrations for existing local SQLite databases."""
    migrations = [
        ("detections", "rejection_reason", "VARCHAR(500)"),
        ("detections", "manual_bbox_json", "TEXT"),
        ("verifications", "residual_issues_json", "TEXT"),
        ("verifications", "stage_timings_json", "TEXT"),
        ("translated_artifacts", "residual_issues_json", "TEXT"),
        ("translated_artifacts", "stage_timings_json", "TEXT"),
    ]
    with engine.begin() as conn:
        for table_name, col_name, col_type in migrations:
            existing = {
                row[1]
                for row in conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
            }
            if existing and col_name not in existing:
                conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}"))


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    settings.resolved_storage_path
    Base.metadata.create_all(bind=engine)
    _ensure_sqlite_columns()
    logger.info("Z-Guard backend initialized (storage=%s)", settings.resolved_storage_path)
    yield


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_origin_regex=settings.cors_origin_regex or None,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition"],
    )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled server error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error while processing request."},
        )

    app.include_router(health.router, prefix="/api/v1")
    app.include_router(documents.router, prefix="/api/v1")
    app.include_router(shares.router, prefix="/api/v1")

    return app


app = create_app()
