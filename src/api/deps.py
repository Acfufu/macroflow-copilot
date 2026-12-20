"""Dependency container and Windows-safe short-lived DuckDB session manager.

Concurrency invariant:
- All DuckDB access inside the API process is serialized via a process-wide
  ``threading.RLock()`` so parallel dashboard fetches never collide on Windows.
- Every real connection uses the unified default ``MacroFlowDB(db_path)`` config
  (never mixing ``read_only=True`` and ``read_only=False`` in one process) and
  is immediately closed in ``finally`` so external schedulers or the MCP server
  are never blocked by a persistent file lock.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb
from fastapi import Request

from src.config.settings import Settings
from src.mcp_server.audit_logger import McpResponseEnvelope
from src.mcp_server.server import MacroFlowReadOnlyService
from src.reasoning.llm_client import BaseLLMClient, LLMConfig, create_llm_client
from src.storage.db import MacroFlowDB

_PROCESS_DB_LOCK = threading.RLock()
_MAX_DEBATE_CACHE_ENTRIES = 16


class ApiRuntime:
    """Process runtime backing FastAPI routes (strictly read-only business state)."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        db: MacroFlowDB | None = None,
        llm_client: BaseLLMClient | None = None,
        lock_retry_attempts: int = 5,
        lock_retry_base_s: float = 0.05,
        max_debate_cache_entries: int = _MAX_DEBATE_CACHE_ENTRIES,
    ) -> None:
        settings = Settings()
        self.db_path = Path(db_path) if db_path is not None else settings.db_path
        self._injected_db = db
        self._injected_llm_client = llm_client
        self._lock_retry_attempts = lock_retry_attempts
        self._lock_retry_base_s = lock_retry_base_s
        self._db_lock = _PROCESS_DB_LOCK
        self._cache_lock = threading.Lock()
        self._max_debate_cache_entries = max_debate_cache_entries
        self._debate_cache: OrderedDict[tuple[str, str], tuple[Any, str | None]] = OrderedDict()

    @contextmanager
    def open_request_db(self) -> Iterator[MacroFlowDB]:
        """Acquire process lock and yield one short-lived DuckDB connection."""
        with self._db_lock:
            if self._injected_db is not None:
                yield self._injected_db
                return

            db: MacroFlowDB | None = None
            last_exc: Exception | None = None
            for attempt in range(self._lock_retry_attempts):
                try:
                    db = MacroFlowDB(self.db_path)
                    break
                except duckdb.IOException as exc:
                    last_exc = exc
                    if attempt + 1 >= self._lock_retry_attempts:
                        raise
                    time.sleep(self._lock_retry_base_s * (2**attempt))

            if db is None:
                raise RuntimeError(f"Failed to open DuckDB at {self.db_path}: {last_exc}")

            try:
                tables = db.list_tables()
                if "facts_snapshots" not in tables or "mcp_audit_logs" not in tables:
                    db.init_schema()
                yield db
            finally:
                db.close()

    def run_audited_service(
        self,
        fn: Callable[[MacroFlowReadOnlyService], McpResponseEnvelope],
    ) -> McpResponseEnvelope:
        """Execute one audited read-only service call on a lock-protected short-lived DB."""
        with self.open_request_db() as db:
            service = MacroFlowReadOnlyService(db_path=self.db_path, db=db)
            return fn(service)

    def resolve_llm_client(self, provider: str) -> BaseLLMClient:
        """Return injected test client or construct the requested LLM provider client."""
        if self._injected_llm_client is not None:
            return self._injected_llm_client

        settings = Settings()
        if provider == "mock":
            return create_llm_client(LLMConfig(provider="mock"))
        api_key = settings.llm_api_key or (
            settings.gemini_api_key if provider == "gemini" else settings.openai_api_key
        )
        return create_llm_client(
            LLMConfig(
                provider=provider,  # type: ignore[arg-type]
                model=settings.llm_model,
                api_key=api_key,
                base_url=settings.llm_base_url,
                temperature=settings.llm_temperature,
                timeout_s=settings.llm_timeout_s,
            )
        )

    def get_cached_debate(
        self,
        snapshot_id: str,
        provider: str,
    ) -> tuple[Any, str | None] | None:
        key = (snapshot_id, provider)
        with self._cache_lock:
            entry = self._debate_cache.get(key)
            if entry is None:
                return None
            self._debate_cache.move_to_end(key)
            return entry

    def put_cached_debate(
        self,
        snapshot_id: str,
        provider: str,
        report: Any,
        markdown: str | None,
    ) -> None:
        key = (snapshot_id, provider)
        with self._cache_lock:
            self._debate_cache[key] = (report, markdown)
            self._debate_cache.move_to_end(key)
            while len(self._debate_cache) > self._max_debate_cache_entries:
                self._debate_cache.popitem(last=False)


def get_runtime(request: Request) -> ApiRuntime:
    """FastAPI dependency returning the app-scoped ``ApiRuntime``."""
    return request.app.state.runtime  # type: ignore[no-any-return]
