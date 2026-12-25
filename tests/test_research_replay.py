import pytest

from research.kraken_weekly_walkforward import (
    aggregate_executions, aggregate_order_events, future_label, beta_corr, metric, is_crypto_contract, select_case_control, daily_top_five_leadup, compare_pre_move_features, classify_market_regime, build_transition_patterns, build_indicator_effect_database, write_pattern_database, top_five_daily_cases, build_full_day_event_timeline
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


def test_select_case_control_retains_all_daily_movers_and_matches_controls():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    start = -12_600_000  # align synthetic bars to Tehran midnight at Unix epoch
    data = {"PF_XBTUSD": _bars([100.0]*400)}
    for row in data["PF_XBTUSD"]:
        row["time"] += start
    # Build six up and six down movers on the same Tehran day. The daily
    # close/open return exceeds the default 15% cohort threshold; quiet controls remain below it.
    for i in range(6):
        up = [100.0]*300
        down = [100.0]*300
        for k in range(1,145):
            up[145+k] = 100.0*(1+(0.16+i*0.01)*k/144)
            down[145+k] = 100.0*(1-(0.16+i*0.01)*k/144)
        data[f"PF_UP{i}"] = _bars(up)
        data[f"PF_DOWN{i}"] = _bars(down)
        for row in data[f"PF_UP{i}"]+data[f"PF_DOWN{i}"]:
            row["time"] += start
    quiet=[100.0]*300
    data["PF_QUIET"]=_bars(quiet)
    for row in data["PF_QUIET"]:
        row["time"] += start
    ups,downs,controls=select_case_control(data,"PF_XBTUSD",start)
    assert len(ups)==6
    assert len(downs)==6
    assert len({x["symbol"] for x in ups})==6
    assert len({x["symbol"] for x in downs})==6
    assert len(top_five_daily_cases(ups))==5
    assert len(top_five_daily_cases(downs))==5
    assert all(x["day_end_ms"]>x["day_start_ms"] for x in ups+downs)
    assert all(abs(x["daily_return_pct"])>=15 for x in ups+downs)
    assert all(abs(x["intraday_threshold_crossing_pct"])>=15 for x in ups+downs)
    assert all("directional_forward_move_12h" not in x for x in ups+downs)
    assert controls


def test_daily_top_five_leadup_summarizes_predecision_stages_only():
    case={"tehran_date":"2026-12-24","symbol":"PF_TEST","event_direction":"up",
          "event_time_ms":12*3600000,"directional_forward_move_12h":0.14}
    replay=[
        {"symbol":"PF_TEST","direction":"up","timestamp_ms":11*3600000,
         "initial_move_stage":"0_2pct","activity_score":0.8,"directional_flow_score":0.9},
        {"symbol":"PF_TEST","direction":"up","timestamp_ms":12*3600000,
         "initial_move_stage":"2_5pct","activity_score":1.0,"directional_flow_score":1.0},
    ]
    rows=daily_top_five_leadup([case],replay)
    early=next(x for x in rows if x["stage"]=="0_2pct")
    assert early["observations"]==1
    assert early["activity_score_median"]==0.8
    assert all(x["observations"]==0 for x in rows if x["stage"]!="0_2pct")


def test_feature_discovery_compares_directional_pre_move_cases_with_controls():
    case={"symbol":"PF_CASE","event_direction":"up","event_time_ms":12*3600000}
    control={"symbol":"PF_CONTROL","matched_case_direction":"up",
             "matched_event_time_ms":12*3600000}
    replay=[
        {"symbol":"PF_CASE","direction":"up","timestamp_ms":11*3600000,
         "initial_move_stage":"0_2pct","activity_score":0.9},
        {"symbol":"PF_CONTROL","direction":"up","timestamp_ms":11*3600000,
         "initial_move_stage":"0_2pct","activity_score":0.3},
    ]
    rows=compare_pre_move_features([case],[control],replay)
    activity=next(x for x in rows if x["direction"]=="up"
                  and x["stage"]=="0_2pct" and x["feature"]=="activity_score")
    assert activity["case_events"]==1
    assert activity["control_events"]==1
    assert abs(activity["median_difference"]-0.6)<1e-12
    assert activity["research_status"]=="insufficient_sample"


def test_market_regime_suppresses_countertrend_daily_top_five():
    bear,ctx=classify_market_regime([-0.04,-0.02,-0.08,-0.01,-0.03],-0.045)
    bull,_=classify_market_regime([0.04,0.02,0.08,0.01,0.03],0.045)
    neutral,_=classify_market_regime([0.04,-0.02,0.01,-0.01],0.005)
    assert bear=="bear" and ctx["breadth_down"]==1.0
    assert bull=="bull"
    assert neutral=="neutral"


def test_transition_pattern_encodes_pre_move_state_change():
    case={"symbol":"PF_CASE","event_direction":"up","event_time_ms":12*3600000,
          "tehran_date":"2026-12-24","market_regime":"bull","daily_return_pct":12.0}
    replay=[
        {"symbol":"PF_CASE","direction":"up","timestamp_ms":1*3600000,
         "activity_score":0.2,"directional_taker_imbalance":0.0,
         "directional_order_pressure":0.0,"relative_volume_1h":1.0,
         "relative_trade_count_1h":1.0,"rush_trade_concentration_score":0.1},
        {"symbol":"PF_CASE","direction":"up","timestamp_ms":9*3600000,
         "activity_score":0.8,"directional_taker_imbalance":0.5,
         "directional_order_pressure":0.4,"relative_volume_1h":3.5,
         "relative_trade_count_1h":3.2,"rush_trade_concentration_score":0.8},
    ]
    rows,summary=build_transition_patterns([case],[],replay)
    p=rows[0]
    assert p["activity_score_transition"]=="normal->surge"
    assert p["directional_taker_imbalance_transition"]=="neutral->aligned"
    assert summary[0]["events"]==1


def test_indicator_effect_database_and_sqlite_pattern_bank(tmp_path):
    discovery=[{
        "direction":"down","stage":"0_2pct","feature":"directional_taker_imbalance",
        "case_events":12,"control_events":12,"case_median":0.55,
        "control_median":0.05,"robust_effect_size":1.2,"candidate_rank":1,
        "research_status":"research_candidate"
    }]
    transitions=[
        {"sample_type":"pump_dump_case","tehran_date":"2026-12-01",
         "symbol":"PF_CASE","direction":"down","market_regime":"bear",
         "directional_taker_imbalance_transition":"neutral->aligned",
         "transition_pattern":"directional_taker_imbalance:neutral>aligned"},
        {"sample_type":"matched_quiet_control","tehran_date":"2026-12-01",
         "symbol":"PF_CTRL","direction":"down","market_regime":"bear",
         "directional_taker_imbalance_transition":"neutral->neutral",
         "transition_pattern":"directional_taker_imbalance:neutral>neutral"},
    ]
    effects,patterns=build_indicator_effect_database(discovery,transitions)
    assert effects[0]["effect_grade"]=="strong_research_candidate"
    aligned=next(x for x in patterns if x["state_transition"]=="neutral->aligned")
    assert aligned["case_rate"]==1.0 and aligned["control_rate"]==0.0
    db_path=tmp_path/"pattern_bank.sqlite"
    counts=write_pattern_database(db_path,[],[],effects,patterns,transitions)
    assert counts["indicator_effects"]==1
    assert counts["state_transition_effects"]==2


def test_full_day_timeline_keeps_pre_threshold_and_post_threshold_bars():
    bars=_bars([100.0,101.0,102.0])
    case={"symbol":"PF_CASE","event_direction":"up","tehran_date":"2026-12-24",
          "day_start_ms":0,"day_end_ms":900000,"first_threshold_crossing_ms":300000,
          "daily_return_pct":12.0,"market_regime":"neutral"}
    replay=[{"symbol":"PF_CASE","direction":"up","timestamp_ms":0,"activity_score":0.2},
            {"symbol":"PF_CASE","direction":"up","timestamp_ms":300000,"activity_score":0.8},
            {"symbol":"PF_CASE","direction":"up","timestamp_ms":600000,"activity_score":0.9}]
    rows=build_full_day_event_timeline([case],replay,{"PF_CASE":bars})
    assert len(rows)==3
    assert [x["event_phase"] for x in rows]==["before_threshold","threshold_bar","after_threshold"]
    assert rows[0]["activity_score"]==0.2
    assert rows[-1]["minutes_from_first_threshold_crossing"]==5.0


def test_top_five_is_only_a_report_view_not_a_research_filter():
    cases=[{"tehran_date":"2026-12-24","event_direction":"up",
            "daily_return_fraction":0.16+i*0.01,"symbol":f"PF_{i}"} for i in range(7)]
    selected=top_five_daily_cases(cases)
    assert len(selected)==5
    assert {x["symbol"] for x in selected}.issubset({x["symbol"] for x in cases})



def test_select_case_control_includes_intraday_15_percent_wicks_even_if_close_reverses():
    start = -12_600_000
    btc = _bars([100.0] * 300)
    spike_highs = [100.0] * 300
    spike_highs[200] = 116.0
    dump_lows = [100.0] * 300
    dump_lows[200] = 84.0
    quiet = _bars([100.0] * 300)
    data = {
        "PF_XBTUSD": btc,
        "PF_SPIKE": _bars([100.0] * 300, highs=spike_highs),
        "PF_DUMP": _bars([100.0] * 300, lows=dump_lows),
        "PF_QUIET": quiet,
    }
    for rows in data.values():
        for row in rows:
            row["time"] += start

    ups, downs, _controls = select_case_control(data, "PF_XBTUSD", start)
    assert any(row["symbol"] == "PF_SPIKE" for row in ups)
    assert any(row["symbol"] == "PF_DUMP" for row in downs)
    spike = next(row for row in ups if row["symbol"] == "PF_SPIKE")
    dump = next(row for row in downs if row["symbol"] == "PF_DUMP")
    assert spike["daily_close_return_pct"] == 0.0
    assert dump["daily_close_return_pct"] == 0.0
    assert spike["intraday_threshold_crossing_pct"] >= 15.0
    assert dump["intraday_threshold_crossing_pct"] <= -15.0



def test_replay_index_returns_only_requested_symbol_direction_and_time_window():
    from research.kraken_weekly_walkforward import _build_replay_index, _replay_window
    replay=[
        {"symbol":"PF_A","direction":"up","timestamp_ms":100},
        {"symbol":"PF_A","direction":"up","timestamp_ms":200},
        {"symbol":"PF_A","direction":"down","timestamp_ms":150},
        {"symbol":"PF_B","direction":"up","timestamp_ms":175},
    ]
    index=_build_replay_index(replay)
    rows=_replay_window(index,"PF_A","up",100,200)
    assert [x["timestamp_ms"] for x in rows]==[100]
    assert _replay_window(index,"PF_MISSING","up",0,300)==[]


def test_feature_ranking_skips_unestimable_effect_without_crashing():
    cases=[]
    controls=[]
    replay=[]
    for i in range(5):
        ts=12*3600000
        cases.append({"symbol":f"PF_CASE{i}","event_direction":"up","event_time_ms":ts})
        controls.append({"symbol":f"PF_CTRL{i}","matched_case_direction":"up",
                         "matched_event_time_ms":ts})
        replay.append({"symbol":f"PF_CASE{i}","direction":"up","timestamp_ms":ts-300000,
                       "initial_move_stage":"0_2pct","activity_score":0.5})
        replay.append({"symbol":f"PF_CTRL{i}","direction":"up","timestamp_ms":ts-300000,
                       "initial_move_stage":"0_2pct","activity_score":0.5})
    rows=compare_pre_move_features(cases,controls,replay)
    activity=next(x for x in rows if x["direction"]=="up" and x["stage"]=="0_2pct"
                  and x["feature"]=="activity_score")
    assert activity["research_status"]=="exploratory_small_sample"
    assert activity["robust_effect_size"] is None
    assert activity["candidate_rank"] is None


def test_pre_event_collection_window_excludes_threshold_and_future_candles():
    from research.kraken_weekly_walkforward import _pre_event_window
    event=40*3600000
    window=_pre_event_window({"event_time_ms":event},fetch_start=event-20*3600000)
    assert window["start_ms"]==event-12*3600000
    assert window["end_ms"]==event
    assert window["end_ms"]-window["start_ms"]==12*3600000


def test_research_checkpoint_round_trip_and_window_signature(tmp_path):
    from research.kraken_weekly_walkforward import (
        _checkpoint_save, _checkpoint_load, _checkpoint_file, _windows_signature
    )
    path=_checkpoint_file(tmp_path,"PF_TEST")
    payload={"symbol":"PF_TEST","candles":[{"time":1,"close":2.0}]}
    _checkpoint_save(path,payload)
    assert _checkpoint_load(path)==payload
    windows=[{"start_ms":100,"end_ms":200},{"start_ms":300,"end_ms":400}]
    assert _windows_signature(windows)==_windows_signature(list(reversed(windows)))
    assert _windows_signature(windows)!=_windows_signature([{"start_ms":100,"end_ms":201}])


def test_rolling_beta_correlation_matches_reference_window():
    from research.kraken_weekly_walkforward import beta_corr, rolling_beta_corr
    asset={i:0.001*((i%11)-5)+0.00003*i for i in range(1,260)}
    btc={i:0.0007*((i%7)-3)+0.00001*i for i in range(1,260)}
    rolling=rolling_beta_corr(asset,btc)
    for ts in (24,80,144,145,200,259):
        expected=beta_corr(asset,btc,ts)
        actual=rolling[ts]
        assert expected[0] == pytest.approx(actual[0],abs=1e-8)
        assert expected[1] == pytest.approx(actual[1],abs=1e-8)
