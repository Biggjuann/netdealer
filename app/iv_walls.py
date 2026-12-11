"""IV-wall detection: strikes where the IV smile kinks.

A smooth skew rises/falls monotonically with strike. A **kink** — a strike whose
IV pokes above (a "spike", net demand) or dips below (a "dent", net supply) the
smooth curve — marks concentrated option positioning: an *IV wall*. We find kinks
with the local second difference, which is ~constant for a smooth (even curved)
smile and spikes at an inconsistency, so it is robust to the overall skew:

    d2[i] = iv[i] - (iv[i-1] + iv[i+1]) / 2

Outliers in d2 (vs a robust MAD threshold) are the walls. We report the strongest
band below spot (lower wall) and above spot (upper wall), each as a strike zone
with its peak strike + IV, ready to plot in TradingView.
"""
from __future__ import annotations

from typing import List, Optional


def _rep_iv(row) -> Optional[float]:
    ivs = [x for x in (row.call_iv, row.put_iv) if x and x > 0]
    return sum(ivs) / len(ivs) if ivs else None


def detect_iv_walls(rows, spot: Optional[float], window: int = 6,
                    min_prom: float = 0.007, max_per_side: int = 3) -> dict:
    """Find IV *valleys* (IV floors) and split them into lower / upper walls.

    An IV wall is a strike where implied vol dips to a local low — a valley in
    the smile — which marks concentrated option supply / a price magnet. We find
    local minima, score each by its topographic prominence (how far IV rises on
    both sides before the next peak, within ``window`` strikes), and keep the
    most prominent valley below spot (lower wall) and above spot (upper wall).
    High-IV spikes are NOT walls. Each wall is a strike zone:
    {low, high, peak, peak_iv, strength, kind}.
    """
    pts = sorted(((r.strike, _rep_iv(r)) for r in rows if _rep_iv(r)), key=lambda p: p[0])
    if len(pts) < 5:
        return {"lower": None, "upper": None, "anomalies": [], "spot": spot}

    strikes = [p[0] for p in pts]
    ivs = [p[1] for p in pts]
    n = len(pts)

    valleys = []
    i = 1
    while i < n - 1:
        # local minimum (strictly below at least one neighbour, not above either)
        if not (ivs[i] <= ivs[i - 1] and ivs[i] <= ivs[i + 1]
                and (ivs[i] < ivs[i - 1] or ivs[i] < ivs[i + 1])):
            i += 1
            continue
        lo = max(0, i - window)
        hi = min(n - 1, i + window)
        left_max = max(ivs[lo:i]) if i > lo else ivs[i]
        right_max = max(ivs[i + 1:hi + 1]) if hi > i else ivs[i]
        prom = min(left_max, right_max) - ivs[i]
        if prom < min_prom:
            i += 1
            continue
        # the floor zone: contiguous strikes near the valley minimum
        tol = min(prom * 0.33, 0.006)
        a = i
        while a - 1 >= 0 and ivs[a - 1] <= ivs[i] + tol:
            a -= 1
        b = i
        while b + 1 < n and ivs[b + 1] <= ivs[i] + tol:
            b += 1
        valleys.append({
            "low": round(strikes[a], 2), "high": round(strikes[b], 2),
            "peak": round(strikes[i], 2), "peak_iv": round(ivs[i], 4),
            "strength": round(prom, 4),
            "kind": "dip" if (b - a) <= 2 else "floor",
        })
        i = b + 1

    valleys.sort(key=lambda b: b["strength"], reverse=True)
    lower = upper = None
    if spot:
        lowers = [b for b in valleys if b["peak"] < spot]
        uppers = [b for b in valleys if b["peak"] >= spot]
        lower = lowers[0] if lowers else None
        upper = uppers[0] if uppers else None
    return {"lower": lower, "upper": upper,
            "anomalies": valleys[:2 * max_per_side], "spot": round(spot, 2) if spot else None}


def levels_csv(walls: dict) -> str:
    """Compact CSV the Pine indicator parses:
    upLo,upHi,upPeak,upIV%,loLo,loHi,loPeak,loIV%,spot (blank = absent)."""
    def fld(v):
        return "" if v is None else f"{v:g}"

    u, l = walls.get("upper"), walls.get("lower")
    parts = [
        fld(u and u["low"]), fld(u and u["high"]), fld(u and u["peak"]),
        fld(u and round(u["peak_iv"] * 100, 1)),
        fld(l and l["low"]), fld(l and l["high"]), fld(l and l["peak"]),
        fld(l and round(l["peak_iv"] * 100, 1)),
        fld(walls.get("spot")),
    ]
    return ",".join(parts)


# TradingView Pine v5 indicator. The computed levels are baked into the default
# of the `lv` input (CSV), so the script is self-contained — paste it once; to
# refresh, paste a new CSV into the indicator's "IV-wall levels" setting.
_PINE = '''//@version=5
indicator("Net Dealer IV Walls", "IV Walls", overlay=true, max_lines_count=30, max_labels_count=10, max_linefills_count=10)
// Levels from the Net Dealer app ({label}).
// CSV = upLo,upHi,upPeak,upIV,loLo,loHi,loPeak,loIV,spot   (blank field = none)
lv     = input.string("{csv}", "IV-wall levels")
upCol  = input.color(color.red,   "Upper wall")
loCol  = input.color(color.green, "Lower wall")
spCol  = input.color(color.gray,  "Spot")
shade  = input.bool(true, "Shade zones")
labOff = input.int(10, "Label offset (bars)", minval=0)

num(arr, i) =>
    i < array.size(arr) ? str.tonumber(array.get(arr, i)) : na

var line     pkU  = na
var line     eULo = na
var line     eUHi = na
var linefill fU   = na
var label    lbU  = na
var line     pkL  = na
var line     eLLo = na
var line     eLHi = na
var linefill fL   = na
var label    lbL  = na
var line     spL  = na

if barstate.islast
    a   = str.split(lv, ",")
    uLo = num(a, 0)
    uHi = num(a, 1)
    uPk = num(a, 2)
    uIv = num(a, 3)
    lLo = num(a, 4)
    lHi = num(a, 5)
    lPk = num(a, 6)
    lIv = num(a, 7)
    sp  = num(a, 8)
    x1  = bar_index - 1
    x2  = bar_index
    xl  = bar_index + labOff
    line.delete(pkU)
    line.delete(eULo)
    line.delete(eUHi)
    linefill.delete(fU)
    label.delete(lbU)
    line.delete(pkL)
    line.delete(eLLo)
    line.delete(eLHi)
    linefill.delete(fL)
    label.delete(lbL)
    line.delete(spL)
    if not na(uPk)
        pkU := line.new(x1, uPk, x2, uPk, extend=extend.both, color=upCol, width=2)
        lbU := label.new(xl, uPk, "Upper IV wall" + (na(uIv) ? "" : "  " + str.tostring(uIv, "#.#") + "%"), style=label.style_label_left, color=color.new(upCol, 80), textcolor=upCol, size=size.small)
        if shade and not na(uLo) and not na(uHi) and uLo != uHi
            eULo := line.new(x1, math.min(uLo, uHi), x2, math.min(uLo, uHi), extend=extend.both, color=color.new(upCol, 100))
            eUHi := line.new(x1, math.max(uLo, uHi), x2, math.max(uLo, uHi), extend=extend.both, color=color.new(upCol, 100))
            fU   := linefill.new(eULo, eUHi, color.new(upCol, 90))
    if not na(lPk)
        pkL := line.new(x1, lPk, x2, lPk, extend=extend.both, color=loCol, width=2)
        lbL := label.new(xl, lPk, "Lower IV wall" + (na(lIv) ? "" : "  " + str.tostring(lIv, "#.#") + "%"), style=label.style_label_left, color=color.new(loCol, 80), textcolor=loCol, size=size.small)
        if shade and not na(lLo) and not na(lHi) and lLo != lHi
            eLLo := line.new(x1, math.min(lLo, lHi), x2, math.min(lLo, lHi), extend=extend.both, color=color.new(loCol, 100))
            eLHi := line.new(x1, math.max(lLo, lHi), x2, math.max(lLo, lHi), extend=extend.both, color=color.new(loCol, 100))
            fL   := linefill.new(eLLo, eLHi, color.new(loCol, 90))
    if not na(sp)
        spL := line.new(x1, sp, x2, sp, extend=extend.both, color=spCol, style=line.style_dashed)
'''


def pine_script(csv: str, label: str = "") -> str:
    """Full Pine v5 indicator source with the levels baked into the input default."""
    return _PINE.replace("{csv}", csv).replace("{label}", label)
