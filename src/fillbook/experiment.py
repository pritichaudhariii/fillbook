"""Replay one simulated session through the naive path and the ledger, and measure the drift."""

import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

from fillbook.broker import SESSION, SESSION_OPEN, SimulatedBroker
from fillbook.ledger import Ledger
from fillbook.lots import ZERO, AverageCostBook, FifoBook, Position, build
from fillbook.recon import BreakKind, reconcile
from fillbook.risk import Limits, assess, intraday_pnl

BATCH = 500
RECON_INTERVAL = timedelta(minutes=5)
LIMITS = Limits(gross_exposure=Decimal(10_000_000), option_delta_shares=Decimal(5_000))


@dataclass(frozen=True, slots=True)
class Drift:
    """Distance from the broker's true tape."""

    symbols_with_wrong_qty: int
    abs_qty_drift: Decimal
    symbols_with_wrong_fifo_cost: int
    abs_realized_drift: Decimal


def drift(got: dict[str, Position], truth: dict[str, Position]) -> Drift:
    pairs = [(got[s], truth[s]) for s in truth]
    return Drift(
        sum(g.qty != t.qty for g, t in pairs),
        sum((abs(g.qty - t.qty) for g, t in pairs), ZERO),
        sum(g.cost_basis != t.cost_basis for g, t in pairs),
        sum((abs(g.realized - t.realized) for g, t in pairs), ZERO),
    )


async def run(ledger: Ledger, *, seed: int, fills: int, duplicates: int = 1) -> dict[str, Any]:
    """Needs an empty schema."""
    broker = SimulatedBroker(seed, fills)
    queue = broker.deliveries(duplicates)
    truth = build(broker.tape, FifoBook)
    end = SESSION_OPEN + SESSION
    started = time.perf_counter()

    sent = inserted = 0
    checks: list[dict[str, BreakKind]] = []

    async def deliver_until(stop: int) -> None:
        nonlocal sent, inserted
        while sent < stop:
            batch = [d.fill for d in queue[sent : min(sent + BATCH, stop)]]
            inserted += (await ledger.ingest(batch)).inserted
            await ledger.ingest_naive(batch)
            sent += len(batch)

    clock = SESSION_OPEN + RECON_INTERVAL
    due = 0
    while clock <= end:
        while due < len(queue) and queue[due].at <= clock:
            due += 1
        await deliver_until(due)
        breaks = await reconcile(ledger, broker.statement(clock), clock)
        checks.append({b.symbol: b.kind for b in breaks})
        clock += RECON_INTERVAL
    await deliver_until(len(queue))
    final = await reconcile(ledger, broker.statement(end), end)
    recorded = await ledger.read()

    quantity = [(i, s) for i, c in enumerate(checks) for s, k in c.items() if k == "quantity"]
    quotes = broker.quotes(end.date())
    positions = build(recorded, FifoBook)
    report = assess(positions.values(), quotes, end.date(), LIMITS)
    mids = {s: q.mid for s, q in quotes.items()}
    fifo_total = sum((p.total_pnl(mids[s]) for s, p in positions.items()), ZERO)
    average = build(recorded, AverageCostBook)
    average_total = sum((p.total_pnl(mids[s]) for s, p in average.items()), ZERO)

    return {
        "seed": seed,
        "unique_fills": fills,
        "deliveries": len(queue),
        "inserted": inserted,
        "symbols": len(truth),
        "seconds": round(time.perf_counter() - started, 1),
        "drift": {
            "naive_insert_arrival_order": asdict(
                drift(build(await ledger.read(naive=True, by_arrival=True), FifoBook), truth)
            ),
            "deduplicated_arrival_order": asdict(
                drift(build(await ledger.read(by_arrival=True), FifoBook), truth)
            ),
            "fillbook": asdict(drift(positions, truth)),
        },
        "reconciliation": {
            "runs_during_session": len(checks),
            "runs_with_quantity_break": len({i for i, _ in quantity}),
            "quantity_breaks": len(quantity),
            "cost_unexplained_breaks": sum(
                k == "cost_unexplained" for c in checks for k in c.values()
            ),
            "final_breaks": dict(Counter(b.kind.value for b in final)),
            "final_abs_cost_difference": sum(
                (abs(b.ledger_cost - b.broker_cost) for b in final), ZERO
            ),
        },
        "pnl": {
            "fifo_total_at_mid": fifo_total,
            "average_cost_total_at_mid": average_total.quantize(Decimal("0.000001")),
            "fifo_realized": sum((p.realized for p in positions.values()), ZERO),
            "average_cost_realized": sum((p.realized for p in average.values()), ZERO).quantize(
                Decimal("0.01")
            ),
            "intraday_at_mid": intraday_pnl(recorded, SESSION_OPEN, {}, mids),
        },
        "risk": asdict(report),
    }


def check(result: dict[str, Any]) -> list[str]:
    """The claims in the README, as conditions. Returns the ones that fail."""
    d, r, p = result["drift"], result["reconciliation"], result["pnl"]
    clean = Drift(0, ZERO, 0, ZERO)
    claims = {
        "every fill stored exactly once": result["inserted"] == result["unique_fills"],
        "fillbook has zero drift": d["fillbook"] == asdict(clean),
        "naive insert drifts in quantity": d["naive_insert_arrival_order"]["abs_qty_drift"] > 0,
        "arrival order keeps quantity": d["deduplicated_arrival_order"]["abs_qty_drift"] == 0,
        "arrival order drifts in realized P&L": d["deduplicated_arrival_order"][
            "abs_realized_drift"
        ]
        > 0,
        "final breaks are all cost method": set(r["final_breaks"]) <= {"cost_method"},
        "total P&L does not depend on cost method": abs(
            p["fifo_total_at_mid"] - p["average_cost_total_at_mid"]
        )
        < Decimal("0.0001"),
        "intraday equals total for a day that starts flat": p["intraday_at_mid"]
        == p["fifo_total_at_mid"],
    }
    return [name for name, ok in claims.items() if not ok]
