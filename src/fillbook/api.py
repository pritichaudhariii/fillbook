"""Read-only HTTP endpoints. There is no write route and no authentication; see the README."""

from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, HTTPException
from sqlalchemy import select

from fillbook.ledger import Ledger, recon_breaks, recon_runs
from fillbook.lots import FifoBook, build
from fillbook.risk import Limits, MissingQuote, Quote, assess


def create_app(
    ledger: Ledger,
    quotes: Callable[[], Mapping[str, Quote]],
    limits: Limits,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    app = FastAPI(title="fillbook")

    @app.get("/positions")
    async def positions() -> list[dict[str, Any]]:
        built = build(await ledger.read(), FifoBook)
        return [asdict(built[s]) for s in sorted(built)]

    @app.get("/reconciliations/latest")
    async def latest_reconciliation() -> dict[str, Any]:
        async with ledger.engine.connect() as conn:
            run = (
                (await conn.execute(select(recon_runs).order_by(recon_runs.c.id.desc()).limit(1)))
                .mappings()
                .first()
            )
            if run is None:
                raise HTTPException(404, "no reconciliation has run")
            q = select(recon_breaks).where(recon_breaks.c.run_id == run["id"])
            breaks = (await conn.execute(q.order_by(recon_breaks.c.symbol))).mappings().all()
        return {**run, "breaks": [dict(b) for b in breaks]}

    @app.get("/risk")
    async def risk() -> dict[str, Any]:
        built = build(await ledger.read(), FifoBook)
        try:
            return asdict(assess(built.values(), quotes(), now().date(), limits))
        except MissingQuote as e:
            raise HTTPException(503, f"missing quote: {e}") from e

    return app
