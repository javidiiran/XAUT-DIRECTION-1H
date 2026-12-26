"""Engine 6: market-wide continuation ranking with transparent, non-probabilistic evidence."""
from math import log2, tanh
from app.models import EngineResult, ScanEvent


class RiskClassificationEngine:
    def __init__(self, max_spread_fraction=0.01, min_depth_quote=10000,
                 low_volume_percentile=0.10, min_candidate_score=42.0):
        self.max_spread_fraction = float(max_spread_fraction)
        self.min_depth_quote = float(min_depth_quote)
        self.low_volume_percentile = float(low_volume_percentile)
        self.min_candidate_score = float(min_candidate_score)

    def evaluate(self, snapshot):
        spread = None
        if snapshot.bid and snapshot.ask and snapshot.bid > 0 and snapshot.ask >= snapshot.bid:
            spread = (snapshot.ask - snapshot.bid) / ((snapshot.ask + snapshot.bid) / 2)
        depth = min(snapshot.bid_depth, snapshot.ask_depth) if snapshot.bid_depth is not None and snapshot.ask_depth is not None else None
        q = snapshot.source_status or {}
        flags = []
        if spread is None: flags.append("spread_missing")
        elif spread > self.max_spread_fraction: flags.append("spread_too_wide")
        if depth is None: flags.append("l2_depth_missing")
        elif depth < self.min_depth_quote: flags.append("thin_l2_depth")
        if q.get("trades") != "ok": flags.append("trade_stream_not_ready")
        if q.get("orderbook") != "stream_ok_checksum_valid": flags.append("l2_book_not_checksum_valid")
        if q.get("stream_status") != "connected": flags.append("stream_not_connected")
        stale = q.get("ticker_age_seconds")
        if isinstance(stale, (int, float)) and stale > 30: flags.append("stale_ticker")
        percentile = q.get("quote_volume_percentile")
        low_volume = percentile is not None and percentile <= self.low_volume_percentile
        if low_volume: flags.append("low_universe_quote_volume")
        score = min(100, 30 * (spread is None or spread > self.max_spread_fraction)
                    + 25 * (depth is None or depth < self.min_depth_quote)
                    + 25 * (q.get("trades") != "ok")
                    + 20 * (q.get("stream_status") != "connected")
                    + 10 * low_volume)
        hard_blocks = {"spread_too_wide", "thin_l2_depth", "trade_stream_not_ready", "stream_not_connected", "stale_ticker"}
        gate = "blocked" if any(flag in hard_blocks for flag in flags) else "degraded" if flags else "usable"
        return EngineResult("risk", snapshot.symbol, snapshot.timestamp_ms,
            "blocked" if gate == "blocked" else "partial" if flags else "ready",
            {"spread_fraction": spread, "minimum_side_depth_quote": depth,
             "quote_volume_24h": snapshot.quote_volume, "quote_volume_percentile": percentile,
             "descriptive_risk_index": int(score), "risk_flags": flags,
             "data_quality_gate": gate, "classification": "pending_evidence",
             "btc_context": q.get("btc_context", {})},
            ["Risk thresholds are initial heuristics; the index is not a probability."])

    @staticmethod
    def _clamp(value, low=0.0, high=1.0):
        return max(low, min(high, float(value)))

    @classmethod
    def _activity_family(cls, values, btc_context=None):
        # All volume/trade-count/rush measures are one correlated participation family.
        ratios = [values.get(k) for k in (
            "relative_volume", "relative_trade_count", "acceleration_ratio",
            "relative_volume_30s", "relative_trade_count_30s",
            "relative_volume_30s_7h", "relative_trade_count_30s_7h")]
        ratios = [float(x) for x in ratios if isinstance(x, (int, float)) and x > 0]
        ratio_score = None
        if ratios:
            strength = sorted(ratios)[len(ratios) // 2]
            ratio_score = tanh(max(0.0, log2(max(1.0, strength))) / 3.0)
        robust_z = [values.get(k) for k in (
            "volume_robust_z_30s", "trade_count_robust_z_30s",
            "volume_robust_z_30s_7h", "trade_count_robust_z_30s_7h")]
        robust_z = [float(x) for x in robust_z if isinstance(x, (int, float))]
        z_score = tanh(max(0.0, max(robust_z)) / 10.0) if robust_z else None
        rush_share = values.get("rush_trade_share_1m")
        rush_notional_share = values.get("rush_trade_notional_share_1m")
        rush_components = []
        if isinstance(rush_share, (int, float)):
            rush_components.append(cls._clamp(float(rush_share) / 0.30))
        if isinstance(rush_notional_share, (int, float)):
            rush_components.append(cls._clamp(float(rush_notional_share) / 0.50))
        rush_score = max(rush_components) if rush_components else None
        components = [x for x in (ratio_score, z_score, rush_score) if x is not None]
        if not components:
            return None
        # Median of sub-signals avoids counting multiple correlated volume measures as votes.
        own_score = sorted(components)[len(components) // 2]
        btc_volume = (btc_context or {}).get("btc_relative_volume_1m")
        own_volume = values.get("relative_volume")
        if isinstance(btc_volume, (int, float)) and btc_volume > 1 and isinstance(own_volume, (int, float)):
            # Discount market-wide participation shared with BTC; retain coin-specific excess.
            relative = float(own_volume) / float(btc_volume)
            relative_score = tanh(max(0.0, log2(max(1.0, relative))) / 3.0)
            return 0.80 * own_score + 0.20 * relative_score
        return own_score

    @classmethod
    def _extreme_participation(cls, values):
        """Require a genuinely unusual participation burst, not a mild drift."""
        ratios = [values.get(k) for k in (
            "relative_volume", "relative_trade_count", "relative_volume_30s",
            "relative_trade_count_30s", "relative_volume_30s_7h",
            "relative_trade_count_30s_7h")]
        ratios = [float(x) for x in ratios if isinstance(x, (int, float)) and x > 0]
        robust = [values.get(k) for k in (
            "volume_robust_z_30s", "trade_count_robust_z_30s",
            "volume_robust_z_30s_7h", "trade_count_robust_z_30s_7h")]
        robust = [float(x) for x in robust if isinstance(x, (int, float))]
        rush = values.get("rush_trade_share_1m")
        rush_notional = values.get("rush_trade_notional_share_1m")
        strongest_ratio = max(ratios) if ratios else None
        strongest_z = max(robust) if robust else None
        # Extreme if a participation measure is >=2.5x its own baseline,
        # or >=1.8x with a robust >=3 MAD-standardized shock.
        extreme = bool(
            (strongest_ratio is not None and strongest_ratio >= 2.5)
            or (strongest_ratio is not None and strongest_ratio >= 1.8
                and strongest_z is not None and strongest_z >= 3.0)
            or ((isinstance(rush, (int, float)) and rush >= 0.15
                 or isinstance(rush_notional, (int, float)) and rush_notional >= 0.35)
                and strongest_ratio is not None and strongest_ratio >= 2.0)
        )
        return extreme, {"strongest_relative_activity": strongest_ratio,
                         "strongest_robust_z": strongest_z,
                         "rush_trade_share_1m": rush,
                         "rush_trade_notional_share_1m": rush_notional}

    @classmethod
    def _flow_family(cls, values, direction):
        # Directional flow weights reflect the archived study: CVD 30%,
        # buy/sell notional ratio 25%, taker notional imbalance 25%,
        # checksum-valid OFI 15%, liquidation flow 5%.
        components = []
        buy_qty, sell_qty = values.get("aggressive_buy_qty"), values.get("aggressive_sell_qty")
        if all(isinstance(x, (int, float)) and x >= 0 for x in (buy_qty, sell_qty)):
            total_qty = float(buy_qty) + float(sell_qty)
            if total_qty > 0:
                cvd_aligned = direction * (float(buy_qty) - float(sell_qty)) / total_qty
                components.append((cls._clamp((cvd_aligned + 0.10) / 0.70), 0.30))
        buy_notional, sell_notional = values.get("buy_notional"), values.get("sell_notional")
        if all(isinstance(x, (int, float)) and x >= 0 for x in (buy_notional, sell_notional)):
            aligned_buy = float(buy_notional) if direction > 0 else float(sell_notional)
            aligned_sell = float(sell_notional) if direction > 0 else float(buy_notional)
            if aligned_buy + aligned_sell > 0:
                ratio = aligned_buy / max(aligned_sell, 1e-12)
                ratio_score = cls._clamp((log2(max(ratio, 1e-12)) + 0.25) / 1.75)
                components.append((ratio_score, 0.25))
        imbalance = values.get("notional_imbalance")
        if isinstance(imbalance, (int, float)):
            aligned = float(imbalance) * direction
            components.append((cls._clamp((aligned + 0.10) / 0.70), 0.25))
        ofi = values.get("ofi")
        if isinstance(ofi, (int, float)):
            components.append((1.0 if float(ofi) * direction > 0 else 0.0, 0.15))
        liq_buy, liq_sell = values.get("liquidation_buy_notional"), values.get("liquidation_sell_notional")
        if all(isinstance(x, (int, float)) and x >= 0 for x in (liq_buy, liq_sell)):
            liq_total = float(liq_buy) + float(liq_sell)
            traded_total = (float(buy_notional) + float(sell_notional)
                            if isinstance(buy_notional, (int, float))
                            and isinstance(sell_notional, (int, float)) else 0.0)
            if liq_total > 0 and traded_total > 0 and liq_total / traded_total >= 0.05:
                aligned_liq = float(liq_buy) if direction > 0 else float(liq_sell)
                liq_score = cls._clamp((aligned_liq / liq_total + 0.10) / 0.70)
                components.append((liq_score, 0.05))
        if not components:
            return None
        return sum(score * weight for score, weight in components) / sum(
            weight for _, weight in components
        )

    @classmethod
    def _directional_flow_confirmations(cls, values, direction):
        """Count independent families, not correlated fields from the same trade stream."""
        trade_votes = []
        buy_qty, sell_qty = values.get("aggressive_buy_qty"), values.get("aggressive_sell_qty")
        if all(isinstance(x, (int, float)) and x >= 0 for x in (buy_qty, sell_qty)):
            total = float(buy_qty) + float(sell_qty)
            if total > 0:
                aligned_cvd = direction * (float(buy_qty) - float(sell_qty)) / total
                trade_votes.append(aligned_cvd >= 0.20)
        buy_notional, sell_notional = values.get("buy_notional"), values.get("sell_notional")
        if all(isinstance(x, (int, float)) and x >= 0 for x in (buy_notional, sell_notional)):
            aligned_buy = float(buy_notional) if direction > 0 else float(sell_notional)
            aligned_sell = float(sell_notional) if direction > 0 else float(buy_notional)
            total = aligned_buy + aligned_sell
            if total > 0:
                trade_votes.append(aligned_buy / total >= 0.60)
        imbalance = values.get("notional_imbalance")
        if isinstance(imbalance, (int, float)):
            trade_votes.append(float(imbalance) * direction >= 0.20)

        confirmations = {}
        if trade_votes:
            # CVD, buy/sell notional and notional imbalance are all derived from
            # the same taker-trade stream. They form one majority-vote family.
            confirmations["taker_trade_flow"] = (
                sum(trade_votes) > len(trade_votes) / 2
            )

        # OFI is a separate L2 family and is emitted only after checksum-valid
        # incremental book updates. It is optional because historical coverage is sparse.
        ofi = values.get("ofi")
        if isinstance(ofi, (int, float)):
            confirmations["checksum_valid_ofi"] = float(ofi) * direction > 0
        return sum(confirmations.values()), confirmations

    @classmethod
    def _toxicity_context(cls, values):
        # VPIN is direction-neutral jump/toxicity context, never a long/short vote.
        z = values.get("vpin_robust_z")
        if not isinstance(z, (int, float)):
            return None
        return tanh(max(0.0, float(z)) / 4.0)

    @classmethod
    def _btc_family(cls, context, direction):
        """Direction-relative BTC transmission score; neutral when dependency is unknown."""
        if not isinstance(context, dict) or not context.get("available"):
            return None, {"status": "unavailable"}
        beta = context.get("btc_beta_12h")
        corr = context.get("btc_correlation_12h")
        btc_return = context.get("btc_return_1h")
        trend_score = context.get("btc_trend_score")
        if isinstance(beta, (int, float)) and isinstance(corr, (int, float)) and isinstance(btc_return, (int, float)):
            expected = float(beta) * float(btc_return)
            directional = float(direction) * expected
            # Published NARDL evidence finds short-run BTC downside shocks can
            # transmit more strongly to altcoins than equal-sized upside shocks.
            downside_multiplier = 1.25 if expected < 0 else 1.0
            raw = cls._clamp(0.5 + directional * downside_multiplier / 0.03, 0.0, 1.0)
            dependency = cls._clamp(abs(float(corr)))
            score = 0.5 + (raw - 0.5) * dependency
            basis = "rolling_beta_correlation_and_btc_1h_return"
        elif isinstance(trend_score, (int, float)):
            score = cls._clamp(0.5 + 0.35 * float(direction) * float(trend_score))
            dependency = 0.35
            expected = None
            basis = "btc_multi_horizon_trend_fallback"
        else:
            return None, {"status": "insufficient_btc_history"}
        residual = context.get("relative_strength_residual_1h")
        relative_strength = (
            cls._clamp(0.5 + float(direction) * float(residual) / 0.04)
            if isinstance(residual, (int, float)) else None
        )
        # Blend relative strength only as a secondary coin-specific adjustment.
        components = [(score, 0.70)]
        if relative_strength is not None:
            components.append((relative_strength, 0.15))
        btc_flow = context.get("btc_taker_notional_imbalance")
        if isinstance(btc_flow, (int, float)):
            flow_score = cls._clamp(0.5 + float(direction) * float(btc_flow) / 1.5)
            components.append((flow_score, 0.15))
        score = sum(value * weight for value, weight in components) / sum(weight for _, weight in components)
        return score, {
            "status": "available", "score": round(score, 4),
            "btc_trend": context.get("btc_trend"),
            "btc_return_15m": context.get("btc_return_15m"),
            "btc_return_1h": btc_return, "btc_return_4h": context.get("btc_return_4h"),
            "btc_return_12h": context.get("btc_return_12h"),
            "btc_beta_12h": beta, "btc_correlation_12h": corr,
            "btc_expected_asset_component_1h": expected,
            "btc_downside_asymmetry_multiplier": downside_multiplier if isinstance(beta, (int, float)) and isinstance(corr, (int, float)) and isinstance(btc_return, (int, float)) else None,
            "relative_strength_residual_1h": residual,
            "btc_taker_notional_imbalance": context.get("btc_taker_notional_imbalance"),
            "btc_relative_volume_1m": context.get("btc_relative_volume_1m"),
            "dependency_strength": round(dependency, 4), "basis": basis,
            "hard_veto": False,
        }

    @classmethod
    def _derivatives_family(cls, values, direction):
        # Multi-window OI changes are correlated: combine as one family by median.
        changes = [values.get(k) for k in (
            "open_interest_change_5m", "open_interest_change_15m",
            "open_interest_change_1h", "open_interest_change_fraction")]
        changes = [abs(float(x)) for x in changes if isinstance(x, (int, float))]
        if not changes:
            return None
        magnitude = sorted(changes)[len(changes) // 2]
        # OI expansion/contraction measures positioning activity, not direction.
        # Direction must come from signed taker flow and/or liquidation side.
        return cls._clamp(magnitude / 0.06)

    @classmethod
    def _path_family(cls, metrics, direction):
        if not metrics:
            return None
        candidates = []
        for horizon, path in metrics.items():
            if not isinstance(path, dict):
                continue
            net = path.get("net_return")
            persistence = path.get("signed_persistence")
            efficiency = path.get("path_efficiency")
            if not all(isinstance(x, (int, float)) for x in (net, persistence, efficiency)):
                continue
            aligned_return = float(net) * direction
            path_direction = path.get("direction")
            aligned_persistence = float(persistence) * direction
            if aligned_return <= 0 or aligned_persistence <= 0:
                continue
            if path_direction is not None and int(path_direction) != direction:
                continue
            # Engine 5 stores signed persistence: positive for up, negative for down.
            # Magnitude saturates at 10%; this is not a hard +5% exclusion.
            magnitude = cls._clamp(aligned_return / 0.10)
            persistence_score = cls._clamp(aligned_persistence)
            efficiency_score = cls._clamp(efficiency)
            score = 0.45 * magnitude + 0.35 * persistence_score + 0.20 * efficiency_score
            retrace = path.get("retracement_fraction")
            if isinstance(retrace, (int, float)):
                # Penalize deterioration, but do not reject a healthy pullback automatically.
                score *= 1.0 - 0.55 * cls._clamp((float(retrace) - 0.02) / 0.18)
            candidates.append((score, horizon, path))
        return max(candidates, key=lambda x: x[0]) if candidates else None

    @staticmethod
    def _market_regime_allows(context, direction):
        """Only extreme BTC regimes veto the counter-direction; neutral/range permits both."""
        if not isinstance(context, dict) or not context.get("available"):
            return True, "market_regime_unavailable_no_veto"
        score = context.get("btc_trend_score")
        if isinstance(score, (int, float)):
            if score >= 0.65 and direction < 0:
                return False, "extremely_bullish_market_blocks_dump"
            if score <= -0.65 and direction > 0:
                return False, "extremely_bearish_market_blocks_pump"
            return True, "neutral_or_non_extreme_market"
        trend = context.get("btc_trend")
        if trend == "bullish" and direction < 0:
            return False, "bullish_market_blocks_dump"
        if trend == "bearish" and direction > 0:
            return False, "bearish_market_blocks_pump"
        return True, "neutral_or_unknown_market"

    @classmethod
    def _correction_recovery_path(cls, metrics, direction):
        """Find a strong prior directional leg, deep retracement, and directional recovery."""
        matches = []
        for horizon, path in (metrics or {}).items():
            if not isinstance(path, dict):
                continue
            net = path.get("net_return")
            retrace = path.get("retracement_fraction")
            persistence = path.get("signed_persistence")
            efficiency = path.get("path_efficiency")
            if not all(isinstance(x, (int, float)) for x in (net, retrace, persistence, efficiency)):
                continue
            # Price must still retain a meaningful part of the prior impulse and
            # the latest path must already be recovering in that same direction.
            if (float(net) * direction >= 0.03 and float(retrace) >= 0.08
                    and float(persistence) * direction > 0
                    and float(efficiency) >= 0.20):
                score = (0.40 * cls._clamp(float(net) * direction / 0.12)
                         + 0.35 * cls._clamp(float(persistence) * direction)
                         + 0.25 * cls._clamp(float(efficiency)))
                matches.append((score, horizon, path))
        return max(matches, key=lambda x: x[0]) if matches else None

    def _continuation_candidate(self, event):
        evidence = event.evidence
        mv = (evidence.get("gradual_move") or {}).get("values", {})
        av = (evidence.get("activity") or {}).get("values", {})
        fv = (evidence.get("order_flow") or {}).get("values", {})
        dv = (evidence.get("derivatives") or {}).get("values", {})
        rv = (evidence.get("risk") or {}).get("values", {})
        btc_context = rv.get("btc_context", {})
        if rv.get("data_quality_gate") == "blocked":
            evidence["candidate_rejection_diagnostics"] = [{
                "reason": "data_quality_blocked", "risk_flags": rv.get("risk_flags", [])
            }]
            return None
        options = []
        rejection_diagnostics = []
        for direction, label in ((1, "up"), (-1, "down")):
            market_allowed, market_reason = self._market_regime_allows(btc_context, direction)
            if not market_allowed:
                rejection_diagnostics.append({"direction": label, "reason": market_reason,
                    "btc_trend": btc_context.get("btc_trend"),
                    "btc_trend_score": btc_context.get("btc_trend_score")})
                continue
            flow_score = self._flow_family(fv, direction)
            activity_score = self._activity_family(av, btc_context)
            oi_score = self._derivatives_family(dv, direction)
            btc_score, btc_details = self._btc_family(btc_context, direction)
            path_result = self._path_family(mv.get("path_metrics", {}), direction)
            path_score, horizon, path = path_result if path_result is not None else (None, None, {})
            families = {"price_path": path_score, "activity": activity_score,
                        "order_flow": flow_score, "derivatives": oi_score,
                        "toxicity_context": self._toxicity_context(fv),
                        "bitcoin_market_context": btc_score}
            available = {k: v for k, v in families.items() if v is not None}
            # BTC regime and VPIN are contextual modifiers, not independent
            # coin-specific confirmations. They must never manufacture eligibility.
            confirmations = sum(1 for k in ("activity", "order_flow", "derivatives")
                                if available.get(k) is not None and available[k] >= 0.35)
            # Permit a developing move without an arbitrary fixed +5% cutoff.
            # Reject only a material counter-move; exhaustion is handled by the score penalty.
            directional_returns = [
                float(item.get("net_return")) * direction
                for item in (mv.get("path_metrics") or {}).values()
                if isinstance(item, dict) and isinstance(item.get("net_return"), (int, float))
            ]
            if not directional_returns:
                rejection_diagnostics.append({"direction": label, "reason": "price_path_history_unavailable"})
                continue
            initial_move = max(directional_returns)
            worst_counter_move = min(directional_returns) if directional_returns else 0.0
            recovery_result = self._correction_recovery_path(mv.get("path_metrics", {}), direction)
            recovery_score, recovery_horizon, recovery_path = (
                recovery_result if recovery_result is not None else (None, None, {}))
            # The recovery route may follow a deep correction; it still has to pass
            # the exact same abnormal-participation and directional-flow gates below.
            within_entry_window = (
                (initial_move >= 0.0 and worst_counter_move >= -0.02)
                or recovery_result is not None
            )
            extreme_participation, anomaly_details = self._extreme_participation(av)
            if not within_entry_window:
                rejection_diagnostics.append({"direction": label, "reason": "price_path_outside_entry_window",
                    "initial_move_pct": round(initial_move * 100.0, 3),
                    "worst_counter_move_pct": round(worst_counter_move * 100.0, 3)})
                continue
            # Keep the two essential, distinct early-warning families mandatory:
            # unusual participation and directionally aligned taker/book flow.
            # Derivatives may be unavailable on a live feed and are not forced
            # into the confirmation count; when present they remain corroborative.
            if (not extreme_participation or activity_score is None or activity_score < 0.35
                    or flow_score is None or flow_score < 0.70):
                failed = []
                if not extreme_participation: failed.append("extreme_participation_not_met")
                if activity_score is None or activity_score < 0.40: failed.append("activity_score_below_0.35")
                if flow_score is None or flow_score < 0.70: failed.append("directional_flow_below_0.70")
                rejection_diagnostics.append({"direction": label, "reason": "core_confirmation_failed", "failed": failed})
                continue
            # Require at least two distinct directional flow observations in addition
            # to the separate activity-anomaly gate. OFI is accepted only when present;
            # OrderFlowEngine emits it after checksum-valid L2 updates. VPIN is neutral.
            flow_confirmation_count, flow_confirmation_details = (
                self._directional_flow_confirmations(fv, direction)
            )
            # Activity and directional trade flow are separate core families.
            # CVD, buy/sell notional and taker imbalance are one correlated family;
            # checksum-valid OFI can add an independent second flow confirmation.
            if confirmations < 2 or flow_confirmation_count < 1:
                rejection_diagnostics.append({"direction": label, "reason": "independent_support_missing",
                    "confirmation_families": confirmations,
                    "directional_flow_confirmations": flow_confirmation_count,
                    "flow_confirmation_details": flow_confirmation_details,
                    "oi_score": oi_score})
                continue
            weights = {"price_path": 0.30, "activity": 0.23, "order_flow": 0.27,
                       "derivatives": 0.08, "toxicity_context": 0.04,
                       "bitcoin_market_context": 0.08}
            denominator = sum(weights[k] for k in available)
            raw_score = 100.0 * sum(weights[k] * v for k, v in available.items()) / denominator
            retrace = path.get("retracement_fraction")
            flow = fv.get("notional_imbalance")
            opposing_flow = isinstance(flow, (int, float)) and float(flow) * direction < -0.10
            exhaustion = 0.0
            if isinstance(retrace, (int, float)):
                exhaustion += 0.65 * self._clamp((float(retrace) - 0.03) / 0.20)
            if opposing_flow:
                exhaustion += 0.35
            final_score = raw_score * (1.0 - min(0.65, exhaustion))
            # High-priority recovery continuation, but never a substitute for anomaly/flow gates.
            if recovery_result is not None:
                final_score = min(100.0, final_score + 8.0 * float(recovery_score))
            if final_score < max(self.min_candidate_score, 60.0):
                rejection_diagnostics.append({"direction": label, "reason": "evidence_rank_below_60",
                    "ranking_score": round(final_score, 2)})
                continue
            options.append({
                "eligible": True, "direction": label, "ranking_score": round(final_score, 2),
                "candidate_stage": ("correction_recovery_continuation" if recovery_result is not None
                    else "pre_move_pressure" if initial_move <= 0.02 else "developing_move"),
                "correction_recovery_priority": recovery_result is not None,
                "correction_recovery_score": round(recovery_score, 4) if recovery_score is not None else None,
                "correction_recovery_horizon": recovery_horizon,
                "correction_recovery_path": recovery_path if recovery_result is not None else None,
                "market_regime_gate": market_reason,
                "initial_move_pct": round(initial_move * 100.0, 3),
                "entry_window_max_initial_move_pct": None,
                "worst_counter_move_pct": round(worst_counter_move * 100.0, 3),
                "score_type": "heuristic_evidence_rank_not_probability",
                "best_observed_path_horizon": horizon,
                "observed_path_return": path.get("net_return"),
                "path_persistence": path.get("signed_persistence"),
                "path_efficiency": path.get("path_efficiency"),
                "retracement_fraction": retrace,
                "exhaustion_penalty_fraction": round(exhaustion, 3),
                "independent_confirmation_families": confirmations,
                "extreme_participation_gate": anomaly_details,
                "pre_main_move_only": initial_move <= 0.05,
                "move_already_started": initial_move > 0.0,
                "directional_confirmation_policy": "activity_plus_directional_taker_trade_flow; checksum_valid_OFI_is_optional_independent_corroboration",
                "family_scores": {k: round(v, 4) if v is not None else None for k, v in families.items()},
                "missing_families": [k for k, v in families.items() if v is None],
                "bitcoin_context": btc_details,
                "vpin_robust_z": fv.get("vpin_robust_z"),
                "vpin_change_5scans": fv.get("vpin_change_5scans"),
                "reasons": ["extreme participation anomaly versus the instrument's own baseline",
                            "directionally aligned taker flow",
                            "independent confirmation supports the early-entry window",
                            "future continuation is evaluated from the scan decision price"],
            })
        evidence["candidate_rejection_diagnostics"] = rejection_diagnostics
        return max(options, key=lambda x: x["ranking_score"]) if options else None

    def classify(self, snapshot, results):
        by = {r.engine: r for r in results}
        av = by.get("activity").values if by.get("activity") else {}
        fv = by.get("order_flow").values if by.get("order_flow") else {}
        dv = by.get("derivatives").values if by.get("derivatives") else {}
        mv = by.get("gradual_move").values if by.get("gradual_move") else {}
        rv = by.get("risk").values if by.get("risk") else {}
        direction = "undetermined"; event = "monitoring"; reasons = []
        if rv.get("data_quality_gate") == "blocked":
            event = "data_or_liquidity_block"; reasons.extend(rv.get("risk_flags", []))
        else:
            net = mv.get("net_return_3h"); flow = fv.get("notional_imbalance")
            activity = av.get("relative_volume"); trade_count = av.get("relative_trade_count")
            micro_volume = av.get("relative_volume_30s"); micro_trades = av.get("relative_trade_count_30s")
            price_direction = "up" if net is not None and net > 0 else "down" if net is not None and net < 0 else "undetermined"
            flow_up = flow is not None and flow > 0.10; flow_down = flow is not None and flow < -0.10
            flow_aligned = (price_direction == "up" and flow_up) or (price_direction == "down" and flow_down)
            flow_opposed = (price_direction == "up" and flow_down) or (price_direction == "down" and flow_up)
            if flow_aligned or flow_opposed: direction = price_direction
            active = any(x is not None and x >= 1.5 for x in (activity, trade_count, micro_volume, micro_trades))
            gradual = mv.get("gradualness_score"); path = mv.get("path_metrics", {}).get("3h", {})
            retracement = path.get("retracement_fraction") if path else None
            oi = dv.get("open_interest_change_fraction")
            if mv.get("abrupt_spike_flag") is True:
                if active and retracement is not None and retracement >= 0.02:
                    event = "suspected_pump_dump"; reasons.extend(["abrupt_price_expansion", "participation_anomaly", "material_retracement"])
                else: event = "suspected_abrupt_move"; reasons.append("single_bar_dominates_recent_path")
            elif flow_opposed and retracement is not None and retracement >= 0.02:
                event = "exhaustion_watch"; reasons.append("price_retracement_with_opposing_taker_flow")
            elif oi is not None and oi <= -0.02 and flow_aligned:
                event = "squeeze_candidate"; reasons.append("open_interest_contraction_with_aligned_price_and_taker_flow")
            elif active and flow_aligned and gradual is not None and gradual >= 0.15:
                event = "sustained_move_candidate"; reasons.extend(["participation_anomaly", "directional_taker_flow", "gradual_price_path"])
                if oi is not None and oi > 0: reasons.append("open_interest_expansion_context")
            elif active: event = "early_anomaly"; reasons.append("activity_anomaly_without_full_directional_confirmation")
            elif flow_aligned: event = "directional_impulse"; reasons.append("price_and_taker_flow_aligned")
            else: event = "monitoring"; reasons.append("insufficient_independent_confirmation")
        ev = {r.engine: {"status": r.status, "values": r.values, "reasons": r.reasons} for r in results}
        result = ScanEvent(snapshot.symbol, snapshot.timestamp_ms, direction, event,
            av.get("activity_score"), fv.get("notional_imbalance"), dv, mv.get("persistence_score"),
            rv.get("descriptive_risk_index"), None, None, reasons, ev)
        candidate = self._continuation_candidate(result)
        result.evidence["continuation_candidate"] = candidate or {"eligible": False, "reason": "insufficient_directional_or_independent_confirmation"}
        return result

    @staticmethod
    def rank_candidates(events):
        """Return every candidate that passes the evidence gates; rank without a count cap."""
        candidates = []
        for event in events:
            candidate = event.evidence.get("continuation_candidate", {})
            if candidate.get("eligible"):
                candidates.append({"symbol": event.symbol, **candidate})
        for direction in ("up", "down"):
            directional = sorted(
                (x for x in candidates if x.get("direction") == direction),
                key=lambda x: x["ranking_score"], reverse=True)
            for rank, candidate in enumerate(directional, 1):
                candidate["directional_market_rank"] = rank
                candidate["top_ten_daily_leader"] = rank <= 10
                candidate["top_five_indicator_leader"] = rank <= 5
                candidate["qualified_directional_pool_size"] = len(directional)
        candidates.sort(key=lambda x: (
            0 if x.get("direction") == "up" else 1,
            x.get("directional_market_rank", 10**9)))
        return candidates
