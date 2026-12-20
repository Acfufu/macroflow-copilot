"""Fail-closed append-only audit logger and canonical response envelope for MCP."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from src.analytics.models import DataFreshnessWarning
from src.storage.db import MacroFlowDB
from src.storage.models import (
    EndpointTypeLiteral,
    McpAuditLogRecord,
    ensure_utc_timestamp,
)


def generate_trace_id() -> str:
    """Generate a unique UTC-stamped trace identifier for an MCP call."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"mcp_{stamp}_{uuid.uuid4().hex[:12]}"


def compute_response_sha256(
    *,
    data: dict[str, Any],
    as_of_timestamp: datetime,
    snapshot_id: str | None = None,
    data_freshness_warnings: Sequence[DataFreshnessWarning] = (),
) -> str:
    """Compute deterministic SHA-256 strictly over the canonical business payload.

    Explicitly excludes ephemeral envelope fields (``trace_id`` and
    ``response_hash``) so repeated calls over identical state yield the same hash.
    """
    canonical_obj = {
        "as_of_timestamp": ensure_utc_timestamp(as_of_timestamp).isoformat(),
        "data": data,
        "data_freshness_warnings": [
            w.model_dump(mode="json") if isinstance(w, DataFreshnessWarning) else w
            for w in data_freshness_warnings
        ],
        "snapshot_id": snapshot_id,
    }
    serialized = json.dumps(
        canonical_obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class McpResponseEnvelope(BaseModel):
    """Unified read-only MCP response envelope with audit provenance."""

    trace_id: str = Field(min_length=1)
    endpoint_type: EndpointTypeLiteral
    endpoint_name: str = Field(min_length=1)
    snapshot_id: str | None = None
    as_of_timestamp: datetime
    data_freshness_warnings: list[DataFreshnessWarning] = Field(default_factory=list)
    response_hash: str = Field(min_length=64, max_length=64)
    read_only: Literal[True] = True
    data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("as_of_timestamp")
    @classmethod
    def _normalize_ts(cls, v: datetime) -> datetime:
        return ensure_utc_timestamp(v)


@dataclass
class AuditScope:
    trace: str
    attempted: bool = False
    written: bool = False


current_scope: ContextVar[AuditScope | None] = ContextVar("mcp_request", default=None)


class McpAuditLogger:
    """Fail-closed audit logger writing every read-only MCP call to DuckDB."""

    def record_and_wrap(
        self,
        db: MacroFlowDB,
        *,
        endpoint_type: EndpointTypeLiteral,
        endpoint_name: str,
        request_args: dict[str, Any],
        data: dict[str, Any],
        as_of_timestamp: datetime,
        snapshot_id: str | None = None,
        data_freshness_warnings: Sequence[DataFreshnessWarning] = (),
    ) -> McpResponseEnvelope:
        """Persist an audit log row on the caller's DB connection and return the envelope.

        Strictly fail-closed: if persisting to ``mcp_audit_logs`` fails, the
        exception propagates and no un-audited response is returned.
        """
        as_of_utc = ensure_utc_timestamp(as_of_timestamp)
        warnings_list = list(data_freshness_warnings)
        scope = current_scope.get()
        trace_id = scope.trace if scope else generate_trace_id()
        if scope:
            if scope.attempted:
                raise RuntimeError("Duplicate audit")
            scope.attempted = True
            request_args = {
                **request_args,
                "status": request_args.get("status", "DEGRADED" if warnings_list else "OK"),
            }
        response_hash = compute_response_sha256(
            data=data,
            as_of_timestamp=as_of_utc,
            snapshot_id=snapshot_id,
            data_freshness_warnings=warnings_list,
        )
        record = McpAuditLogRecord(
            trace_id=trace_id,
            called_at=datetime.now(UTC),
            endpoint_type=endpoint_type,
            endpoint_name=endpoint_name,
            request_args=request_args,
            snapshot_id=snapshot_id,
            response_hash=response_hash,
        )
        db.insert_mcp_audit_log(record)
        if scope:
            scope.written = True

        return McpResponseEnvelope(
            trace_id=trace_id,
            endpoint_type=endpoint_type,
            endpoint_name=endpoint_name,
            snapshot_id=snapshot_id,
            as_of_timestamp=as_of_utc,
            data_freshness_warnings=warnings_list,
            response_hash=response_hash,
            read_only=True,
            data=data,
        )
