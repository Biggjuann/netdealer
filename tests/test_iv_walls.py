"""Unit tests for IV-wall (IV-valley) detection + Pine/levels output."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.iv_walls import detect_iv_walls, levels_csv, pine_script
from app.net_dealer import StrikeRow


def _skew(spot=26400.0, n=40, step=41.0):
    """A monotonic put skew (IV rises as strike falls) — NO interior valley."""
    rows = []
    for i in range(-n, n + 1):
        k = round(spot + i * step, 2)
        iv = round(0.55 - 0.9 * (k - spot) / spot, 4)   # strictly decreasing in k
        rows.append(StrikeRow(strike=k, call_iv=iv, put_iv=iv + 0.004))
    return rows


def _dip(rows, strikes_from_spot, spot, depth):
    """Carve an IV valley `depth` deep at a strike `strikes_from_spot` steps away."""
    step = rows[1].strike - rows[0].strike
    target = spot + strikes_from_spot * step
    for r in rows:
        if abs(r.strike - target) < step * 0.5:
            r.call_iv = round(r.call_iv - depth, 4)
            r.put_iv = round(r.put_iv - depth, 4)


def test_monotonic_skew_has_no_walls():
    w = detect_iv_walls(_skew(), 26400.0)
    assert w["upper"] is None and w["lower"] is None and w["anomalies"] == []
    print("ok  monotonic skew → no IV walls (no valley)")


def test_detects_valley_each_side():
    rows = _skew()
    _dip(rows, -12, 26400.0, 0.05)   # a valley ~12 strikes below spot
    _dip(rows, +3, 26400.0, 0.05)    # and ~3 strikes above spot (an IV floor)
    w = detect_iv_walls(rows, 26400.0)
    assert w["lower"] is not None and w["lower"]["peak"] < 26400
    assert w["upper"] is not None and w["upper"]["peak"] >= 26400
    print(f"ok  valleys detected: lower @{w['lower']['peak']} / upper @{w['upper']['peak']}")


def test_spike_is_not_a_wall():
    # a high-IV SPIKE (local max) must never be reported as a wall — walls are
    # valleys (local minima), so the spike strike itself is never a wall peak.
    rows = _skew()
    step = rows[1].strike - rows[0].strike
    tgt = round(26400.0 + 10 * step, 2)
    for r in rows:
        if abs(r.strike - tgt) < step * 0.5:
            r.call_iv += 0.08; r.put_iv += 0.08
    w = detect_iv_walls(rows, 26400.0)
    peaks = [a["peak"] for a in w["anomalies"]]
    for wall in (w["upper"], w["lower"]):
        if wall:
            peaks.append(wall["peak"])
    assert tgt not in peaks, "a high-IV spike must not be a wall peak"
    print("ok  high-IV spike is never a wall peak (walls are valleys)")


def test_levels_csv_and_pine():
    rows = _skew()
    _dip(rows, +4, 26400.0, 0.06)
    w = detect_iv_walls(rows, 26400.0)
    csv = levels_csv(w)
    assert csv.count(",") == 8 and csv.endswith("26400")
    pine = pine_script(csv, "NQ 2026-12-11")
    assert "//@version=5" in pine and csv in pine and "IV wall" in pine
    print(f"ok  csv='{csv}' baked into Pine ({len(pine)} chars)")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
    print(f"\nAll {len(tests)} IV-wall tests passed.")


if __name__ == "__main__":
    main()
