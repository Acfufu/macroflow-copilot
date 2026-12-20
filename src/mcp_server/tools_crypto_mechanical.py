"""Thin read-only adapters. Never import sync or source clients here."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from src.analytics.crypto_mechanical.aggregator import snapshot
from src.analytics.models import DataFreshnessWarning
from src.mcp_server.audit_logger import McpResponseEnvelope
from src.storage.db import publication_guard
from src.storage.models import ensure_utc_timestamp

if TYPE_CHECKING:
    from .server import MacroFlowReadOnlyService

SNAP = "get_btc_mechanical_snapshot"
MAP = "get_btc_liquidation_fragility_map"


def execute_crypto(
    service: MacroFlowReadOnlyService, name: str, as_of_ts: str | None = None
) -> McpResponseEnvelope:
    now = datetime.now(UTC)
    cutoff = (
        min(ensure_utc_timestamp(datetime.fromisoformat(as_of_ts)), now)
        if as_of_ts is not None
        else now
    )
    with service._open_request_db() as db:
        with publication_guard:
            db.check_publication_quarantine()
            db.conn.execute("BEGIN TRANSACTION READ ONLY")
            try:
                if not {"raw_series", "crypto_venue_metrics", "crypto_etf_daily_flows"}.issubset(
                    db.list_tables()
                ):
                    raise ToolError("CRYPTO_NOT_MIGRATED")
                result = snapshot(db, cutoff)
                db.conn.execute("COMMIT")
            except Exception:
                db.conn.execute("ROLLBACK")
                raise
        data = result.model_dump(mode="json")
        if name == MAP:
            data = {
                k: data[k]
                for k in (
                    "as_of_timestamp",
                    "degraded_components",
                    "data_coverage",
                    "liquidation",
                    "lfi",
                )
            }
            data["available"] = result.liquidation.down_usd is not None
        warnings = [
            DataFreshnessWarning(code="CRYPTO_DEGRADED", severity="DEGRADED", message=code)
            for code in result.degraded_components
        ]
        return service.audit_logger.record_and_wrap(
            db,
            endpoint_type="TOOL",
            endpoint_name=name,
            request_args={"cutoff": cutoff.isoformat()},
            data=data,
            as_of_timestamp=cutoff,
            data_freshness_warnings=warnings,
        )


def register_crypto_tools(
    mcp: MCPServer, service: MacroFlowReadOnlyService, annotations: ToolAnnotations
) -> None:
    @mcp.tool(name=SNAP, annotations=annotations)
    def get_btc_mechanical_snapshot(as_of_ts: str | None = None) -> dict[str, Any]:
        """BTC derivatives, ETF and native ETH/BTC facts at an aware ISO timestamp."""
        return service.get_btc_mechanical_snapshot(as_of_ts).model_dump(mode="json")

    @mcp.tool(name=MAP, annotations=annotations)
    def get_btc_liquidation_fragility_map() -> dict[str, Any]:
        """Latest synthetic symmetric BTC liquidation scenarios and depth coverage."""
        return service.get_btc_liquidation_fragility_map().model_dump(mode="json")
