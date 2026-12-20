"""RFC-001: Price Movement Efficiency & Liquidity Friction Engine (efficiency_suite)."""

from src.analytics.efficiency_suite.efficiency_engine import (
    REGIME_DESCRIPTIONS,
    classify_efficiency_regime,
    compute_efficiency_series,
)
from src.analytics.efficiency_suite.journal_tagger import (
    load_trade_journal_csv,
    tag_journal_trades,
)
from src.analytics.efficiency_suite.schemas import (
    CRYPTO_CANONICAL_SYMBOLS,
    CRYPTO_WINDOW_PROFILES,
    EQUITY_WINDOW_PROFILES,
    FORBIDDEN_INDEX_SYMBOLS,
    EfficiencyRegimeLiteral,
    EfficiencyTimeframeLiteral,
    EfficiencyWindowConfig,
    JournalAuditReport,
    MarketEfficiencyMetricRecord,
    OhlcvBar,
    RegimePerformanceSummary,
    TaggedTradeRecord,
    TradeJournalEntry,
    get_default_window_config,
    is_crypto_symbol,
    validate_efficiency_symbol,
)

__all__ = [
    "CRYPTO_CANONICAL_SYMBOLS",
    "CRYPTO_WINDOW_PROFILES",
    "EQUITY_WINDOW_PROFILES",
    "FORBIDDEN_INDEX_SYMBOLS",
    "REGIME_DESCRIPTIONS",
    "EfficiencyRegimeLiteral",
    "EfficiencyTimeframeLiteral",
    "EfficiencyWindowConfig",
    "JournalAuditReport",
    "MarketEfficiencyMetricRecord",
    "OhlcvBar",
    "RegimePerformanceSummary",
    "TaggedTradeRecord",
    "TradeJournalEntry",
    "classify_efficiency_regime",
    "compute_efficiency_series",
    "get_default_window_config",
    "is_crypto_symbol",
    "load_trade_journal_csv",
    "tag_journal_trades",
    "validate_efficiency_symbol",
]
