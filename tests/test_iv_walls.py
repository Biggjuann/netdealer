"""Unit tests for IV-wall (floor) + IV-spike detection and Pine/levels output."""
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


def test_spike_is_in_spike_layer_not_floor():
    # a high-IV SPIKE (local max) belongs to the spike layer, never the floor
    # (wall) layer — floors are valleys (local minima).
    rows = _skew()
    step = rows[1].strike - rows[0].strike
    tgt = round(26400.0 + 10 * step, 2)
    for r in rows:
        if abs(r.strike - tgt) < step * 0.5:
            r.call_iv += 0.08; r.put_iv += 0.08
    w = detect_iv_walls(rows, 26400.0)
    floor_peaks = [a["peak"] for a in w["anomalies"]]
    for wall in (w["upper"], w["lower"]):
        if wall:
            floor_peaks.append(wall["peak"])
    assert tgt not in floor_peaks, "a high-IV spike must not be a floor/wall peak"
    spike_peaks = [s["peak"] for s in w["spikes"]]
    assert tgt in spike_peaks, "the high-IV spike should be detected in the spike layer"
    assert w["upper_spike"] is not None and w["upper_spike"]["peak"] == tgt
    print(f"ok  high-IV spike @{tgt} detected as spike, never a floor wall")


def test_floor_and_spike_both_detected():
    rows = _skew()
    _dip(rows, -8, 26400.0, 0.06)        # an IV floor below spot
    step = rows[1].strike - rows[0].strike
    tgt = round(26400.0 + 8 * step, 2)   # an IV spike above spot
    for r in rows:
        if abs(r.strike - tgt) < step * 0.5:
            r.call_iv += 0.08; r.put_iv += 0.08
    w = detect_iv_walls(rows, 26400.0)
    assert w["lower"] is not None and w["lower"]["peak"] < 26400
    assert w["upper_spike"] is not None and w["upper_spike"]["peak"] == tgt
    print(f"ok  floor @{w['lower']['peak']} and spike @{w['upper_spike']['peak']} coexist")


def test_single_strike_wall_still_shades():
    # a sharp single-strike V should still draw a zone (peak +/- 1 strike), so
    # there is always a shaded band, never a bare line.
    rows = _skew()
    _dip(rows, +5, 26400.0, 0.06)   # a deep, narrow one-strike dip above spot
    w = detect_iv_walls(rows, 26400.0)
    u = w["upper"]
    assert u is not None and u["low"] != u["high"], "wall must span >1 strike"
    assert u["low"] < u["peak"] < u["high"], "zone should bracket the peak strike"
    assert u["kind"] == "dip", "kind must still report the true (sharp) shape"
    print(f"ok  single-strike wall shades a band: {u['low']}–{u['high']} (peak {u['peak']}, kind {u['kind']})")


def test_floor_is_lowest_iv_not_biggest_notch():
    # Regression (live SPY): a sharp one-strike IV notch sitting high in a steep
    # wing has bigger topographic prominence than the true low-IV floor near the
    # money. The wall must be the CHEAPEST-vol dip, not the biggest notch.
    strikes = list(range(700, 751))
    iv = {}
    for k in strikes:
        iv[k] = 0.208 + 0.0005 * (k - 721) ** 2   # U-shaped smile bottoming at 721
    for k in range(732, 751):
        iv[k] = 0.30 + 0.012 * (k - 732)          # steep far-OTM wing, ~30%+
    iv[741] = iv[740] - 0.025                      # sharp one-strike notch in that wing
    rows = [StrikeRow(strike=float(k), call_iv=iv[k], put_iv=iv[k] + 0.002) for k in strikes]
    w = detect_iv_walls(rows, 708.0)
    assert w["upper"] is not None and w["upper"]["peak"] == 721, \
        f"expected low-IV floor at 721, got {w['upper'] and w['upper']['peak']}"
    # the far one-strike notch must never be chosen as the floor
    assert w["upper"]["peak"] != 741
    print(f"ok  floor = turning point @721, not the far notch @741")


def test_turning_point_of_large_smile():
    # A large U-shaped smile: the wall is the vertex (where IV stops falling and
    # starts rising), robust to small wiggles on the way down/up.
    smile = {355: .469, 350: .402, 347.5: .370, 345: .364, 342.5: .355,
             340: .323, 337.5: .357, 335: .351, 332.5: .354, 330: .373,
             327.5: .400, 325: .43, 322.5: .46, 320: .49}
    rows = [StrikeRow(strike=float(k), call_iv=v, put_iv=v) for k, v in smile.items()]
    w = detect_iv_walls(rows, 332.0)
    assert w["upper"] is not None and w["upper"]["peak"] == 340, \
        f"vertex should be 340, got {w['upper'] and w['upper']['peak']}"
    # the minor wiggle at 335 must NOT become a second wall
    assert w["lower"] is None, f"no clean valley below spot; got {w['lower']}"
    print(f"ok  large smile -> turning point @340 (IV {w['upper']['peak_iv']*100:.1f}%)")


def test_levels_csv_and_pine():
    rows = _skew()
    _dip(rows, +4, 26400.0, 0.06)
    w = detect_iv_walls(rows, 26400.0)
    csv = levels_csv(w)
    assert csv.count(",") == 16 and csv.endswith("26400")   # 17 fields
    pine = pine_script(csv, "NQ 2026-12-11")
    assert "//@version=5" in pine and csv in pine and "IV wall" in pine
    assert "IV spike" in pine and "max_linefills_count" not in pine
    # shaded zones are editable color inputs (not a hardcoded fill)
    for inp in ("Upper wall shade", "Lower wall shade", "Spike shade"):
        assert inp in pine, f"missing fill input: {inp}"
    assert "color.new(col, 90)" not in pine
    print(f"ok  csv='{csv}' baked into Pine ({len(pine)} chars)")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
    print(f"\nAll {len(tests)} IV-wall tests passed.")


if __name__ == "__main__":
    main()
