"""FastAPI app: serves the dashboard and the net-dealer API.

Endpoints
    GET /                       -> the dashboard (ticker + expiry selectors)
    GET /api/config             -> mode, tickers, model params (health check)
    GET /api/expiries?ticker=   -> available expiration dates
    GET /api/net-dealer?ticker=&expiry=  -> the "C" target + full chain analysis
    GET /api/full-chain?ticker=&expiry=  -> every strike's raw call/put OI/vol/IV/ask
    GET /api/chain-history?ticker=&date= -> a stored daily chain snapshot
    GET /api/scan               -> curated universe ranked by projected %-gain to C
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import asdict

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

import datetime as dt

from app.config import settings
from app.credit_spreads import evaluate_ticker, session_flags
from app.iv_walls import bulk_levels, detect_iv_walls, levels_csv, pine_multi_script, pine_script
from app.market_calendar import sessions_to_expiry
from app.net_dealer import compute, max_pain_volume, peak_volume_strike, setup_confidence
from app.providers.factory import build_provider
from app.scanner import _range_for, classify_range, rank_contracts, run_scan, wall_scan
from app.store import TradeStore
from app.timeutil import t_years
from app.trade_plan import assemble_plan, eod_state

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("server")

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")

app = FastAPI(title="Net Dealer Target — 'C' Calculator")
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins or ["*"],
    allow_methods=["GET", "PUT", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

provider = build_provider()
store = TradeStore(settings.db_path)
CS_COLLECTION = "credit_spreads"
# One option-chain snapshot per (ticker, trading-day), captured whenever a chain
# is fetched, so /api/chain-history can serve a past day's positioning. Durable
# only with a mounted volume (DB_PATH); otherwise ephemeral across redeploys.
CHAIN_COLLECTION = "chain_history"


# How many days of intraday snapshots to keep per ticker (bounds volume growth).
CHAIN_HISTORY_DAYS = int(os.getenv("CHAIN_HISTORY_DAYS", "14"))
# A snapshot with fewer than this many strikes is treated as incomplete and is
# rejected by the automated collector (liquid names carry hundreds of strikes).
CHAIN_MIN_STRIKES = int(os.getenv("CHAIN_MIN_STRIKES", "20"))


def _et_now():
    """Current time in US/Eastern (falls back to UTC if zoneinfo is unavailable)."""
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/New_York"))
    except Exception:  # pragma: no cover - defensive
        return dt.datetime.now(dt.timezone.utc)


def _snap_stamp(now=None) -> str:
    """ET minute timestamp, e.g. 2026-12-30T14:32 — the per-minute snapshot key."""
    return (now or _et_now()).strftime("%Y-%m-%dT%H:%M")


def _cheap_aggregates(rows, spot) -> dict:
    """OI / volume totals computable straight off the rows (no full compute())."""
    return {
        "spot": round(spot, 4) if spot else None,
        "strikes": len(rows),
        "total_call_oi": round(sum(r.call_oi for r in rows)),
        "total_put_oi": round(sum(r.put_oi for r in rows)),
        "total_call_volume": round(sum(r.call_volume for r in rows)),
        "total_put_volume": round(sum(r.put_volume for r in rows)),
    }


def _prune_history(tk: str) -> None:
    """Drop snapshots for ``tk`` older than CHAIN_HISTORY_DAYS (by capture date)."""
    try:
        cutoff = (_et_now().date() - dt.timedelta(days=CHAIN_HISTORY_DAYS)).isoformat()
        for rid in store.list_ids(CHAIN_COLLECTION, tk + ":"):
            stamp = rid.split(":", 1)[1] if ":" in rid else ""
            if stamp.split("T")[0] < cutoff:
                store.delete(CHAIN_COLLECTION, rid)
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("chain history prune %s failed: %s", tk, exc)


def _snapshot_chain(ticker: str, expiry: str, rows, spot, summary: dict = None,
                    min_strikes: int = 1) -> bool:
    """Persist a per-minute chain snapshot for ``ticker``. Returns True if stored.

    Guards against the data-quality failures we have seen:
      * rejects empty / incomplete chains (fewer than ``min_strikes`` strikes or
        no spot) so a bad fetch never lands in the history;
      * never overwrites a RICHER snapshot already captured in the same ET minute
        (so a windowed or partial fetch can't clobber a full one).
    Valid older snapshots are always preserved; only days beyond the retention
    window are pruned.
    """
    tk = ticker.upper()
    n = len(rows) if rows else 0
    if n < max(1, min_strikes) or spot is None:
        log.warning("chain snapshot %s rejected: incomplete (%d strikes, spot=%s, expiry=%s)",
                    tk, n, spot, expiry)
        return False

    now = _et_now()
    stamp = _snap_stamp(now)
    rid = f"{tk}:{stamp}"
    existing = store.get(CHAIN_COLLECTION, rid)
    if existing and len(existing.get("strikes") or []) > n:
        log.info("chain snapshot %s kept: existing minute has %d strikes >= new %d",
                 rid, len(existing.get("strikes") or []), n)
        return False

    agg = _cheap_aggregates(rows, spot)
    rec = {
        "id": rid,
        "ticker": tk,
        "stamp": stamp,                    # ET minute, e.g. 2026-12-30T14:32
        "date": stamp.split("T")[0],       # ET day, for day-level queries
        "expiry": expiry,
        "spot": agg["spot"],
        "captured_ts": int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000),
        "mode": "live" if settings.live else "mock",
        "aggregates": agg,
        "strikes": [asdict(r) for r in rows],
    }
    if summary:
        rec["summary"] = summary
    try:
        store.put(CHAIN_COLLECTION, rid, rec)
        _prune_history(tk)
        return True
    except Exception as exc:  # pragma: no cover - never let capture break a request
        log.warning("chain snapshot %s failed: %s", rid, exc)
        return False


def require_token(x_access_token: str = Header(None)) -> None:
    """Gate the trades API: the app is a public URL, so writes/reads of the
    server-side blotter require the shared APP_ACCESS_TOKEN."""
    if not settings.app_access_token:
        raise HTTPException(503, "trade storage not configured (set APP_ACCESS_TOKEN)")
    if x_access_token != settings.app_access_token:
        raise HTTPException(401, "invalid access token")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "dashboard.html"))


@app.get("/api/config")
def config() -> JSONResponse:
    return JSONResponse({
        "mode": "live" if settings.live else "mock",
        "tickers": settings.tickers,
        "risk_free_rate": settings.risk_free_rate,
        "fallback_iv": settings.fallback_iv,
        "blend_mode": settings.blend_mode,
        "volume_weight": settings.volume_weight,
        "blend_alpha": settings.blend_alpha,
        "token_configured": bool(settings.token_share_key),
        "store_enabled": bool(settings.app_access_token),
        # DB persistence: whether the SQLite store kept its configured on-disk
        # path (a mounted volume) or fell back to an ephemeral file / memory.
        "db_path": store.path,
        "db_persistent": store.persistent,
        # Automated chain-history collector.
        "collector_enabled": COLLECTOR_ENABLED,
        "collector_tickers": COLLECTOR_TICKERS,
        "collector_interval_sec": COLLECTOR_INTERVAL,
        "chain_min_strikes": CHAIN_MIN_STRIKES,
    })


@app.get("/api/trades", dependencies=[Depends(require_token)])
def trades_list() -> JSONResponse:
    """All tracked credit-spread trades (open + closed), newest first."""
    return JSONResponse({"trades": store.list(CS_COLLECTION)})


@app.put("/api/trades/{trade_id}", dependencies=[Depends(require_token)])
def trades_put(trade_id: str, record: dict = Body(...)) -> JSONResponse:
    """Upsert one trade record (the client owns the shape)."""
    record = dict(record or {})
    record["id"] = trade_id
    return JSONResponse(store.put(CS_COLLECTION, trade_id, record))


@app.delete("/api/trades/{trade_id}", dependencies=[Depends(require_token)])
def trades_delete(trade_id: str) -> JSONResponse:
    return JSONResponse({"deleted": store.delete(CS_COLLECTION, trade_id)})


@app.post("/api/trades/clear", dependencies=[Depends(require_token)])
def trades_clear(status: str = Query("", description="only clear this status; blank = all")) -> JSONResponse:
    n = store.clear(CS_COLLECTION, status or None)
    return JSONResponse({"cleared": n})


@app.get("/api/expiries")
def expiries(ticker: str = Query(..., min_length=1)) -> JSONResponse:
    try:
        exps = provider.get_expirations(ticker)
    except Exception as exc:  # pragma: no cover - network
        log.warning("expiries %s failed: %s", ticker, exc)
        return JSONResponse({"ticker": ticker.upper(), "expiries": [], "error": str(exc)},
                            status_code=502)
    return JSONResponse({"ticker": ticker.upper(), "expiries": exps})


@app.get("/api/net-dealer")
def net_dealer(ticker: str = Query(..., min_length=1),
               expiry: str = Query(..., min_length=8)) -> JSONResponse:
    try:
        rows, spot = provider.get_chain(ticker, expiry, settings.strike_count)
    except Exception as exc:  # pragma: no cover - network
        log.warning("chain %s %s failed: %s", ticker, expiry, exc)
        return JSONResponse({"error": f"chain fetch failed: {exc}"}, status_code=502)

    ty, dte = t_years(expiry)
    result = compute(
        ticker=ticker, expiry=expiry, rows=rows, spot=spot,
        t_years=ty, dte=dte,
        r=settings.risk_free_rate, fallback_iv=settings.fallback_iv,
        volume_weight=settings.volume_weight, blend_mode=settings.blend_mode,
        blend_alpha=settings.blend_alpha,
    )
    payload = asdict(result)
    payload["mode"] = "live" if settings.live else "mock"
    # Derived futures ticker (NQ/ES): note the ETF it came from and the live ratio.
    info = getattr(provider, "info", lambda _t: None)(ticker)
    if info:
        payload["derived_from"] = info["base"]
        payload["ratio"] = info["ratio"]

    # Best option picks for THIS ticker/expiry: contracts that profit most if
    # price pins to C. Side follows the dealer pull (C above spot -> calls).
    side, picks = None, []
    if result.c_target is not None and spot:
        side = "CALL" if result.c_target > spot else "PUT"
        picks = rank_contracts(rows, result.c_target, side, min_gain=0.0, limit=6)
    payload["pick_side"] = side
    payload["picks"] = picks

    # Upgrade the chain-only confidence to the SAME full score the scanner shows:
    # fold in 30d reachability and the top pick's liquidity, so the Calculator and
    # Scanner agree for a given ticker/expiry.
    if result.c_target is not None and spot:
        stats = _range_for(provider, ticker)
        range_conf, _m, _x = classify_range(abs(result.c_target - spot), spot, dte, stats)
        liq_oi = picks[0]["contract_oi"] if picks else None
        expensive_crush = (result.call_crush_pct if result.expensive_side == "CALL"
                           else result.put_crush_pct if result.expensive_side == "PUT" else None)
        score, breakdown = setup_confidence(result.direction_agree, expensive_crush,
                                            result.pin_steepness, range_reach=range_conf,
                                            iv_reach=result.iv_reach, liquidity_oi=liq_oi,
                                            volume_agree=result.volume_agree)
        payload["confidence"] = score
        payload["confidence_breakdown"] = breakdown
        payload["range_conf"] = range_conf
        if stats:
            payload["adr_percent"] = stats.get("adr_percent")
            payload["max_range_percent"] = stats.get("max_range_percent")

    # NOTE: net-dealer fetches only a windowed chain (settings.strike_count), so it
    # does NOT write to chain-history — snapshots must be the full unrestricted
    # chain. History is built by /api/full-chain (unrestricted) and the automated
    # SPY/QQQ collector.
    return JSONResponse(payload)


@app.get("/api/full-chain")
def full_chain(ticker: str = Query(..., min_length=1),
               expiry: str = Query(..., min_length=8),
               strikes: str = Query("", description="N for an ATM window of N strikes; blank/0/all = the full unrestricted chain")
               ) -> JSONResponse:
    """The full live option chain for one ticker/expiry: every strike's call +
    put OI, volume, IV and ask, merged into one row per strike.

    By default returns the UNRESTRICTED chain (every listed strike). Pass
    ``strikes=N`` to get a bounded ATM window of N strikes instead. Also captures
    a per-minute snapshot so /api/chain-history can serve it later.
    """
    s = strikes.strip().lower()
    window = None
    if s and s not in ("0", "all", "full"):
        try:
            window = max(2, int(s))
        except ValueError:
            return JSONResponse({"error": "strikes must be an integer, 0, or 'all'"},
                                status_code=400)
    try:
        if window is None:
            fetch = getattr(provider, "get_full_chain", None)
            rows, spot = (fetch(ticker, expiry) if fetch
                          else provider.get_chain(ticker, expiry, 2000))
        else:
            rows, spot = provider.get_chain(ticker, expiry, window)
    except Exception as exc:  # pragma: no cover - network
        log.warning("full-chain %s %s failed: %s", ticker, expiry, exc)
        return JSONResponse({"error": f"chain fetch failed: {exc}"}, status_code=502)
    if not rows:
        return JSONResponse({"error": "no chain"}, status_code=502)

    strike_rows = [asdict(r) for r in rows]
    # Only the unrestricted chain feeds the history; a windowed fetch must never
    # overwrite a full snapshot (the non-clobber guard also protects this).
    if window is None:
        _snapshot_chain(ticker, expiry, rows, spot)
    payload = {
        "ticker": ticker.upper(), "expiry": expiry,
        "mode": "live" if settings.live else "mock",
        "unrestricted": window is None,
        "spot": round(spot, 4) if spot else None,
        "count": len(strike_rows),
        "strikes": strike_rows,
    }
    info = getattr(provider, "info", lambda _t: None)(ticker)
    if info:
        payload["derived_from"] = info["base"]
        payload["ratio"] = info["ratio"]
    return JSONResponse(payload)


def _history_stamps(tk: str):
    """All stored snapshot stamps for a ticker (ISO minute or legacy date)."""
    return [i.split(":", 1)[1] for i in store.list_ids(CHAIN_COLLECTION, tk + ":")]


@app.get("/api/chain-history")
def chain_history(
        ticker: str = Query(..., min_length=1),
        at: str = Query("", description="exact snapshot stamp YYYY-MM-DDTHH:MM (ET) to fetch its full chain"),
        date: str = Query("", description="YYYY-MM-DD (ET): return that day's intraday time-series index"),
        ) -> JSONResponse:
    """Stored option-chain snapshots for ``ticker``, captured per minute whenever
    its chain is fetched (/api/full-chain or /api/net-dealer).

    - no params            -> the latest full snapshot (strikes + aggregates)
    - at=<YYYY-MM-DDTHH:MM> -> that exact minute's full snapshot
    - date=<YYYY-MM-DD>     -> that day's minute-by-minute time-series: one light
                              row per snapshot (stamp, spot, OI/vol aggregates,
                              and the dealer summary when present), plus the list
                              of stamps to fetch individually via ``at``.

    Every response also carries ``available_dates`` and ``available_stamps``.
    """
    tk = ticker.upper()
    stamps = _history_stamps(tk)
    if not stamps:
        return JSONResponse({"ticker": tk, "available_dates": [], "available_stamps": [],
                             "error": "no snapshots captured for this ticker yet"},
                            status_code=404)
    dates = sorted({s.split("T")[0] for s in stamps})

    # A specific minute (or legacy date key) -> the full snapshot.
    want = at.strip()
    if want:
        rec = store.get(CHAIN_COLLECTION, f"{tk}:{want}")
        if not rec:
            return JSONResponse({"ticker": tk, "at": want, "available_stamps": stamps,
                                 "available_dates": dates,
                                 "error": "no snapshot at that stamp"}, status_code=404)
        rec["available_dates"] = dates
        return JSONResponse(rec)

    # A day -> the intraday time-series index (light rows, no strikes).
    day = date.strip()
    if day:
        day_stamps = [s for s in stamps if s.split("T")[0] == day]
        if not day_stamps:
            return JSONResponse({"ticker": tk, "date": day, "available_dates": dates,
                                 "available_stamps": stamps,
                                 "error": "no snapshots for that date"}, status_code=404)
        series = []
        for s in day_stamps:
            rec = store.get(CHAIN_COLLECTION, f"{tk}:{s}")
            if not rec:
                continue
            row = {"stamp": rec.get("stamp", s), "expiry": rec.get("expiry"),
                   "spot": rec.get("spot"), **(rec.get("aggregates") or {})}
            if rec.get("summary"):
                row["summary"] = rec["summary"]
            series.append(row)
        return JSONResponse({"ticker": tk, "date": day, "count": len(series),
                             "stamps": day_stamps, "series": series,
                             "available_dates": dates, "available_stamps": stamps})

    # Default -> the latest full snapshot.
    rec = store.get(CHAIN_COLLECTION, f"{tk}:{stamps[-1]}")
    if not rec:
        return JSONResponse({"ticker": tk, "available_dates": dates,
                             "available_stamps": stamps,
                             "error": "latest snapshot unreadable"}, status_code=404)
    rec["available_dates"] = dates
    rec["available_stamps"] = stamps
    return JSONResponse(rec)


@app.get("/api/iv-walls")
def iv_walls(ticker: str = Query(..., min_length=1),
             expiry: str = Query(..., min_length=8)) -> JSONResponse:
    """IV-smile kinks (IV walls) for a ticker/expiry, plus a TradingView Pine
    indicator + paste-ready levels CSV to map the lower/upper walls on a chart."""
    try:
        rows, spot = provider.get_chain(ticker, expiry, settings.strike_count)
    except Exception as exc:  # pragma: no cover - network
        log.warning("iv-walls %s %s failed: %s", ticker, expiry, exc)
        return JSONResponse({"error": f"chain fetch failed: {exc}"}, status_code=502)
    if not rows:
        return JSONResponse({"error": "no chain"}, status_code=502)

    walls = detect_iv_walls(rows, spot)
    csv = levels_csv(walls)
    label = f"{ticker.upper()} {expiry}"
    payload = {
        "ticker": ticker.upper(), "expiry": expiry,
        "mode": "live" if settings.live else "mock",
        **walls, "levels_csv": csv, "pine": pine_script(csv, label),
    }
    info = getattr(provider, "info", lambda _t: None)(ticker)
    if info:
        payload["derived_from"] = info["base"]
        payload["ratio"] = info["ratio"]
    return JSONResponse(payload)


def _resolve_expiry(exps, want: str):
    """Pick the expiry to use for a ticker: exact match if listed, else the
    nearest expiry on/after the requested date, else the latest available."""
    if not exps:
        return None, False
    if want in exps:
        return want, True
    after = [e for e in exps if e >= want]
    return (after[0] if after else exps[-1]), False


@app.get("/api/iv-walls-batch")
def iv_walls_batch(expiry: str = Query(..., min_length=8),
                   tickers: str = Query("", description="comma list; blank = top-10 mega caps")) -> JSONResponse:
    """IV walls + paste-ready levels for many tickers at one expiry date.

    Each ticker resolves the requested date to its own nearest available expiry.
    Returns one row per ticker (walls + levels_csv) plus a single generic Pine
    indicator to paste once; set each chart's levels from its row.
    """
    from concurrent.futures import ThreadPoolExecutor
    from app.universe import IVLEVELS_DEFAULT

    syms = [t.strip().upper() for t in tickers.split(",") if t.strip()] or IVLEVELS_DEFAULT
    syms = syms[:25]

    def work(sym):
        try:
            exps = provider.get_expirations(sym)
            used, exact = _resolve_expiry(exps, expiry)
            if not used:
                return {"ticker": sym, "error": "no expiries"}
            rows, spot = provider.get_chain(sym, used, settings.strike_count)
            if not rows:
                return {"ticker": sym, "used_expiry": used, "error": "no chain"}
            walls = detect_iv_walls(rows, spot)
            out = {"ticker": sym, "requested_expiry": expiry, "used_expiry": used,
                   "exact": exact, **walls, "levels_csv": levels_csv(walls)}
            info = getattr(provider, "info", lambda _t: None)(sym)
            if info:
                out["derived_from"] = info["base"]
                out["ratio"] = info["ratio"]
            return out
        except Exception as exc:  # pragma: no cover - network
            log.warning("iv-walls-batch %s %s failed: %s", sym, expiry, exc)
            return {"ticker": sym, "error": str(exc)}

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(work, syms))

    bulk = bulk_levels(results)  # TICKER:csv;... for every ticker that has levels
    return JSONResponse({
        "expiry": expiry, "mode": "live" if settings.live else "mock",
        "count": sum(1 for r in results if not r.get("error")),
        "results": results,
        "bulk": bulk,
        "pine": pine_multi_script(bulk, f"all tickers · {expiry}"),
    })


# Same-day / next-session scopes: (expiry slots to fetch, max trading sessions).
_DTE_MAP = {"0": ([0], 0), "1": ([0, 1], 1)}

# The SPX index option symbol Schwab recognises (the ETF SPY carries the OI map).
SPX_SYMBOL = "$SPX"
SPY_SYMBOL = "SPY"


@app.get("/api/spx-trade")
def spx_trade(expiry: str = Query("", description="0DTE expiry; blank = nearest (today)")
              ) -> JSONResponse:
    """A 0DTE SPX trade plan computed natively on the live ``$SPX`` chain.

    SPX same-day options report ~zero resting OI but enormous VOLUME — that live
    volume is the intraday dealer inventory the framework blends in, so C, the
    walls, max-pain and the centroids are all computed straight off the SPX
    volume (no SPY, no ×10 basis). Read-only analysis — a plan, never an order.
    """
    try:
        exp = expiry.strip()
        if not exp:
            exps = provider.get_expirations(SPX_SYMBOL) or provider.get_expirations(SPY_SYMBOL)
            if not exps:
                return JSONResponse({"error": "no SPX expirations available"}, status_code=502)
            exp = exps[0]
        spx_rows, spx_spot = provider.get_chain(SPX_SYMBOL, exp, settings.strike_count)
    except Exception as exc:  # pragma: no cover - network
        log.warning("spx-trade %s failed: %s", expiry, exc)
        return JSONResponse({"error": f"chain fetch failed: {exc}"}, status_code=502)

    if not spx_rows or not spx_spot:
        return JSONResponse({"error": "SPX chain unavailable"}, status_code=502)

    ty, dte = t_years(exp)
    res = compute(SPX_SYMBOL, exp, spx_rows, spx_spot, ty, dte,
                  r=settings.risk_free_rate, fallback_iv=settings.fallback_iv,
                  volume_weight=settings.volume_weight, blend_mode=settings.blend_mode,
                  blend_alpha=settings.blend_alpha)
    if res.c_target is None:
        return JSONResponse({"error": "could not solve C on SPX"}, status_code=502)

    # SPX 0DTE carries ~zero resting OI, so the OI-based walls / max-pain come
    # back blind. Recompute them from live VOLUME (the real intraday inventory).
    if not res.total_call_oi and not res.total_put_oi:
        res.call_wall = peak_volume_strike(spx_rows, "call")
        res.put_wall = peak_volume_strike(spx_rows, "put")
        res.max_pain = max_pain_volume(spx_rows)

    try:
        sess = sessions_to_expiry(dt.date.fromisoformat(exp))
    except (ValueError, TypeError):
        sess = None

    plan = assemble_plan(res, spx_spot, spx_rows, exp, dte, ty, sess,
                         min_ask=settings.scan_min_ask,
                         mode="live" if settings.live else "mock")
    return JSONResponse(plan)


@app.get("/api/weekly-map")
def weekly_map(ticker: str = Query(..., min_length=1)) -> JSONResponse:
    """Dealer levels (C / LongAvg / ShortAvg / walls) for each daily expiry across
    the week — the Daily Map term structure."""
    try:
        chains = provider.get_week_chains(ticker, settings.map_max_days,
                                          settings.map_max_expiries, settings.strike_count)
    except Exception as exc:  # pragma: no cover - network
        log.warning("weekly-map %s failed: %s", ticker, exc)
        return JSONResponse({"error": f"chain fetch failed: {exc}"}, status_code=502)

    spot = None
    entries = []
    for expiry, rows, s in chains:
        if not rows or not s:
            continue
        spot = spot or s
        ty, dte = t_years(expiry)
        res = compute(ticker, expiry, rows, s, ty, dte,
                      r=settings.risk_free_rate, fallback_iv=settings.fallback_iv,
                      volume_weight=settings.volume_weight, blend_mode=settings.blend_mode,
                      blend_alpha=settings.blend_alpha)
        if res.c_target is None:
            continue
        try:
            sess = sessions_to_expiry(dt.date.fromisoformat(expiry))
        except (ValueError, TypeError):
            sess = None
        entries.append({
            "expiry": expiry, "dte": round(dte, 2), "sessions": sess,
            "c_target": res.c_target, "long_avg": res.long_avg, "short_avg": res.short_avg,
            "call_wall": res.call_wall, "put_wall": res.put_wall, "max_pain": res.max_pain,
            "sweet_spot_low": res.sweet_spot_low, "sweet_spot_high": res.sweet_spot_high,
            "crush_direction": res.crush_direction, "trade_side": res.trade_side,
            "confidence": res.confidence,
        })
    return JSONResponse({"ticker": ticker.upper(),
                         "spot": round(spot, 2) if spot else None,
                         "mode": "live" if settings.live else "mock",
                         "expiries": entries})


@app.get("/api/scan")
def scan(refresh: bool = Query(False, description="bypass the short-lived cache"),
         range_filter: bool = Query(None, description="override the 30d range achievability filter"),
         dte: str = Query("1", description="expiry scope: 0 = same-day (0DTE), 1 = same/next trading session (<=1DTE)")
         ) -> JSONResponse:
    """Rank the curated liquid universe by projected option %-gain to the C pin.

    Only same-day (0DTE) and next-trading-session (1DTE) expirations are surfaced
    (``dte``); the session count is holiday- and weekend-aware. By default only
    surfaces tickers whose move to C is within their proven ~30-day range
    (Biggjuann/Range methodology); pass range_filter=false to see all.
    """
    weeks, max_sessions = _DTE_MAP.get((dte or "1").strip(), ([0, 1], 1))
    try:
        payload = run_scan(provider, use_cache=not refresh, range_filter=range_filter,
                           weeks=weeks, max_sessions=max_sessions)
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("scan failed: %s", exc)
        return JSONResponse({"error": f"scan failed: {exc}"}, status_code=502)
    return JSONResponse(payload)


@app.get("/api/wall-scan")
def wall_scan_endpoint(
        refresh: bool = Query(False, description="bypass the short-lived cache"),
        within: float = Query(None, ge=0.0, le=0.2,
                              description="'at the wall' band as a fraction of spot (0.01 = 1%)")
        ) -> JSONResponse:
    """Rank the curated universe by how close spot sits to its nearest OI wall.

    Surfaces the pin setups the strategy keys on: price parked at the call wall
    (dealers pull DOWN → puts) or the put wall (pull UP → calls) on the nearest
    expiry. ``within`` sets the 'at the wall' band (default from config).
    """
    try:
        payload = wall_scan(provider, within_pct=within, use_cache=not refresh)
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("wall-scan failed: %s", exc)
        return JSONResponse({"error": f"wall scan failed: {exc}"}, status_code=502)
    return JSONResponse(payload)


def _cs_session() -> dict:
    """RTH + force-close state for the credit-spread rule: all trades are RTH
    only and closed ``cs_force_close_min`` before the session close (5 →
    2:55pm CT / 3:55pm ET). DST- and holiday-aware via eod_state."""
    e = eod_state()
    flags = session_flags(e["is_open"], e["minutes_to_close"], settings.cs_force_close_min)
    return {
        **flags,
        "trading_day": e["trading_day"], "after_close": e["after_close"],
        "minutes_to_close": e["minutes_to_close"],
        "now_et": e["now_et"], "close_et": e["close_et"],
    }


@app.get("/api/credit-spread")
def credit_spread(
        ticker: str = Query(..., min_length=1),
        cw_low: float = Query(...), cw_high: float = Query(...),
        pw_low: float = Query(...), pw_high: float = Query(...),
        expiry: str = Query("", description="blank = nearest expiry")) -> JSONResponse:
    """Evaluate the put + call IV-wall credit spreads for one ticker.

    The caller supplies the ticker's call/put IV-wall bands; this finds the
    width-wide legs off the live chain, prices the net credit, and raises the
    WAIT / WATCH / ENTER / STOP signals. Read-only monitor — never routes orders.
    """
    try:
        exp = expiry.strip()
        if not exp:
            exps = provider.get_expirations(ticker)
            if not exps:
                return JSONResponse({"ticker": ticker.upper(), "error": "no expirations"},
                                    status_code=502)
            exp = exps[0]
        rows, spot = provider.get_chain(ticker, exp, settings.strike_count)
    except Exception as exc:  # pragma: no cover - network
        log.warning("credit-spread %s failed: %s", ticker, exc)
        return JSONResponse({"ticker": ticker.upper(), "error": f"chain fetch failed: {exc}"},
                            status_code=502)
    if not rows or not spot:
        return JSONResponse({"ticker": ticker.upper(), "error": "chain unavailable"},
                            status_code=502)

    try:
        sess = sessions_to_expiry(dt.date.fromisoformat(exp))
    except (ValueError, TypeError):
        sess = None
    _ty, dte = t_years(exp)
    # Stop fires on the latest 15-minute candle close beyond the wall.
    try:
        c15 = provider.latest_15m_close(ticker)
    except Exception:  # pragma: no cover - network
        c15 = None
    spreads = evaluate_ticker(rows, spot, cw_low, cw_high, pw_low, pw_high,
                              settings.cs_width, settings.cs_enter_credit,
                              settings.cs_take_profit, settings.cs_contracts,
                              candle_close=c15)
    return JSONResponse({
        "ticker": ticker.upper(), "expiry": exp, "dte": round(dte, 2), "sessions": sess,
        "spot": round(spot, 2), "candle_close": round(c15, 2) if c15 else None,
        "mode": "live" if settings.live else "mock",
        "session": _cs_session(),
        **spreads,
    })


# ---------------------------------------------------------------------------
# Automated chain-history collector
#
# A background thread that, during regular trading hours, captures the FULL
# unrestricted chain for a fixed set of liquid tickers (SPY, QQQ) at the correct
# trading-day expiry, once per interval. It validates every fetch, retries
# transient failures, and only writes complete snapshots — so history fills in
# automatically and never with the empty/partial records we saw before.
# ---------------------------------------------------------------------------
def _env_flag(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


COLLECTOR_ENABLED = _env_flag("CHAIN_COLLECTOR", "1")
COLLECTOR_TICKERS = [t.strip().upper() for t in
                     os.getenv("CHAIN_COLLECTOR_TICKERS", "SPY,QQQ").split(",") if t.strip()]
COLLECTOR_INTERVAL = max(30, int(os.getenv("CHAIN_COLLECTOR_INTERVAL", "60")))
COLLECTOR_RETRIES = max(1, int(os.getenv("CHAIN_COLLECTOR_RETRIES", "3")))
COLLECTOR_RTH_ONLY = _env_flag("CHAIN_COLLECTOR_RTH_ONLY", "1")
_collector_thread = None


def _collect_one(tk: str) -> bool:
    """Capture one full-chain snapshot for ``tk`` at the current trading-day
    expiry, with retries. Returns True if a complete snapshot was stored."""
    today = _et_now().date().isoformat()
    last = ""
    for attempt in range(1, COLLECTOR_RETRIES + 1):
        try:
            exps = provider.get_expirations(tk)
            used, _exact = _resolve_expiry(exps, today)   # correct trading-day expiry
            if not used:
                last = "no expirations"
                raise ValueError(last)
            fetch = getattr(provider, "get_full_chain", None)
            rows, spot = (fetch(tk, used) if fetch
                          else provider.get_chain(tk, used, 2000))
            if not rows or spot is None or len(rows) < CHAIN_MIN_STRIKES:
                last = f"incomplete ({len(rows) if rows else 0} strikes, spot={spot})"
                raise ValueError(last)
            # A full positioning summary so the intraday series carries dealer metrics.
            ty, dte = t_years(used)
            summary = None
            try:
                res = compute(tk, used, rows, spot, ty, dte,
                              r=settings.risk_free_rate, fallback_iv=settings.fallback_iv,
                              volume_weight=settings.volume_weight, blend_mode=settings.blend_mode,
                              blend_alpha=settings.blend_alpha)
                summary = {
                    "c_target": res.c_target, "max_pain": res.max_pain,
                    "call_wall": res.call_wall, "put_wall": res.put_wall,
                    "long_avg": res.long_avg, "short_avg": res.short_avg,
                    "atm_iv": res.atm_iv, "expected_move": res.expected_move,
                    "trade_side": res.trade_side, "crush_direction": res.crush_direction,
                }
            except Exception as exc:  # summary is best-effort; the chain still stores
                log.warning("collector %s summary failed: %s", tk, exc)
            if _snapshot_chain(tk, used, rows, spot, summary=summary,
                               min_strikes=CHAIN_MIN_STRIKES):
                log.info("collector captured %s %s (%d strikes)", tk, used, len(rows))
                return True
            last = "rejected by snapshot guard"
        except Exception as exc:  # pragma: no cover - network/runtime
            last = str(exc)
            log.warning("collector %s attempt %d/%d failed: %s",
                        tk, attempt, COLLECTOR_RETRIES, last)
            time.sleep(min(5, attempt))
    log.warning("collector %s gave up after %d attempts: %s", tk, COLLECTOR_RETRIES, last)
    return False


def _collector_loop() -> None:  # pragma: no cover - timing/network loop
    log.info("chain collector started: tickers=%s interval=%ss rth_only=%s",
             COLLECTOR_TICKERS, COLLECTOR_INTERVAL, COLLECTOR_RTH_ONLY)
    while True:
        try:
            open_now = True
            if COLLECTOR_RTH_ONLY:
                try:
                    open_now = bool(eod_state()["is_open"])
                except Exception:
                    open_now = True
            if open_now:
                for tk in COLLECTOR_TICKERS:
                    _collect_one(tk)
        except Exception as exc:
            log.warning("chain collector tick failed: %s", exc)
        time.sleep(COLLECTOR_INTERVAL)


def _sweep_invalid_snapshots() -> int:
    """One-time cleanup of records left by earlier builds. Deletes:
      * empty snapshots (zero strikes);
      * a core-ticker (SPY/QQQ) snapshot below the min-strike floor;
      * a legacy per-day record (no minute stamp / no aggregates) once a proper
        minute snapshot exists for that same ticker and day.
    A day that has ONLY a legacy record is preserved (it is the sole history for
    that day)."""
    removed = 0
    try:
        ids = store.list_ids(CHAIN_COLLECTION)
        # (ticker, day) pairs that already have a real per-minute snapshot.
        minute_days = set()
        for rid in ids:
            tk, _, stamp = rid.partition(":")
            if "T" in stamp:
                minute_days.add((tk, stamp.split("T")[0]))
        for rid in ids:
            rec = store.get(CHAIN_COLLECTION, rid)
            if rec is None:
                continue
            tk = rec.get("ticker") or rid.partition(":")[0]
            stamp = rec.get("stamp") or rid.partition(":")[2]
            n = len(rec.get("strikes") or [])
            legacy = "T" not in stamp
            superseded = legacy and (tk, stamp.split("T")[0]) in minute_days
            bad = (n == 0) or (tk in COLLECTOR_TICKERS and n < CHAIN_MIN_STRIKES) or superseded
            if bad:
                store.delete(CHAIN_COLLECTION, rid)
                removed += 1
                log.info("swept snapshot %s (%d strikes, legacy=%s, superseded=%s)",
                         rid, n, legacy, superseded)
    except Exception as exc:  # pragma: no cover - defensive
        log.warning("snapshot sweep failed: %s", exc)
    if removed:
        log.info("snapshot sweep removed %d record(s)", removed)
    return removed


@app.on_event("startup")
def _on_startup() -> None:  # pragma: no cover - exercised only on a real boot
    _sweep_invalid_snapshots()
    global _collector_thread
    if COLLECTOR_ENABLED and _collector_thread is None:
        _collector_thread = threading.Thread(target=_collector_loop,
                                              name="chain-collector", daemon=True)
        _collector_thread.start()
    elif not COLLECTOR_ENABLED:
        log.info("chain collector disabled (CHAIN_COLLECTOR=0)")


def main() -> None:
    import uvicorn
    log.info("Net Dealer Target calculator on %s:%s (mode=%s)",
             settings.host, settings.port, "live" if settings.live else "mock")
    uvicorn.run(app, host=settings.host, port=settings.port)
