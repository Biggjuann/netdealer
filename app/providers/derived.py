"""Derived (futures) tickers: NQ from QQQ, ES from SPY.

The index futures have no options of their own in this feed, but they track the
ETFs almost exactly. Following the tradr app's approach, we read the dealer map
off the ETF's options and multiply every PRICE level by the live futures/ETF
ratio, so NQ / ES show their own-scale levels (C, walls, strikes, spot):

    ratio = futures_last / etf_last          (live during RTH; default otherwise)
    NQ_level = QQQ_level × ratio              (ratio ≈ 41)
    ES_level = SPY_level × ratio              (ratio ≈ 10)

OI / volume / IV are the ETF's (that IS the dealer positioning); only the price
dimension is scaled. This wraps any base provider transparently, so the whole
app (calculator, daily map, wall read) works on NQ / ES with no other changes.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Dict, List, Optional, Tuple

from app.net_dealer import StrikeRow

# symbol -> (ETF it is derived from, Schwab futures symbol, fallback ratio)
DERIVED: Dict[str, dict] = {
    "NQ": {"base": "QQQ", "futures": "/NQ", "default_ratio": 41.1239},
    "ES": {"base": "SPY", "futures": "/ES", "default_ratio": 10.0255},
}


def _norm(ticker: str) -> str:
    return (ticker or "").strip().upper().lstrip("/")


def resolve(ticker: str) -> Optional[dict]:
    """The derived spec for NQ / ES (and /NQ, /ES), else None."""
    return DERIVED.get(_norm(ticker))


def _scale_rows(rows: List[StrikeRow], r: float) -> List[StrikeRow]:
    """Scale the PRICE dimension (strike + asks) by the ratio; keep OI/vol/IV."""
    return [replace(row, strike=round(row.strike * r, 2),
                    call_ask=round((row.call_ask or 0.0) * r, 2),
                    put_ask=round((row.put_ask or 0.0) * r, 2)) for row in rows]


class DerivedProvider:
    """Wraps a chain provider, transparently serving NQ / ES by scaling the ETF."""

    def __init__(self, inner):
        self.inner = inner
        self._last_ratio: Dict[str, float] = {}

    # --- ratio -------------------------------------------------------------
    def _ratio(self, spec: dict, etf_spot: Optional[float]) -> float:
        fut = None
        try:
            fut = self.inner.quote_last(spec["futures"])
        except Exception:  # pragma: no cover - network / unsupported
            fut = None
        r = (fut / etf_spot) if (fut and etf_spot) else spec["default_ratio"]
        self._last_ratio[spec["base"]] = r
        return r

    def info(self, ticker: str) -> Optional[dict]:
        """{'base','ratio','futures'} for a derived ticker, for UI/badging."""
        spec = resolve(ticker)
        if not spec:
            return None
        return {"base": spec["base"], "futures": spec["futures"],
                "ratio": round(self._last_ratio.get(spec["base"], spec["default_ratio"]), 4)}

    # --- delegated + scaled interface -------------------------------------
    def get_expirations(self, ticker: str) -> List[str]:
        spec = resolve(ticker)
        return self.inner.get_expirations(spec["base"] if spec else ticker)

    def get_chain(self, ticker: str, expiry: str, strike_count: Optional[int] = None):
        spec = resolve(ticker)
        if not spec:
            return self.inner.get_chain(ticker, expiry, strike_count)
        rows, spot = self.inner.get_chain(spec["base"], expiry, strike_count)
        if not rows or not spot:
            return rows, spot
        r = self._ratio(spec, spot)
        return _scale_rows(rows, r), round(spot * r, 2)

    def get_full_chain(self, ticker: str, expiry: str):
        spec = resolve(ticker)
        if not spec:
            return self.inner.get_full_chain(ticker, expiry)
        rows, spot = self.inner.get_full_chain(spec["base"], expiry)
        if not rows or not spot:
            return rows, spot
        r = self._ratio(spec, spot)
        return _scale_rows(rows, r), round(spot * r, 2)

    def get_weekly_chain(self, ticker: str, week_index: int = 0,
                         within_days: Optional[int] = None,
                         strike_count: Optional[int] = None):
        spec = resolve(ticker)
        if not spec:
            return self.inner.get_weekly_chain(ticker, week_index, within_days, strike_count)
        expiry, rows, spot = self.inner.get_weekly_chain(spec["base"], week_index,
                                                         within_days, strike_count)
        if not rows or not spot:
            return expiry, rows, spot
        r = self._ratio(spec, spot)
        return expiry, _scale_rows(rows, r), round(spot * r, 2)

    def get_nearest_chain(self, ticker: str, within_days: int = 9,
                          strike_count: Optional[int] = None):
        return self.get_weekly_chain(ticker, 0, within_days, strike_count)

    def get_week_chains(self, ticker: str, max_days: int = 8, max_expiries: int = 6,
                        strike_count: Optional[int] = None):
        spec = resolve(ticker)
        if not spec:
            return self.inner.get_week_chains(ticker, max_days, max_expiries, strike_count)
        out: List[Tuple[str, List[StrikeRow], Optional[float]]] = []
        for expiry, rows, spot in self.inner.get_week_chains(spec["base"], max_days,
                                                             max_expiries, strike_count):
            if rows and spot:
                r = self._ratio(spec, spot)
                out.append((expiry, _scale_rows(rows, r), round(spot * r, 2)))
            else:
                out.append((expiry, rows, spot))
        return out

    def daily_history(self, ticker: str, days: int):
        spec = resolve(ticker)
        candles = self.inner.daily_history(spec["base"] if spec else ticker, days)
        if not spec or not candles:
            return candles
        r = spec["default_ratio"]      # history is a slow stat — fixed ratio is fine
        return [replace(c, open=round(c.open * r, 2), high=round(c.high * r, 2),
                        low=round(c.low * r, 2), close=round(c.close * r, 2)) for c in candles]

    def latest_15m_close(self, ticker: str, minutes: int = 15) -> Optional[float]:
        spec = resolve(ticker)
        if not spec:
            return self.inner.latest_15m_close(ticker, minutes)
        c = self.inner.latest_15m_close(spec["base"], minutes)
        if c is None:
            return None
        return round(c * self._last_ratio.get(spec["base"], spec["default_ratio"]), 2)

    def quote_last(self, symbol: str):  # pass-through
        return self.inner.quote_last(symbol)
