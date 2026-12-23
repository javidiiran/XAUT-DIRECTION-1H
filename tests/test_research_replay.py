from research.kraken_weekly_walkforward import (
    aggregate_executions, aggregate_order_events, future_label, beta_corr, metric, is_crypto_contract
)


def _bars(prices, highs=None, lows=None):
    rows=[]
    for i, price in enumerate(prices):
        rows.append({
            "time": i * 300000, "open": price, "close": price,
            "high": (highs[i] if highs else price),
            "low": (lows[i] if lows else price), "volume": 100.0,
        })
    return rows


def test_future_label_records_first_target_touch_and_lead_time():
    prices=[100.0]*6+[111.0]+[111.0]*6
    rows=_bars(prices)
    hit, ambiguous, minutes=future_label(rows,0,1,12)
    assert hit is True
    assert ambiguous is False
    assert minutes == 30


def test_future_label_excludes_same_bar_two_sided_touch():
    prices=[100.0]*14
    highs=[100.0]*14
    lows=[100.0]*14
    highs[3]=111.0
    lows[3]=89.0
    rows=_bars(prices,highs,lows)
    hit, ambiguous, minutes=future_label(rows,0,1,12)
    assert hit is None
    assert ambiguous is True
    assert minutes is None


def test_execution_aggregation_uses_taker_direction_and_notional():
    bins=aggregate_executions([
        (300001,"buy",2.0,100.0),
        (300002,"sell",1.0,100.0),
    ])
    item=bins[300000]
    assert item["buy"] == 200.0
    assert item["sell"] == 100.0
    assert item["count"] == 2
    assert abs(item["imbalance"] - (1/3)) < 1e-12


def test_beta_correlation_requires_aligned_returns():
    asset={i:0.002*i for i in range(1,40)}
    btc={i:0.001*i for i in range(1,40)}
    beta,corr=beta_corr(asset,btc,39)
    assert abs(beta-2.0)<1e-8
    assert abs(corr-1.0)<1e-8


def test_metrics_report_false_alerts_and_lead_time():
    rows=[
        {"hit_12h":True,"minutes_to_hit_12h":35,"signal":True},
        {"hit_12h":False,"minutes_to_hit_12h":None,"signal":True},
        {"hit_12h":False,"minutes_to_hit_12h":None,"signal":False},
    ]
    result=metric(rows,"signal","hit_12h")
    assert result["tp"] == 1 and result["fp"] == 1
    assert result["mean_minutes_to_target"] == 35


def test_crypto_universe_excludes_tradfi_futures():
    assert is_crypto_contract({"symbol":"PF_XBTUSD","tradeable":True,"tradfi":False})
    assert not is_crypto_contract({"symbol":"PF_AAPLXUSD","tradeable":True,"tradfi":True})
    assert not is_crypto_contract({"symbol":"PF_WTIOILUSD","tradeable":True,"tradfi":True})
    assert not is_crypto_contract({"symbol":"PF_XBTUSD","tradeable":False,"tradfi":False})



def test_future_label_rejects_gapped_forward_candles():
    rows=_bars([100.0]*14)
    rows[5]["time"] += 300000
    hit, ambiguous, minutes=future_label(rows,0,1,12)
    assert hit is None
    assert ambiguous is False
    assert minutes is None



def test_order_event_aggregation_distinguishes_placements_and_cancellations():
    bins = aggregate_order_events([
        (300001, "place", "buy", 2.0, 100.0),
        (300002, "place", "sell", 1.0, 100.0),
        (300003, "cancel", "sell", 1.0, 100.0),
    ])
    item = bins[300000]
    assert item["place_count"] == 2
    assert item["cancel_count"] == 1
    assert item["signed_order_pressure"] > 0
