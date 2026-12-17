"""Compare the ledger with the broker's statement and say why each symbol differs."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import insert

from fillbook.ledger import Ledger, recon_breaks, recon_runs
from fillbook.lots import ZERO, AverageCostBook, FifoBook, Position, build
from fillbook.model import Fill

log = logging.getLogger(__name__)
CENT = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class BrokerPosition:
    symbol: str
    qty: Decimal
    cost_basis: Decimal


class BreakKind(StrEnum):
    QUANTITY = "quantity"  # fills are missing or extra: needs action
    COST_METHOD = "cost_method"  # same shares, FIFO vs average cost: expected
    # Same shares, and average cost does not explain it. One real cause: missing fills that net
    # to zero, which a quantity check alone cannot see.
    COST_UNEXPLAINED = "cost_unexplained"


@dataclass(frozen=True, slots=True)
class Break:
    symbol: str
    kind: BreakKind
    ledger_qty: Decimal
    broker_qty: Decimal
    ledger_cost: Decimal
    broker_cost: Decimal


def compare(
    fills: list[Fill], broker: Mapping[str, BrokerPosition], tolerance: Decimal = CENT
) -> list[Break]:
    """fills must be in execution order."""
    fifo, average = build(fills, FifoBook), build(fills, AverageCostBook)
    breaks = []
    for symbol in sorted(fifo.keys() | broker.keys()):
        ours = fifo.get(symbol) or Position(symbol, 1, ZERO, ZERO, ZERO)
        theirs = broker.get(symbol) or BrokerPosition(symbol, ZERO, ZERO)
        if ours.qty != theirs.qty:
            kind = BreakKind.QUANTITY
        elif abs(ours.cost_basis - theirs.cost_basis) <= tolerance:
            continue
        elif abs(average[symbol].cost_basis - theirs.cost_basis) <= tolerance:
            kind = BreakKind.COST_METHOD
        else:
            kind = BreakKind.COST_UNEXPLAINED
        breaks.append(Break(symbol, kind, ours.qty, theirs.qty, ours.cost_basis, theirs.cost_basis))
    return breaks


async def reconcile(
    ledger: Ledger, broker: Mapping[str, BrokerPosition], as_of: datetime
) -> list[Break]:
    """Compare as of one instant, then store the run even when it is clean."""
    breaks = compare(await ledger.read(as_of=as_of), broker)
    async with ledger.engine.begin() as conn:
        run = insert(recon_runs).values(as_of=as_of, symbols=len(broker)).returning(recon_runs.c.id)
        run_id = (await conn.execute(run)).scalar_one()
        if breaks:
            await conn.execute(
                insert(recon_breaks),
                [
                    {
                        "run_id": run_id,
                        "symbol": b.symbol,
                        "kind": b.kind.value,
                        "ledger_qty": b.ledger_qty,
                        "broker_qty": b.broker_qty,
                        "ledger_cost": b.ledger_cost,
                        "broker_cost": b.broker_cost,
                    }
                    for b in breaks
                ],
            )
    return breaks


async def run_every(
    job: Callable[[], Awaitable[object]], stop: asyncio.Event, interval: float = 300.0
) -> None:
    """Run job every interval seconds until stop is set. A failed run does not end the loop."""
    while not stop.is_set():
        try:
            await job()
        except Exception:
            log.exception("reconciliation failed; next attempt in %ss", interval)
        try:
            await asyncio.wait_for(stop.wait(), interval)
        except TimeoutError:
            continue
