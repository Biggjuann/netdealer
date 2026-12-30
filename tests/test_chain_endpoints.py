"""Tests for /api/full-chain (unrestricted + windowed) and /api/chain-history
(per-minute snapshots), using the mock provider."""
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


def test_full_chain_is_unrestricted_by_default():
    exp = _an_expiry("QQQ")
    full = client.get(f"/api/full-chain?ticker=qqq&expiry={exp}")
    assert full.status_code == 200, full.text
    d = full.json()
    assert d["ticker"] == "QQQ" and d["expiry"] == exp
    assert d["unrestricted"] is True
    assert d["spot"] and d["spot"] > 0
    assert d["count"] == len(d["strikes"])
    # Windowed call must be strictly smaller than the unrestricted chain.
    win = client.get(f"/api/full-chain?ticker=QQQ&expiry={exp}&strikes=20").json()
    assert win["unrestricted"] is False
    assert win["count"] <= 21
    assert d["count"] > win["count"], (d["count"], win["count"])
    row = d["strikes"][0]
    for f in ("strike", "call_oi", "put_oi", "call_iv", "put_iv",
              "call_volume", "put_volume", "call_ask", "put_ask"):
        assert f in row, f"missing field {f}"
    print(f"ok  full-chain: unrestricted={d['count']} strikes vs windowed={win['count']}")


def test_full_chain_bad_strikes_param_400():
    exp = _an_expiry("QQQ")
    r = client.get(f"/api/full-chain?ticker=QQQ&expiry={exp}&strikes=banana")
    assert r.status_code == 400, r.text
    print("ok  full-chain: non-integer strikes -> 400")


def test_chain_history_latest_and_at():
    exp = _an_expiry("QQQ")
    client.get(f"/api/full-chain?ticker=QQQ&expiry={exp}")   # captures a minute snapshot
    latest = client.get("/api/chain-history?ticker=QQQ")
    assert latest.status_code == 200, latest.text
    d = latest.json()
    assert d["ticker"] == "QQQ"
    assert d["strikes"], "latest snapshot carries the strikes"
    assert d["aggregates"]["strikes"] == len(d["strikes"])
    assert d["available_stamps"] and d["available_dates"]
    stamp = d["stamp"]
    assert "T" in stamp, f"stamp should be a minute timestamp, got {stamp}"
    # Fetch that exact minute by stamp.
    at = client.get(f"/api/chain-history?ticker=QQQ&at={stamp}")
    assert at.status_code == 200, at.text
    assert at.json()["stamp"] == stamp
    print(f"ok  chain-history latest + at: stamp {stamp}, {len(d['strikes'])} strikes")


def test_chain_history_day_series():
    exp = _an_expiry("QQQ")
    client.get(f"/api/full-chain?ticker=QQQ&expiry={exp}")
    latest = client.get("/api/chain-history?ticker=QQQ").json()
    day = latest["date"]
    r = client.get(f"/api/chain-history?ticker=QQQ&date={day}")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["date"] == day
    assert d["count"] == len(d["series"]) >= 1
    row = d["series"][0]
    # Light time-series rows carry aggregates but NOT the full strike list.
    assert "spot" in row and "total_call_oi" in row and "total_put_oi" in row
    assert "strikes" not in row or isinstance(row.get("strikes"), int)
    print(f"ok  chain-history day series: {d['count']} intraday points on {day}")


def test_chain_history_unknown_ticker_404():
    r = client.get("/api/chain-history?ticker=ZZZZ")
    assert r.status_code == 404, r.text
    assert r.json()["available_stamps"] == []
    print("ok  chain-history: unknown ticker -> 404")


def test_chain_history_missing_stamp_404():
    exp = _an_expiry("SPY")
    client.get(f"/api/full-chain?ticker=SPY&expiry={exp}")
    r = client.get("/api/chain-history?ticker=SPY&at=1999-01-01T09:30")
    assert r.status_code == 404, r.text
    assert r.json()["available_stamps"], "should still list captured stamps"
    print("ok  chain-history: missing stamp -> 404 with available_stamps")


if __name__ == "__main__":
    test_full_chain_is_unrestricted_by_default()
    test_full_chain_bad_strikes_param_400()
    test_chain_history_latest_and_at()
    test_chain_history_day_series()
    test_chain_history_unknown_ticker_404()
    test_chain_history_missing_stamp_404()
    print("\nAll chain-endpoint tests passed.")
