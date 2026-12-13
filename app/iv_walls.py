"""IV-wall detection: strikes where the IV smile kinks.

A smooth skew rises/falls monotonically with strike. Two kinds of local kink mark
concentrated option positioning:

* an **IV floor** — a strike whose IV dips to a local *low* (a valley in the
  smile). Low IV = cheap optionality / concentrated supply, which tends to act as
  a price magnet. These are the primary *IV walls*.
* an **IV spike** — a strike whose IV pokes to a local *high* (a peak). High IV =
  net demand / hedging pressure, which tends to repel price.

We rank each kink by its topographic *prominence* (how far IV rises/falls on both
sides before reversing, within ``window`` strikes), so the overall skew doesn't
matter — only the local inconsistency does. We report the strongest floor and the
strongest spike on each side of spot, each as a strike zone with its peak strike
+ IV, ready to plot in TradingView.
"""
from __future__ import annotations

from typing import List, Optional


def _rep_iv(row) -> Optional[float]:
    ivs = [x for x in (row.call_iv, row.put_iv) if x and x > 0]
    return sum(ivs) / len(ivs) if ivs else None


def _prominent(strikes: List[float], ivs: List[float], spot: Optional[float],
               window: int, min_prom: float, want_min: bool) -> tuple:
    """Find prominent local extrema in the IV smile.

    ``want_min=True`` finds valleys (IV floors); ``want_min=False`` finds peaks
    (IV spikes). Each extremum is scored by prominence — how far IV climbs away
    from it on both sides (within ``window`` strikes) before reversing — and
    expanded into a contiguous strike zone of near-equal IV. Returns
    ``(lower, upper, all)``: the strongest extremum below spot, the strongest at
    or above spot, and every extremum sorted strongest-first.
    """
    n = len(ivs)
    found = []
    i = 1
    while i < n - 1:
        if want_min:
            is_ext = (ivs[i] <= ivs[i - 1] and ivs[i] <= ivs[i + 1]
                      and (ivs[i] < ivs[i - 1] or ivs[i] < ivs[i + 1]))
        else:
            is_ext = (ivs[i] >= ivs[i - 1] and ivs[i] >= ivs[i + 1]
                      and (ivs[i] > ivs[i - 1] or ivs[i] > ivs[i + 1]))
        if not is_ext:
            i += 1
            continue
        lo = max(0, i - window)
        hi = min(n - 1, i + window)
        if want_min:
            left = max(ivs[lo:i]) if i > lo else ivs[i]
            right = max(ivs[i + 1:hi + 1]) if hi > i else ivs[i]
            prom = min(left, right) - ivs[i]
        else:
            left = min(ivs[lo:i]) if i > lo else ivs[i]
            right = min(ivs[i + 1:hi + 1]) if hi > i else ivs[i]
            prom = ivs[i] - max(left, right)
        if prom < min_prom:
            i += 1
            continue
        tol = min(prom * 0.33, 0.006)
        a = i
        while a - 1 >= 0 and (ivs[a - 1] <= ivs[i] + tol if want_min
                              else ivs[a - 1] >= ivs[i] - tol):
            a -= 1
        b = i
        while b + 1 < n and (ivs[b + 1] <= ivs[i] + tol if want_min
                             else ivs[b + 1] >= ivs[i] - tol):
            b += 1
        # kind reflects the TRUE shape (sharp dip/spike vs broad floor/peak)...
        true_span = b - a
        if want_min:
            kind = "dip" if true_span <= 2 else "floor"
        else:
            kind = "spike" if true_span <= 2 else "peak"
        # ...but always widen the drawn zone to the peak strike ± 1 neighbour, so
        # even a single-strike V shades a 3-strike band (peaks are interior, so
        # i-1 and i+1 always exist).
        a = min(a, i - 1)
        b = max(b, i + 1)
        found.append({
            "low": round(strikes[a], 2), "high": round(strikes[b], 2),
            "peak": round(strikes[i], 2), "peak_iv": round(ivs[i], 4),
            "strength": round(prom, 4), "kind": kind,
        })
        i = b + 1

    # Rank by IV LEVEL, not raw prominence: an IV floor is the *cheapest-vol*
    # dip (lowest IV), a spike the *most-expensive* bump (highest IV). Prominence
    # only gates what counts as a real local extremum (min_prom above) — ranking
    # on it alone wrongly favours a sharp one-strike notch sitting high in a steep
    # wing over the true, lower floor near the money. Prominence breaks ties.
    if want_min:
        found.sort(key=lambda f: (f["peak_iv"], -f["strength"]))
    else:
        found.sort(key=lambda f: (-f["peak_iv"], -f["strength"]))
    lower = upper = None
    if spot:
        lower = next((f for f in found if f["peak"] < spot), None)
        upper = next((f for f in found if f["peak"] >= spot), None)
    return lower, upper, found


def detect_iv_walls(rows, spot: Optional[float], window: int = 6,
                    min_prom: float = 0.007, max_per_side: int = 3) -> dict:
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
            segs.append(f"{r['ticker']}:{csv}")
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
    for s in str.split(blob, ";")
        kv = str.split(s, ":")
        if array.size(kv) == 2 and out == ""
            sym = array.get(kv, 0)
            if tk == sym or str.startswith(tk, sym)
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
