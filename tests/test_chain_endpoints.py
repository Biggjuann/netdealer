"""Tests for /api/full-chain and /api/chain-history (mock provider)."""
import os
import sys

os.environ.setdefault("DATA_MODE", "mock")
os.environ["DB_PATH"] = "/tmp/netdealer_chain_test.db"
if os.path.exists(os.environ["DB_PATH"]):
    os.remove(os.environ["DB_PATH"])

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from app.server import app  # noqa: E402

client = TestClient(app)


def _an_expiry(ticker="QQQ"):
    r = client.get(f"/api/expiries?ticker={ticker}")
    assert r.status_code == 200, r.text
    exps = r.json()["expiries"]
    assert exps, "mock provider should list expiries"
    return exps[0]


def test_full_chain_returns_every_strike():
    exp = _an_expiry("QQQ")
    r = client.get(f"/api/full-chain?ticker=qqq&expiry={exp}")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ticker"] == "QQQ"
    assert d["expiry"] == exp
    assert d["spot"] and d["spot"] > 0
    assert d["count"] == len(d["strikes"]) and d["count"] > 0
    row = d["strikes"][0]
    for f in ("strike", "call_oi", "put_oi", "call_iv", "put_iv",
              "call_volume", "put_volume", "call_ask", "put_ask"):
        assert f in row, f"missing field {f}"
    print(f"ok  full-chain: {d['count']} strikes, spot {d['spot']}")


def test_chain_history_served_after_capture():
    exp = _an_expiry("QQQ")
    # A full-chain (or net-dealer) call captures today's snapshot.
    client.get(f"/api/full-chain?ticker=QQQ&expiry={exp}")
    r = client.get("/api/chain-history?ticker=QQQ")   # blank date -> latest
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ticker"] == "QQQ"
    assert d["available_dates"], "should list at least one captured date"
    assert d["date"] in d["available_dates"]
    assert d["strikes"], "snapshot should carry the strikes"
    # Exact-date fetch of the same snapshot works too.
    r2 = client.get(f"/api/chain-history?ticker=QQQ&date={d['date']}")
    assert r2.status_code == 200
    assert r2.json()["date"] == d["date"]
    print(f"ok  chain-history: {len(d['strikes'])} strikes on {d['date']}, "
          f"dates={d['available_dates']}")


def test_chain_history_unknown_ticker_404():
    r = client.get("/api/chain-history?ticker=ZZZZ&date=2026-01-01")
    assert r.status_code == 404, r.text
    assert r.json()["available_dates"] == []
    print("ok  chain-history: unknown ticker -> 404 with empty dates")


def test_chain_history_missing_date_404_lists_dates():
    exp = _an_expiry("SPY")
    client.get(f"/api/full-chain?ticker=SPY&expiry={exp}")
    r = client.get("/api/chain-history?ticker=SPY&date=1999-01-01")
    assert r.status_code == 404, r.text
    d = r.json()
    assert d["date"] == "1999-01-01"
    assert d["available_dates"], "should still list the captured dates"
    print(f"ok  chain-history: missing date -> 404, available={d['available_dates']}")


if __name__ == "__main__":
    test_full_chain_returns_every_strike()
    test_chain_history_served_after_capture()
    test_chain_history_unknown_ticker_404()
    test_chain_history_missing_date_404_lists_dates()
    print("\nAll chain-endpoint tests passed.")
