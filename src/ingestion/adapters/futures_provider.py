"""Abstract futures quote provider + deterministic mock + reserved commercial stubs.

Broker-free architecture: zero IBKR / ib_async / TWS dependencies.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from src.ingestion.base import ProviderNotConfiguredError


class FuturesQuote(BaseModel):
    """Normalized futures quote for cross-currency basis and macro receptor pricing."""

    symbol: str
    contract_month: str
    price: float
    as_of_timestamp: datetime
    currency: str = "USD"
    source: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class FuturesQuoteProvider(ABC):
    """Abstract interface for futures quote providers."""

    @abstractmethod
    def get_sofr_3m_quote(self, contract_month: str = "FRONT") -> FuturesQuote:
        """Return CME 3M SOFR futures price."""

    @abstractmethod
    def get_estr_3m_quote(self, contract_month: str = "FRONT") -> FuturesQuote:
        """Return 3M €STR futures price."""

    @abstractmethod
    def get_eurusd_futures_pair(
        self,
        near_contract: str = "NEAR",
        far_contract: str = "FAR",
    ) -> tuple[FuturesQuote, FuturesQuote]:
        """Return near and far EUR/USD futures quotes."""

    @abstractmethod
    def get_quote(self, symbol: str, contract_month: str = "FRONT") -> FuturesQuote:
        """Return quote for any registered futures symbol."""


class MockFuturesProvider(FuturesQuoteProvider):
    """Deterministic offline provider seeded with the ClarusFT golden basis fixture."""

    def __init__(self, as_of_timestamp: datetime | None = None) -> None:
        self.as_of_timestamp = as_of_timestamp or datetime(2025, 1, 15, 21, 0, tzinfo=UTC)
        self._quotes: dict[tuple[str, str], FuturesQuote] = {
            ("SR3", "FRONT"): FuturesQuote(
                symbol="SR3",
                contract_month="FRONT",
                price=95.74,
                as_of_timestamp=self.as_of_timestamp,
                currency="USD",
                source="MOCK",
                metadata={"days": 91, "description": "CME 3M SOFR Futures (ClarusFT fixture)"},
            ),
            ("ESTR3M", "FRONT"): FuturesQuote(
                symbol="ESTR3M",
                contract_month="FRONT",
                price=97.71,
                as_of_timestamp=self.as_of_timestamp,
                currency="EUR",
                source="MOCK",
                metadata={"days": 91, "description": "3M ESTR Futures (ClarusFT fixture)"},
            ),
            ("6E", "NEAR"): FuturesQuote(
                symbol="6E",
                contract_month="NEAR",
                price=1.03525,
                as_of_timestamp=self.as_of_timestamp,
                currency="USD",
                source="MOCK",
                metadata={"days": 91, "pair": "EURUSD"},
            ),
            ("6E", "FAR"): FuturesQuote(
                symbol="6E",
                contract_month="FAR",
                price=1.040425,
                as_of_timestamp=self.as_of_timestamp,
                currency="USD",
                source="MOCK",
                metadata={"days": 91, "pair": "EURUSD"},
            ),
        }

    def get_sofr_3m_quote(self, contract_month: str = "FRONT") -> FuturesQuote:
        return self.get_quote("SR3", contract_month)

    def get_estr_3m_quote(self, contract_month: str = "FRONT") -> FuturesQuote:
        return self.get_quote("ESTR3M", contract_month)

    def get_eurusd_futures_pair(
        self,
        near_contract: str = "NEAR",
        far_contract: str = "FAR",
    ) -> tuple[FuturesQuote, FuturesQuote]:
        return self.get_quote("6E", near_contract), self.get_quote("6E", far_contract)

    def get_quote(self, symbol: str, contract_month: str = "FRONT") -> FuturesQuote:
        key = (symbol.upper(), contract_month.upper())
        if key not in self._quotes:
            raise KeyError(f"Mock quote not found for {key}")
        return self._quotes[key]


class CMESettlementProvider(FuturesQuoteProvider):
    """Reserved adapter for CME end-of-day settlement files (not yet configured)."""

    def _raise_unconfigured(self) -> None:
        raise ProviderNotConfiguredError(
            "CMESettlementProvider is reserved and not configured in Phase 1. "
            "Use MockFuturesProvider for offline/development workflows."
        )

    def get_sofr_3m_quote(self, contract_month: str = "FRONT") -> FuturesQuote:
        self._raise_unconfigured()
        raise AssertionError("unreachable")

    def get_estr_3m_quote(self, contract_month: str = "FRONT") -> FuturesQuote:
        self._raise_unconfigured()
        raise AssertionError("unreachable")

    def get_eurusd_futures_pair(
        self,
        near_contract: str = "NEAR",
        far_contract: str = "FAR",
    ) -> tuple[FuturesQuote, FuturesQuote]:
        self._raise_unconfigured()
        raise AssertionError("unreachable")

    def get_quote(self, symbol: str, contract_month: str = "FRONT") -> FuturesQuote:
        self._raise_unconfigured()
        raise AssertionError("unreachable")


class DatabentoProvider(FuturesQuoteProvider):
    """Reserved adapter for Databento futures API (requires DATABENTO_API_KEY)."""

    def __init__(self, api_key: str | None = None) -> None:
        self.api_key = api_key

    def _raise_unconfigured(self) -> None:
        raise ProviderNotConfiguredError(
            "DatabentoProvider is reserved and not enabled in Phase 1. "
            "Provide DATABENTO_API_KEY when enabling commercial futures feeds."
        )

    def get_sofr_3m_quote(self, contract_month: str = "FRONT") -> FuturesQuote:
        self._raise_unconfigured()
        raise AssertionError("unreachable")

    def get_estr_3m_quote(self, contract_month: str = "FRONT") -> FuturesQuote:
        self._raise_unconfigured()
        raise AssertionError("unreachable")

    def get_eurusd_futures_pair(
        self,
        near_contract: str = "NEAR",
        far_contract: str = "FAR",
    ) -> tuple[FuturesQuote, FuturesQuote]:
        self._raise_unconfigured()
        raise AssertionError("unreachable")

    def get_quote(self, symbol: str, contract_month: str = "FRONT") -> FuturesQuote:
        self._raise_unconfigured()
        raise AssertionError("unreachable")
