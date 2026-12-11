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


def test_batch_default_is_top10():
    r = client.get("/api/iv-walls-batch?expiry=2026-12-18")
    assert r.status_code == 200
    d = r.json()
    assert len(d["results"]) == 10
    assert d["results"][0]["ticker"] == "NVDA"
    assert "//@version=5" in d["pine"]
    print(f"ok  default batch returns top-10 ({d['count']} with walls)")


def test_batch_custom_tickers_shape():
    r = client.get("/api/iv-walls-batch?expiry=2026-12-18&tickers=AAPL,MSFT")
    d = r.json()
    syms = [x["ticker"] for x in d["results"]]
    assert syms == ["AAPL", "MSFT"]
    for x in d["results"]:
        assert "error" in x or len(x["levels_csv"].split(",")) == 17
        assert "used_expiry" in x and "exact" in x
    print("ok  custom ticker list → 17-field CSV per row")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
    print(f"\nAll {len(tests)} IV-batch tests passed.")


if __name__ == "__main__":
    main()
