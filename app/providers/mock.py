"""Synthetic chain provider so the app (and CI, and the GitHub Pages demo) runs
with zero network access. Shapes the open interest the way the framework expects:
call OI skewed above spot, put OI skewed below, an IV smile, and a couple of near
expirations — so the computed "C" target lands near, but not exactly on, spot.
"""
from __future__ import annotations

import datetime as dt
import math
from typing import List, Optional, Tuple

from app.net_dealer import StrikeRow, bs_price
from app.range_stats import Candle
from app.timeutil import t_years

# A few anchor prices so well-known tickers look realistic; anything else gets a
# deterministic price derived from its symbol.
_ANCHORS = {
    "MU": 840.0, "SPY": 560.0, "QQQ": 490.0, "AAPL": 232.0, "NVDA": 178.0,
    "TSLA": 340.0, "AMD": 168.0, "META": 720.0, "AMZN": 218.0, "GOOGL": 200.0,
}


def _anchor_price(ticker: str) -> float:
    t = ticker.upper()
    if t in _ANCHORS:
        return _ANCHORS[t]
    h = sum(ord(c) for c in t)
    return 50.0 + (h % 400)


def _step(price: float) -> float:
    if price >= 500:
        return 5.0
    if price >= 100:
        return 2.5
    if price >= 25:
        return 1.0
    return 0.5


def _next_fridays(n: int) -> List[str]:
    today = dt.date.today()
    out, d = [], today
    while len(out) < n:
        if d.weekday() == 4 and d >= today:   # Friday
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def _next_days(n: int) -> List[str]:
    """Synthetic short-dated expiries: today (0DTE) then the next trading sessions."""
    from app.market_calendar import is_trading_day
    out = [dt.date.today().isoformat()]
    d = dt.date.today()
    while len(out) < n:
        d += dt.timedelta(days=1)
        if is_trading_day(d):
            out.append(d.isoformat())
    return out[:n]


class MockChainProvider:
    def get_expirations(self, ticker: str) -> List[str]:
        return _next_fridays(5)

    def get_weekly_chain(self, ticker: str, week_index: int = 0,
                         within_days: Optional[int] = None,
                         strike_count: Optional[int] = None):
        """(expiry, rows, spot) for the ``week_index``-th nearest expiry.

        Mock uses synthetic *daily* expiries (today = 0DTE, tomorrow = 1DTE, …)
        so the same-day / next-day scanner has short-dated chains to work with.
        """
        days = _next_days(week_index + 1)
        if len(days) <= week_index:
            return None, [], None
        expiry = days[week_index]
        rows, spot = self.get_chain(ticker, expiry, strike_count)
        return expiry, rows, spot

    def get_nearest_chain(self, ticker: str, within_days: int = 9,
                          strike_count: Optional[int] = None):
        """Backward-compatible alias for the nearest (week 0) expiry."""
        return self.get_weekly_chain(ticker, 0, within_days, strike_count)

    def get_week_chains(self, ticker: str, max_days: int = 8, max_expiries: int = 6,
                        strike_count: Optional[int] = None):
        """Synthetic daily expiries (today + next trading sessions) for the Daily Map."""
        out = []
        for expiry in _next_days(max_expiries):
            rows, spot = self.get_chain(ticker, expiry, strike_count)
            out.append((expiry, rows, spot))
        return out

    def latest_15m_close(self, ticker: str, minutes: int = 15):
        """Synthetic latest 15m close ~ the anchor price (offline/CI)."""
        return _anchor_price(ticker)

    def quote_last(self, symbol: str):
        """No synthetic futures quote offline — derived tickers use the default
        ratio (so NQ/ES still render in mock mode)."""
        return None

    def daily_history(self, ticker: str, days: int) -> List[Candle]:
        """Deterministic synthetic daily candles with a realistic ADR + a clear
        widest session, so the range filter works offline / in CI."""
        spot = _anchor_price(ticker)
        n = max(days, 1)
        h = sum(ord(c) for c in ticker.upper())
        base = 0.02 + (h % 5) / 100.0            # typical daily range 2%..6%
        widest_i = max(2, n // 3)
        today = dt.date.today()
        out: List[Candle] = []
        for i in range(n, 0, -1):
            w = ((h + i * 7) % 11) / 10.0         # 0..1.0 wiggle
            rng_pct = base * 2.0 if i == widest_i else base * (0.6 + 0.8 * w)
            close = spot * (1 + ((((h + i) % 7) - 3) / 100.0) * 0.2)
            rng = close * rng_pct
            out.append(Candle(
                date=today - dt.timedelta(days=i),
                open=round(close - rng * 0.1, 2),
                high=round(close + rng * 0.5, 2),
                low=round(close - rng * 0.5, 2),
                close=round(close, 2),
                volume=1_000_000,
            ))
        return out

    def get_chain(self, ticker: str, expiry: str,
                  strike_count: Optional[int] = None) -> Tuple[List[StrikeRow], Optional[float]]:
        spot = _anchor_price(ticker)
        step = _step(spot)
        n = (strike_count or 60) // 2
        # Per-ticker OI skew so different names land C above/below/at spot — makes
        # the scanner demo interesting instead of every C pinning to spot.
        h = sum(ord(c) for c in ticker.upper())
        skew = (((h % 11) - 5) / 100.0)  # -0.05..+0.05
        call_center, put_center = 0.03 + skew, -0.035 + skew
        # Per-ticker volume tilt so the OI-vs-volume skew signal isn't uniform.
        vtilt = (((h % 7) - 3) / 20.0)   # -0.15..+0.15 (+ = heavier call-side volume)
        ty, _ = t_years(expiry)
        ty = max(ty, 3.0 / 365.0)             # keep some extrinsic value in the demo
        center = round(spot / step) * step    # ladder centered on nearest step to spot
        rows: List[StrikeRow] = []
        for i in range(-n, n + 1):
            k = round(center + i * step, 2)
            if k <= 0:
                continue
            moneyness = (k - spot) / spot
            call_oi = 4000 * math.exp(-((moneyness - call_center) ** 2) / (2 * 0.05 ** 2))
            put_oi = 4200 * math.exp(-((moneyness - put_center) ** 2) / (2 * 0.05 ** 2))
            jitter = ((int(abs(k) * 7) % 13) - 6) * 30
            call_oi = max(0.0, round(call_oi + jitter))
            put_oi = max(0.0, round(put_oi - jitter))
            iv = 0.30 + 1.6 * moneyness ** 2      # smile
            rows.append(StrikeRow(
                strike=k,
                call_oi=call_oi, put_oi=put_oi,
                call_volume=round(call_oi * max(0.05, 0.4 + vtilt)),
                put_volume=round(put_oi * max(0.05, 0.4 - vtilt)),
                call_iv=round(iv, 4), put_iv=round(iv + 0.01, 4),
                call_ask=round(max(0.05, bs_price(spot, k, ty, iv, True)), 2),
                put_ask=round(max(0.05, bs_price(spot, k, ty, iv + 0.01, False)), 2),
            ))
        return rows, spot

    def get_full_chain(self, ticker: str, expiry: str
                       ) -> Tuple[List[StrikeRow], Optional[float]]:
        """Unrestricted chain (wide ladder) — the mock stand-in for range=ALL."""
        return self.get_chain(ticker, expiry, strike_count=400)
