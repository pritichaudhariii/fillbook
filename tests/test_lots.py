from decimal import Decimal

from conftest import fill
from hypothesis import given
from hypothesis import strategies as st

from fillbook.lots import AverageCostBook, FifoBook, build

D = Decimal
OPTION = "EQAA270115C00100000"
trades = st.lists(
    st.tuples(
        st.integers(-500, 500).filter(bool),
        st.decimals("0.01", "999.99", places=2, allow_nan=False),
    ),
    min_size=1,
    max_size=40,
)


def one(fills, book):
    return next(iter(build(fills, book).values()))


def test_fifo_closes_oldest_lot_and_average_blends():
    tape = [fill("a", 100, "10"), fill("b", 100, "20"), fill("c", -100, "30")]
    fifo, avg = one(tape, FifoBook), one(tape, AverageCostBook)
    assert (fifo.qty, fifo.cost_basis, fifo.realized) == (100, 2000, 2000)
    assert (avg.qty, avg.cost_basis, avg.realized) == (100, 1500, 1500)


def test_short_then_cover():
    p = one([fill("a", -100, "50"), fill("b", 40, "45")], FifoBook)
    assert (p.qty, p.cost_basis, p.realized) == (-60, -3000, 200)


def test_sell_crossing_through_zero_closes_then_opens_short():
    for book in (FifoBook, AverageCostBook):
        p = one([fill("a", 100, "10"), fill("b", -150, "12")], book)
        assert (p.qty, p.cost_basis, p.realized) == (-50, -600, 200)


def test_buy_crossing_through_zero_closes_then_opens_long():
    for book in (FifoBook, AverageCostBook):
        p = one([fill("a", -100, "10"), fill("b", 150, "8")], book)
        assert (p.qty, p.cost_basis, p.realized) == (50, 400, 200)


def test_option_contract_is_one_hundred_shares():
    for book in (FifoBook, AverageCostBook):
        tape = [fill("a", 2, "3.10", symbol=OPTION), fill("b", -1, "3.60", symbol=OPTION)]
        p = one(tape, book)
        assert (p.qty, p.cost_basis, p.realized) == (1, D(310), D(50))


@given(trades)
def test_lots_reconcile_to_signed_quantity_and_share_one_side(rows):
    book = FifoBook("EQAA")
    for qty, price in rows:
        book.apply(D(qty), price)
        signs = {lot.qty > 0 for lot in book.lots}
        assert len(signs) <= 1
        assert all(lot.qty for lot in book.lots)
    assert book.position().qty == sum(q for q, _ in rows)


@given(trades, st.decimals("0.01", "999.99", places=2), st.sampled_from(["EQAA", OPTION]))
def test_total_pnl_is_the_same_under_both_methods_and_equals_cash_flow(rows, mark, symbol):
    fifo, avg = FifoBook(symbol), AverageCostBook(symbol)
    for qty, price in rows:
        fifo.apply(D(qty), price)
        avg.apply(D(qty), price)
    f, a = fifo.position(), avg.position()
    # Independent of both books: what the position is worth less what was paid for it.
    expected = sum(q * (mark - p) for q, p in rows) * f.multiplier
    assert f.total_pnl(mark) == expected
    assert f.qty == a.qty
    assert abs(a.total_pnl(mark) - expected) < D("1e-9")
