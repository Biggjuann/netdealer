"""IV-wall detection: strikes where the IV smile kinks.

A smooth skew rises/falls monotonically with strike. Two kinds of local kink mark
concentrated option positioning:

* an **IV floor** — a strike whose IV dips to a local *low* (a valley in the
  smile). Low IV = cheap optionality / concentrated supply, which tends to act as
  a price magnet. These are the primary *IV walls*.
* an **IV spike** — a strike whose IV pokes to a local *high* (a peak). High IV =
  net demand / hedging pressure, which tends to repel price.

To find these robustly we work on a *smoothed* copy of the smile (a centered
moving average), so a single-strike wiggle can't be mistaken for the turn. The
**turning point** of a large smile — the vertex where IV stops falling and starts
rising — is the floor; we rank floors by how low that smoothed vertex sits (the
deepest turn wins) and spikes by how high, prominence breaking ties, then snap
each to the true raw strike at the vertex. We report the floor and the spike on
each side of spot, each as a strike zone with its peak strike + IV, ready to plot
in TradingView.
"""
from __future__ import annotations

from typing import List, Optional


def _rep_iv(row) -> Optional[float]:
    ivs = [x for x in (row.call_iv, row.put_iv) if x and x > 0]
    return sum(ivs) / len(ivs) if ivs else None


def _smooth(ivs: List[float], k: int) -> List[float]:
    """Centered moving average (±k strikes). Flattens single-strike noise so we
    find the *turning point* of the smile, not a one-strike wiggle."""
    n = len(ivs)
    out = []
    for i in range(n):
        lo, hi = max(0, i - k), min(n - 1, i + k)
        out.append(sum(ivs[lo:hi + 1]) / (hi - lo + 1))
    return out


def _prominent(strikes: List[float], ivs: List[float], spot: Optional[float],
               window: int, min_prom: float, want_min: bool, smooth: int = 2) -> tuple:
    """Find the smile's turning points (floors if ``want_min`` else spikes).

    A large IV smile is U-shaped: its *turning point* (vertex) is the strike
    where IV stops falling and starts rising — that is the wall. We detect
    extrema on a SMOOTHED copy of the smile so a single-strike wiggle can't be
    mistaken for the turn, then snap each to the true raw strike at the vertex.
    Returns ``(lower, upper, all)``, ranked by the smoothed IV level (floors =
    lowest / deepest turn, spikes = highest), prominence breaking ties.
    """
    n = len(ivs)
    if n < 3:
        return None, None, []
    siv = _smooth(ivs, smooth)
    found = []
    i = 1
    while i < n - 1:
        if want_min:
            is_ext = (siv[i] <= siv[i - 1] and siv[i] <= siv[i + 1]
                      and (siv[i] < siv[i - 1] or siv[i] < siv[i + 1]))
        else:
            is_ext = (siv[i] >= siv[i - 1] and siv[i] >= siv[i + 1]
                      and (siv[i] > siv[i - 1] or siv[i] > siv[i + 1]))
        if not is_ext:
            i += 1
            continue
        lo = max(0, i - window)
        hi = min(n - 1, i + window)
        if want_min:
            left = max(siv[lo:i]) if i > lo else siv[i]
            right = max(siv[i + 1:hi + 1]) if hi > i else siv[i]
            prom = min(left, right) - siv[i]
        else:
            left = min(siv[lo:i]) if i > lo else siv[i]
            right = min(siv[i + 1:hi + 1]) if hi > i else siv[i]
            prom = siv[i] - max(left, right)
        if prom < min_prom:
            i += 1
            continue
        # Snap the smoothed vertex to the true raw extremum strike nearby.
        a0, b0 = max(0, i - smooth), min(n - 1, i + smooth)
        j = (min if want_min else max)(range(a0, b0 + 1), key=lambda t: ivs[t])
        # Raw-IV zone around the vertex, then widen to >=3 strikes for shading.
        tol = min(prom * 0.33, 0.006)
        a = j
        while a - 1 >= 0 and (ivs[a - 1] <= ivs[j] + tol if want_min
                              else ivs[a - 1] >= ivs[j] - tol):
            a -= 1
        b = j
        while b + 1 < n and (ivs[b + 1] <= ivs[j] + tol if want_min
                             else ivs[b + 1] >= ivs[j] - tol):
            b += 1
        true_span = b - a
        if want_min:
            kind = "dip" if true_span <= 2 else "floor"
        else:
            kind = "spike" if true_span <= 2 else "peak"
        a = min(a, max(0, j - 1))
        b = max(b, min(n - 1, j + 1))
        found.append({
            "low": round(strikes[a], 2), "high": round(strikes[b], 2),
            "peak": round(strikes[j], 2), "peak_iv": round(ivs[j], 4),
            "strength": round(prom, 4), "kind": kind, "_rank": siv[i],
        })
        i = max(b, b0) + 1

    # Rank by the SMOOTHED IV level (the depth of the turn): floors = lowest,
    # spikes = highest. Prominence breaks ties.
    if want_min:
        found.sort(key=lambda f: (f["_rank"], -f["strength"]))
    else:
        found.sort(key=lambda f: (-f["_rank"], -f["strength"]))
    lower = upper = None
    if spot:
        lower = next((f for f in found if f["peak"] < spot), None)
        upper = next((f for f in found if f["peak"] >= spot), None)
    for f in found:
        f.pop("_rank", None)
    return lower, upper, found


def detect_iv_walls(rows, spot: Optional[float], window: int = 6,
                    min_prom: float = 0.004, max_per_side: int = 3) -> dict:
    """Detect IV floors (walls) and IV spikes, split into lower / upper on each.

    Returns a dict with two layers:
      * ``lower`` / ``upper`` / ``anomalies`` — IV *floors* (valleys, supply /
        price magnets). These are the primary walls.
      * ``lower_spike`` / ``upper_spike`` / ``spikes`` — IV *spikes* (peaks,
        demand / hedging walls).
    Each entry is a strike zone {low, high, peak, peak_iv, strength, kind}.
    """
    pts = sorted(((r.strike, _rep_iv(r)) for r in rows if _rep_iv(r)), key=lambda p: p[0])
    empty = {"lower": None, "upper": None, "anomalies": [],
             "lower_spike": None, "upper_spike": None, "spikes": [],
             "spot": round(spot, 2) if spot else None}
    if len(pts) < 5:
        return empty

    strikes = [p[0] for p in pts]
    ivs = [p[1] for p in pts]

    f_lo, f_up, floors = _prominent(strikes, ivs, spot, window, min_prom, want_min=True)
    s_lo, s_up, spikes = _prominent(strikes, ivs, spot, window, min_prom, want_min=False)

    return {
        "lower": f_lo, "upper": f_up, "anomalies": floors[:2 * max_per_side],
        "lower_spike": s_lo, "upper_spike": s_up, "spikes": spikes[:2 * max_per_side],
        "spot": round(spot, 2) if spot else None,
    }


def levels_csv(walls: dict) -> str:
    """Compact CSV the Pine indicator parses (17 fields, blank = absent):

      0-3   upper floor:  upLo,upHi,upPeak,upIV%
      4-7   lower floor:  loLo,loHi,loPeak,loIV%
      8-11  upper spike:  suLo,suHi,suPeak,suIV%
      12-15 lower spike:  slLo,slHi,slPeak,slIV%
      16    spot
    """
    def fld(v):
        return "" if v is None else f"{v:g}"

    def zone(w):
        if not w:
            return ["", "", "", ""]
        return [fld(w["low"]), fld(w["high"]), fld(w["peak"]),
                fld(round(w["peak_iv"] * 100, 1))]

    parts = (zone(walls.get("upper")) + zone(walls.get("lower"))
             + zone(walls.get("upper_spike")) + zone(walls.get("lower_spike"))
             + [fld(walls.get("spot"))])
    return ",".join(parts)


# TradingView Pine v5 indicator. The computed levels are baked into the default
# of the `lv` input (CSV), so the script is self-contained — paste it once; to
# refresh, paste a new CSV into the indicator's "IV-wall levels" setting.
_PINE = '''//@version=5
indicator("Net Dealer IV Walls", "IV Walls", overlay=true, max_lines_count=60, max_labels_count=20)
// Levels from the Net Dealer app ({label}).
// CSV = upFloor(lo,hi,peak,iv), loFloor(4), upSpike(4), loSpike(4), spot
lv     = input.string("{csv}", "IV-wall levels")
upCol  = input.color(color.red,    "Upper IV wall (floor)")
loCol  = input.color(color.green,  "Lower IV wall (floor)")
spkCol = input.color(color.orange, "IV spikes (demand)")
spCol  = input.color(color.gray,   "Spot")
upFill  = input.color(color.new(color.red, 72),    "Upper wall shade")
loFill  = input.color(color.new(color.green, 72),  "Lower wall shade")
spkFill = input.color(color.new(color.orange, 78), "Spike shade")
showSpk = input.bool(true, "Show IV spikes")
shade  = input.bool(true, "Shade zones")
labOff = input.int(10, "Label offset (bars)", minval=0)

num(arr, i) =>
    i < array.size(arr) ? str.tonumber(array.get(arr, i)) : na

var line[]     L = array.new_line()
var label[]    B = array.new_label()
var linefill[] F = array.new_linefill()

clearAll() =>
    for x in L
        line.delete(x)
    array.clear(L)
    for x in B
        label.delete(x)
    array.clear(B)
    for x in F
        linefill.delete(x)
    array.clear(F)

drawWall(lo, hi, pk, iv, col, fillCol, name, sty, x1, x2, xl) =>
    if not na(pk)
        array.push(L, line.new(x1, pk, x2, pk, extend=extend.both, color=col, width=2, style=sty))
        txt = name + (na(iv) ? "" : "  " + str.tostring(iv, "#.#") + "%")
        array.push(B, label.new(xl, pk, txt, style=label.style_label_left, color=color.new(col, 80), textcolor=col, size=size.small))
        if shade and not na(lo) and not na(hi) and lo != hi
            e1 = line.new(x1, math.min(lo, hi), x2, math.min(lo, hi), extend=extend.both, color=color.new(col, 100))
            e2 = line.new(x1, math.max(lo, hi), x2, math.max(lo, hi), extend=extend.both, color=color.new(col, 100))
            array.push(L, e1)
            array.push(L, e2)
            array.push(F, linefill.new(e1, e2, fillCol))

if barstate.islast
    a  = str.split(lv, ",")
    x1 = bar_index - 1
    x2 = bar_index
    xl = bar_index + labOff
    clearAll()
    drawWall(num(a, 0), num(a, 1), num(a, 2), num(a, 3), upCol, upFill, "Upper IV wall", line.style_solid, x1, x2, xl)
    drawWall(num(a, 4), num(a, 5), num(a, 6), num(a, 7), loCol, loFill, "Lower IV wall", line.style_solid, x1, x2, xl)
    if showSpk
        drawWall(num(a, 8),  num(a, 9),  num(a, 10), num(a, 11), spkCol, spkFill, "Upper IV spike", line.style_dotted, x1, x2, xl)
        drawWall(num(a, 12), num(a, 13), num(a, 14), num(a, 15), spkCol, spkFill, "Lower IV spike", line.style_dotted, x1, x2, xl)
    sp = num(a, 16)
    if not na(sp)
        array.push(L, line.new(x1, sp, x2, sp, extend=extend.both, color=spCol, style=line.style_dashed))
'''


def pine_script(csv: str, label: str = "") -> str:
    """Full Pine v5 indicator source with the levels baked into the input default."""
    return _PINE.replace("{csv}", csv).replace("{label}", label)


def bulk_levels(results) -> str:
    """Pack many tickers' levels into one blob the multi-ticker Pine parses:
    ``TICKER:17csv;TICKER:17csv;...`` — only tickers that actually have levels."""
    segs = []
    for r in results:
        if r.get("error"):
            continue
        csv = r.get("levels_csv") or ""
        if any(ch.isdigit() for ch in csv):
            # Ticker MUST be upper-case: TradingView's syminfo.ticker is upper,
            # and the indicator matches the blob key against it.
            segs.append(f"{str(r['ticker']).upper()}:{csv}")
    return ";".join(segs)


# Multi-ticker Pine v5 indicator: one blob holds every ticker's levels, and the
# indicator auto-selects the chart's own ticker via `syminfo.ticker`. Paste it
# once; add it to any chart and it draws that symbol's walls. To refresh, paste a
# new blob into the "IV-wall levels (all tickers)" setting.
_PINE_MULTI = '''//@version=5
indicator("Net Dealer IV Walls", "IV Walls", overlay=true, max_lines_count=60, max_labels_count=20)
// Multi-ticker levels from the Net Dealer app ({label}).
// Format: TICKER:17-field-csv;TICKER:17-field-csv;...  Auto-picks the chart ticker.
blob     = input.string("{bulk}", "IV-wall levels (all tickers)")
upCol    = input.color(color.red,    "Upper IV wall (floor)")
loCol    = input.color(color.green,  "Lower IV wall (floor)")
spkCol   = input.color(color.orange, "IV spikes (demand)")
spCol    = input.color(color.gray,   "Spot")
upFill   = input.color(color.new(color.red, 72),    "Upper wall shade")
loFill   = input.color(color.new(color.green, 72),  "Lower wall shade")
spkFill  = input.color(color.new(color.orange, 78), "Spike shade")
showSpk  = input.bool(true, "Show IV spikes")
shade    = input.bool(true, "Shade zones")
showMiss = input.bool(true, "Note when ticker has no levels")
labOff   = input.int(10, "Label offset (bars)", minval=0)

num(arr, i) =>
    i < array.size(arr) ? str.tonumber(array.get(arr, i)) : na

levelsFor(tk) =>
    out = ""
    utk = str.upper(tk)
    for s in str.split(blob, ";")
        kv = str.split(s, ":")
        if array.size(kv) == 2 and out == ""
            sym = str.upper(array.get(kv, 0))
            if utk == sym or str.startswith(utk, sym)
                out := array.get(kv, 1)
    out

var line[]     L = array.new_line()
var label[]    B = array.new_label()
var linefill[] F = array.new_linefill()

clearAll() =>
    for x in L
        line.delete(x)
    array.clear(L)
    for x in B
        label.delete(x)
    array.clear(B)
    for x in F
        linefill.delete(x)
    array.clear(F)

drawWall(lo, hi, pk, iv, col, fillCol, name, sty, x1, x2, xl) =>
    if not na(pk)
        array.push(L, line.new(x1, pk, x2, pk, extend=extend.both, color=col, width=2, style=sty))
        txt = name + (na(iv) ? "" : "  " + str.tostring(iv, "#.#") + "%")
        array.push(B, label.new(xl, pk, txt, style=label.style_label_left, color=color.new(col, 80), textcolor=col, size=size.small))
        if shade and not na(lo) and not na(hi) and lo != hi
            e1 = line.new(x1, math.min(lo, hi), x2, math.min(lo, hi), extend=extend.both, color=color.new(col, 100))
            e2 = line.new(x1, math.max(lo, hi), x2, math.max(lo, hi), extend=extend.both, color=color.new(col, 100))
            array.push(L, e1)
            array.push(L, e2)
            array.push(F, linefill.new(e1, e2, fillCol))

if barstate.islast
    csv = levelsFor(syminfo.ticker)
    clearAll()
    if csv == ""
        if showMiss
            array.push(B, label.new(bar_index, close, "IV Walls: no levels for " + syminfo.ticker, style=label.style_label_left, color=color.new(color.gray, 70), textcolor=color.gray, size=size.small))
    else
        a  = str.split(csv, ",")
        x1 = bar_index - 1
        x2 = bar_index
        xl = bar_index + labOff
        drawWall(num(a, 0), num(a, 1), num(a, 2), num(a, 3), upCol, upFill, "Upper IV wall", line.style_solid, x1, x2, xl)
        drawWall(num(a, 4), num(a, 5), num(a, 6), num(a, 7), loCol, loFill, "Lower IV wall", line.style_solid, x1, x2, xl)
        if showSpk
            drawWall(num(a, 8),  num(a, 9),  num(a, 10), num(a, 11), spkCol, spkFill, "Upper IV spike", line.style_dotted, x1, x2, xl)
            drawWall(num(a, 12), num(a, 13), num(a, 14), num(a, 15), spkCol, spkFill, "Lower IV spike", line.style_dotted, x1, x2, xl)
        sp = num(a, 16)
        if not na(sp)
            array.push(L, line.new(x1, sp, x2, sp, extend=extend.both, color=spCol, style=line.style_dashed))
'''


def pine_multi_script(bulk: str, label: str = "") -> str:
    """Multi-ticker Pine source: the blob of all tickers' levels is baked into the
    input default; the indicator draws whichever ticker the chart is showing."""
    return _PINE_MULTI.replace("{bulk}", bulk).replace("{label}", label)
