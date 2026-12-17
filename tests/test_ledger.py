import asyncio

import pytest
from conftest import fill
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from fillbook.ledger import fill_conflicts, fills
from fillbook.lots import FifoBook, build
from fillbook.model import execution_order


async def count(ledger, table):
    async with ledger.engine.connect() as conn:
        return (await conn.execute(select(func.count()).select_from(table))).scalar_one()


async def test_redelivery_is_a_no_op(ledger):
    batch = [fill("a", 10, "5"), fill("b", -4, "6", 1)]
    assert (await ledger.ingest(batch)).inserted == 2
    again = await ledger.ingest([*batch, batch[0]])
    assert (again.delivered, again.inserted, again.conflicts) == (3, 0, 0)
    assert await ledger.read() == batch


async def test_duplicate_inside_one_batch(ledger):
    assert (await ledger.ingest([fill("a", 10, "5"), fill("a", 10, "5")])).inserted == 1


async def test_naive_path_double_counts(ledger):
    batch = [fill("a", 10, "5")]
    await ledger.ingest_naive(batch)
    await ledger.ingest_naive(batch)
    assert build(await ledger.read(naive=True), FifoBook)["EQAA"].qty == 20


async def test_same_id_with_different_contents_is_recorded_not_applied(ledger):
    await ledger.ingest([fill("a", 10, "5")])
    result = await ledger.ingest([fill("a", 10, "5.01")])
    assert (result.inserted, result.conflicts) == (0, 1)
    assert await ledger.read() == [fill("a", 10, "5")]
    assert await count(ledger, fill_conflicts) == 1


@pytest.mark.parametrize(
    "statement", ["UPDATE fills SET qty = 1", "DELETE FROM fills", "TRUNCATE fills"]
)
async def test_database_rejects_changes(ledger, statement):
    await ledger.ingest([fill("a", 10, "5")])
    with pytest.raises(DBAPIError, match="append-only"):
        async with ledger.engine.begin() as conn:
            await conn.execute(text(statement))
    assert await count(ledger, fills) == 1


async def test_fifo_follows_execution_time_not_arrival(ledger):
    first, second, sale = fill("z", 100, "10", 0), fill("a", 100, "20", 1), fill("m", -100, "30", 2)
    await ledger.ingest([second])
    await ledger.ingest([sale])
    await ledger.ingest([first])
    assert build(await ledger.read(), FifoBook)["EQAA"].realized == 2000
    assert build(await ledger.read(by_arrival=True), FifoBook)["EQAA"].realized == 1000


async def test_timestamp_ties_break_the_same_way_in_sql_and_python(ledger):
    batch = [fill(i, 1, "5") for i in ("b", "A", "a", "B", "1", "_")]
    await ledger.ingest(batch)
    assert await ledger.read() == execution_order(batch)


async def test_concurrent_consumers_with_opposite_orders_do_not_deadlock(ledger):
    async def warm():
        async with ledger.engine.connect() as conn:
            await conn.execute(text("SELECT pg_sleep(0.05)"))

    # Open the connections first, otherwise the first insert finishes before the second starts.
    await asyncio.gather(warm(), warm(), warm(), warm())
    for n in range(8):
        batch = [fill(f"{n}-{i:04d}", 1, "5", i) for i in range(2000)]
        orders = (batch, batch[::-1], batch, batch[::-1])
        results = await asyncio.gather(*(ledger.ingest(o) for o in orders))
        assert sum(r.inserted for r in results) == 2000
    assert await count(ledger, fills) == 16_000


async def test_precision_the_column_cannot_hold_is_refused(ledger):
    with pytest.raises(ValueError, match="decimals"):
        await ledger.ingest([fill("a", 10, "5.1234567")])
