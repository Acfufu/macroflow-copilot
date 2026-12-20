"""FastAPI application factory for MacroFlow Copilot (strictly read-only)."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

import duckdb
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from src.api.deps import ApiRuntime
from src.api.routes import router
from src.reasoning.llm_client import BaseLLMClient
from src.storage.db import MacroFlowDB

_DEFAULT_CORS_ORIGINS = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)


def _resolve_cors_origins(cors_origins: Sequence[str] | None) -> list[str]:
    if cors_origins is not None:
        return [o.strip() for o in cors_origins if o.strip()]
    env_raw = os.getenv("MACROFLOW_CORS_ORIGINS", "").strip()
    if env_raw:
        return [o.strip() for o in env_raw.split(",") if o.strip()]
    return list(_DEFAULT_CORS_ORIGINS)


def create_app(
    db_path: str | Path | None = None,
    *,
    db: MacroFlowDB | None = None,
    llm_client: BaseLLMClient | None = None,
    cors_origins: Sequence[str] | None = None,
) -> FastAPI:
    """Create the strictly read-only FastAPI backend without holding any DuckDB lock."""
    app = FastAPI(
        title="MacroFlow Copilot API",
        version="2.0.0-mvp",
        description=(
            "Strictly read-only macro and institutional flow backend. "
            "Zero order execution, zero technical analysis, short-lived DuckDB sessions."
        ),
    )

    app.state.runtime = ApiRuntime(db_path=db_path, db=db, llm_client=llm_client)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=_resolve_cors_origins(cors_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.exception_handler(ValueError)
    async def _value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(duckdb.IOException)
    async def _duckdb_lock_handler(_request: Request, exc: duckdb.IOException) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": f"DuckDB temporarily locked; please retry: {exc}"},
            headers={"Retry-After": "1"},
        )

    app.include_router(router)
    return app


app = create_app()
