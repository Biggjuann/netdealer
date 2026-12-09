"""Unit tests for derived futures tickers (NQ from QQQ, ES from SPY)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.net_dealer import StrikeRow
from app.providers.derived import DerivedProvider, resolve
from app.providers.mock import MockChainProvider


def test_resolve_aliases():
    assert resolve("NQ")["base"] == "QQQ" and resolve("/NQ")["base"] == "QQQ"
    assert resolve("ES")["base"] == "SPY" and resolve("es")["base"] == "SPY"
    assert resolve("AAPL") is None
    print("ok  resolve: NQ/ES (and /NQ, lowercase) → QQQ/SPY; others None")


def test_default_ratio_scales_levels():
    p = DerivedProvider(MockChainProvider())           # mock quote_last → None → default ratio
    qrows, qspot = p.get_chain("QQQ", "2026-12-11")
    nrows, nspot = p.get_chain("NQ", "2026-12-11")
    ratio = resolve("NQ")["default_ratio"]
    assert abs(nspot - qspot * ratio) < 0.05
    # strikes + asks scale; OI/vol/IV unchanged
    assert abs(nrows[0].strike - qrows[0].strike * ratio) < 0.05
    assert nrows[0].call_oi == qrows[0].call_oi and nrows[0].call_iv == qrows[0].call_iv
    assert p.info("NQ") == {"base": "QQQ", "futures": "/NQ", "ratio": round(ratio, 4)}
    print(f"ok  NQ = QQQ × {ratio}: spot {qspot}→{nspot}, OI/IV preserved")


def test_live_ratio_from_quote():
    # A provider whose futures quote drives a live ratio (futures_last / etf_spot).
    class Inner(MockChainProvider):
        def quote_last(self, symbol):
            return 7250.0 if symbol == "/ES" else None   # ES future last
    p = DerivedProvider(Inner())
    _rows, sspot = p.get_chain("SPY", "2026-12-11")      # SPY mock spot = 560
    _erows, espot = p.get_chain("ES", "2026-12-11")
    assert abs(espot - 7250.0) < 0.5                     # 560 × (7250/560) == 7250
    assert abs(p.info("ES")["ratio"] - 7250.0 / sspot) < 1e-3
    print(f"ok  live ratio: ES future 7250 / SPY {sspot} → ratio {round(7250.0/sspot,4)}")


def test_passthrough_non_derived():
    p = DerivedProvider(MockChainProvider())
    rows, spot = p.get_chain("AAPL", "2026-12-11")
    assert rows and spot and p.info("AAPL") is None
    # week chains / expiries delegate for a normal ticker
    assert p.get_expirations("AAPL")
    print("ok  non-derived tickers pass through unchanged")


def test_week_chains_and_history_scaled():
    p = DerivedProvider(MockChainProvider())
    ratio = resolve("ES")["default_ratio"]
    chains = p.get_week_chains("ES", max_expiries=3)
    assert chains and all(s for (_e, _r, s) in chains)
    _e, _r, s = chains[0]
    base = p.get_week_chains("SPY", max_expiries=3)[0][2]
    assert abs(s - base * ratio) < 0.05
    hist = p.daily_history("ES", 5)
    bhist = p.daily_history("SPY", 5)
    assert abs(hist[-1].close - bhist[-1].close * ratio) < 0.05
    print("ok  week-chains + daily history scale by the ratio")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
    print(f"\nAll {len(tests)} derived-ticker tests passed.")


if __name__ == "__main__":
    main()
