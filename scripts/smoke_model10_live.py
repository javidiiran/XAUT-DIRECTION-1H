"""Read-only live-data smoke test for the DIRECTION Model 10 adapter."""
import json

from direction_model10 import classify_direction_model10
from nexus.market_data import KrakenPublicClient
from scripts.four_family_research import closed_candles


def main() -> None:
    client = KrakenPublicClient(timeout=25)
    raw = client.get_candles("PF_XBTUSD", "1h", 802)
    candles = closed_candles(raw)
    result = classify_direction_model10(candles)
    print(json.dumps({
        "symbol": "PF_XBTUSD",
        "closed_1h_candles": len(candles),
        "model10_result": result,
    }, ensure_ascii=False, indent=2))
    if result.get("status") != "ok":
        raise SystemExit(f"Model 10 live smoke test failed: {result}")


if __name__ == "__main__":
    main()
