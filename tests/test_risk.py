from datetime import date, timedelta
from decimal import Decimal

import pytest
from conftest import T0, fill

from fillbook.lots import FifoBook, build
from fillbook.risk import (
    Limits,
    MissingQuote,
    Quote,
    assess,
    black_scholes,
    intraday_pnl,
)

D = Decimal
CALL = "EQAA270115C00100000"
TODAY = date(2026, 12, 14)
LOOSE = Limits(D(10**9), D(10**9))


def test_black_scholes_against_textbook_value():
    # Hull: S=42 K=40 r=0.10 sigma=0.20 T=0.5 gives call 4.76, put 0.81.
    call, delta = black_scholes(42, 40, 0.5, 0.2, 0.1, True)
    put, put_delta = black_scholes(42, 40, 0.5, 0.2, 0.1, False)
    assert (round(call, 2), round(put, 2)) == (4.76, 0.81)
    assert delta - put_delta == pytest.approx(1)


@pytest.mark.parametrize("is_call", [True, False])
def test_delta_is_the_slope_of_price(is_call):
    up = black_scholes(100.01, 95, 0.3, 0.4, 0.04, is_call)[0]
    down = black_scholes(99.99, 95, 0.3, 0.4, 0.04, is_call)[0]
    delta = black_scholes(100, 95, 0.3, 0.4, 0.04, is_call)[1]
    assert delta == pytest.approx((up - down) / 0.02, abs=1e-5)


def test_expired_option_has_intrinsic_value_only():
    assert black_scholes(110, 100, 0, 0.3, 0.04, True) == (10, 1)
    assert black_scholes(110, 100, 0, 0.3, 0.04, False) == (0, 0)


def report(qty, bid, ask, limits=LOOSE):
    quotes = {CALL: Quote(D(bid), D(ask), 0.3), "EQAA": Quote(D("99.99"), D("100.01"))}
    positions = build([fill("a", qty, "5", symbol=CALL)], FifoBook).values()
    return assess(positions, quotes, TODAY, limits)


def test_wide_spread_marks_long_at_bid_and_short_at_ask():
    long, short = report(1, "4", "6"), report(-1, "4", "6")
    assert (long.market_value, long.haircut, long.unrealized) == (400, 100, -100)
    assert (short.market_value, short.haircut, short.unrealized) == (-600, 100, -100)


def test_narrow_spread_marks_at_mid():
    r = report(1, "4.95", "5.05")
    assert (r.market_value, r.haircut, r.haircut_symbols) == (500, 0, ())


def test_limits_are_checked_on_absolute_values():
    tight = Limits(D(499), D(10))
    r = report(-1, "4.95", "5.05", tight)
    assert r.option_delta_shares < -10
    assert r.breaches == ("gross_exposure", "option_delta")
    assert report(-1, "4.95", "5.05").breaches == ()


def test_missing_quote_is_an_error_not_a_zero():
    positions = build([fill("a", 1, "5")], FifoBook).values()
    with pytest.raises(MissingQuote):
        assess(positions, {}, TODAY, LOOSE)


def test_intraday_pnl_excludes_gains_from_before_the_open():
    tape = [fill("a", 100, "10", -60), fill("b", -40, "13", 5)]
    opened = T0
    got = intraday_pnl(tape, opened, {"EQAA": D(12)}, {"EQAA": D(14)})
    assert got == 40 * 1 + 60 * 2
    assert intraday_pnl(tape, opened + timedelta(hours=1), {"EQAA": D(14)}, {"EQAA": D(14)}) == 0
