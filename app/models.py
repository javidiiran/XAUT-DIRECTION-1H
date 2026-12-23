from dataclasses import dataclass, field
from typing import Optional

@dataclass
class MarketSnapshot:
    symbol: str
    timestamp_ms: int
    price: Optional[float] = None
    quote_volume: Optional[float] = None
    trade_count: Optional[int] = None
    open_interest: Optional[float] = None
    funding_rate: Optional[float] = None
    bid: Optional[float] = None
    ask: Optional[float] = None
    bid_depth: Optional[float] = None
    ask_depth: Optional[float] = None
    trades: list = field(default_factory=list)
    book_updates: list = field(default_factory=list)
    candles: list = field(default_factory=list)
    source_status: dict = field(default_factory=dict)

@dataclass
class EngineResult:
    engine: str
    symbol: str
    timestamp_ms: int
    status: str
    values: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)
    data_quality: dict = field(default_factory=dict)

@dataclass
class ScanEvent:
    symbol: str
    timestamp_ms: int
    direction: str
    event_class: str
    activity_score: Optional[float]
    flow_score: Optional[float]
    derivatives_context: dict
    persistence_score: Optional[float]
    risk_score: Optional[float]
    target_up_probability: Optional[float] = None
    target_down_probability: Optional[float] = None
    reasons: list = field(default_factory=list)
    evidence: dict = field(default_factory=dict)
