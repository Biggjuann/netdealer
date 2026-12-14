"""Unit tests for Schwab futures-quote parsing (the NQ/ES ratio source)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.providers.schwab import SchwabChainClient as S


def test_exact_key_nested_quote():
    b = {"/ES": {"assetMainType": "FUTURE", "quote": {"lastPrice": 7117.75}}}
    assert S._px_from_quote_body(b, "/ES") == 7117.75
    print("ok  exact-key nested quote")


def test_continuous_returns_front_month_key():
    # '/ES' continuous resolves to the front contract in the response key
    b = {"/ESH26": {"quote": {"mark": 7118.25}}}
    assert S._px_from_quote_body(b, "/ES") == 7118.25
    print("ok  continuous future keyed by front-month contract")


def test_flat_entry_no_nested_quote():
    assert S._px_from_quote_body({"/NQ": {"lastPrice": 26640.0}}, "/NQ") == 26640.0
    print("ok  flat entry (no nested quote)")


def test_prefers_root_match_over_other_contracts():
    b = {"/MES": {"quote": {"lastPrice": 1.0}}, "/ESH26": {"quote": {"lastPrice": 7119.0}}}
    assert S._px_from_quote_body(b, "/ES") == 7119.0
    print("ok  picks the /ES-root contract, not /MES")


def test_empty_and_sentinel():
    assert S._px_from_quote_body({}, "/ES") is None
    assert S._px_from_quote_body({"/ES": {"quote": {"lastPrice": -999.0}}}, "/ES") is None
    print("ok  empty / -999 sentinel -> None")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
    print(f"\nAll {len(tests)} quote-parse tests passed.")


if __name__ == "__main__":
    main()
