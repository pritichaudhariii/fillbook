import asyncio
from decimal import Decimal

from conftest import fill

from fillbook.lots import AverageCostBook, build
from fillbook.recon import BreakKind, BrokerPosition, compare, run_every

TAPE = [fill("a", 100, "10"), fill("b", 100, "20", 1), fill("c", -100, "30", 2)]


def statement(qty, cost):
    return {"EQAA": BrokerPosition("EQAA", Decimal(qty), Decimal(cost))}


def kinds(tape, broker):
    return [b.kind for b in compare(tape, broker)]


def test_average_cost_broker_is_a_cost_method_break():
    assert kinds(TAPE, statement(100, 1500)) == [BreakKind.COST_METHOD]


def test_matching_cost_is_clean():
    assert kinds(TAPE, statement(100, 2000)) == []


def test_missing_fill_is_a_quantity_break_even_though_cost_differs_too():
    assert kinds(TAPE[:2], statement(100, 1500)) == [BreakKind.QUANTITY]


def test_cost_that_average_cost_does_not_explain_is_flagged():
    assert kinds(TAPE, statement(100, 1700)) == [BreakKind.COST_UNEXPLAINED]


def test_missing_fills_that_net_to_zero_are_not_mistaken_for_cost_method():
    late = [fill("d", -50, "31", 3), fill("e", 50, "29", 4)]
    broker = build([*TAPE, *late], AverageCostBook)["EQAA"]
    assert broker.qty == 100
    assert kinds(TAPE, statement(broker.qty, broker.cost_basis)) == [BreakKind.COST_UNEXPLAINED]


def test_symbol_on_one_side_only():
    assert kinds([], statement(5, 50)) == [BreakKind.QUANTITY]
    assert kinds(TAPE, {}) == [BreakKind.QUANTITY]


async def test_loop_survives_a_failed_run_and_stops():
    stop, calls = asyncio.Event(), 0

    async def job():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("broker down")
        if calls == 3:
            stop.set()

    await asyncio.wait_for(run_every(job, stop, interval=0.01), 2)
    assert calls == 3
