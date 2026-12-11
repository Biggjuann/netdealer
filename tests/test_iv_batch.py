"""Tests for the /api/iv-walls-batch multi-ticker levels endpoint."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["DATA_MODE"] = "mock"
os.environ.setdefault("DB_PATH", os.path.join(tempfile.gettempdir(), "netdealer_test.db"))

from fastapi.testclient import TestClient  # noqa: E402

import app.server as server  # noqa: E402
from app.server import _resolve_expiry  # noqa: E402

client = TestClient(server.app)
EXPS = ["2026-12-11", "2026-12-18", "2027-01-15"]


def test_resolve_expiry_exact():
    assert _resolve_expiry(EXPS, "2026-12-18") == ("2026-12-18", True)
    print("ok  exact expiry match")


def test_resolve_expiry_nearest_after():
    assert _resolve_expiry(EXPS, "2026-12-12") == ("2026-12-18", False)
    print("ok  nearest expiry on/after the requested date")


def test_resolve_expiry_past_the_end():
    assert _resolve_expiry(EXPS, "2030-01-01") == ("2027-01-15", False)
    assert _resolve_expiry([], "2026-12-18") == (None, False)
    print("ok  falls back to latest / handles empty")


def test_batch_default_includes_indices_and_futures():
    r = client.get("/api/iv-walls-batch?expiry=2026-12-18")
    assert r.status_code == 200
    d = r.json()
    syms = [x["ticker"] for x in d["results"]]
    assert syms[:4] == ["SPY", "QQQ", "NQ", "ES"]
    assert {"NVDA", "AAPL", "MSFT"} <= set(syms)
    assert len(syms) == 14
    print(f"ok  default batch = SPY/QQQ/NQ/ES + top-10 ({d['count']} with walls)")


def test_batch_multi_ticker_indicator_and_bulk():
    r = client.get("/api/iv-walls-batch?expiry=2026-12-18&tickers=AAPL,MSFT")
    d = r.json()
    syms = [x["ticker"] for x in d["results"]]
    assert syms == ["AAPL", "MSFT"]
    for x in d["results"]:
        assert "error" in x or len(x["levels_csv"].split(",")) == 17
        assert "used_expiry" in x and "exact" in x
    # auto-select indicator + a bulk blob keyed by ticker
    assert "syminfo.ticker" in d["pine"] and "//@version=5" in d["pine"]
    assert "AAPL:" in d["bulk"] and ";" in d["bulk"]
    # every blob segment is TICKER:17-field-csv
    for seg in d["bulk"].split(";"):
        sym, _, csv = seg.partition(":")
        assert sym and len(csv.split(",")) == 17
    print(f"ok  multi-ticker indicator + bulk blob: {d['bulk'][:40]}…")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
    print(f"\nAll {len(tests)} IV-batch tests passed.")


if __name__ == "__main__":
    main()
