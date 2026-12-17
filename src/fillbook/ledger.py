"""The PostgreSQL ledger: append-only in the database, idempotent on execution ID."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import (
    DDL,
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Identity,
    MetaData,
    Numeric,
    Table,
    Text,
    event,
    func,
    insert,
    select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from fillbook.model import Fill, Side

metadata = MetaData()


def _fill_columns(unique: bool) -> list[Column[Any]]:
    return [
        Column("id", BigInteger, Identity(always=True), primary_key=True),
        Column("execution_id", Text, nullable=False, unique=unique),
        Column("symbol", Text, nullable=False),
        Column("side", Text, nullable=False),
        Column("qty", Numeric(20, 6), nullable=False),
        Column("price", Numeric(20, 6), nullable=False),
        Column("executed_at", DateTime(timezone=True), nullable=False),
        Column("received_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    ]


fills = Table("fills", metadata, *_fill_columns(unique=True))
# Same shape, no unique key. Kept so the replay can show what the key prevents.
fills_naive = Table("fills_naive", metadata, *_fill_columns(unique=False))
# Same execution ID, different contents. DO NOTHING alone would drop these silently.
fill_conflicts = Table("fill_conflicts", metadata, *_fill_columns(unique=False))

recon_runs = Table(
    "recon_runs",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("as_of", DateTime(timezone=True), nullable=False),
    Column("symbols", BigInteger, nullable=False),
)
recon_breaks = Table(
    "recon_breaks",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("run_id", ForeignKey("recon_runs.id"), nullable=False, index=True),
    Column("symbol", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("ledger_qty", Numeric(20, 6), nullable=False),
    Column("broker_qty", Numeric(20, 6), nullable=False),
    Column("ledger_cost", Numeric(24, 2), nullable=False),
    Column("broker_cost", Numeric(24, 2), nullable=False),
)

_REJECT = DDL(  # type: ignore[no-untyped-call]
    """
CREATE OR REPLACE FUNCTION fillbook_reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '%% on %% rejected: the ledger is append-only', TG_OP, TG_TABLE_NAME
    USING ERRCODE = 'restrict_violation';
END $$
"""
)
_TRIGGER = DDL(  # type: ignore[no-untyped-call]
    """
CREATE TRIGGER fills_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON fills
FOR EACH STATEMENT EXECUTE FUNCTION fillbook_reject_change()
"""
)
event.listen(fills, "after_create", _REJECT)
event.listen(fills, "after_create", _TRIGGER)

# PostgreSQL stores six decimals; anything finer would be rounded and look like a conflict later.
MAX_SCALE = 6


@dataclass(frozen=True, slots=True)
class IngestResult:
    delivered: int
    inserted: int
    conflicts: int


def _row(f: Fill) -> dict[str, Any]:
    for value in (f.qty, f.price):
        if value != round(value, MAX_SCALE):
            raise ValueError(f"{f.execution_id}: {value} has more than {MAX_SCALE} decimals")
    return {
        "execution_id": f.execution_id,
        "symbol": f.symbol,
        "side": f.side.value,
        "qty": f.qty,
        "price": f.price,
        "executed_at": f.executed_at,
    }


class Ledger:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def create_schema(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(metadata.create_all)

    async def drop_schema(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(metadata.drop_all)

    async def ingest(self, batch: Sequence[Fill]) -> IngestResult:
        """Record a delivery. Safe to repeat, reorder, or run from several consumers at once."""
        if not batch:
            return IngestResult(0, 0, 0)
        # One lock order for every writer: two consumers inserting the same IDs in opposite
        # orders would otherwise deadlock on the unique index.
        rows = sorted((_row(f) for f in batch), key=lambda r: str(r["execution_id"]))
        async with self.engine.begin() as conn:
            statement = (
                pg_insert(fills)
                .values(rows)
                .on_conflict_do_nothing(index_elements=["execution_id"])
                .returning(fills.c.execution_id)
            )
            inserted = len((await conn.execute(statement)).all())
            bad: list[dict[str, Any]] = []
            if inserted < len(rows):
                ids = {r["execution_id"] for r in rows}
                stored = {
                    r["execution_id"]: r
                    for r in (
                        await conn.execute(select(fills).where(fills.c.execution_id.in_(ids)))
                    ).mappings()
                }
                bad = [r for r in rows if any(stored[r["execution_id"]][k] != r[k] for k in r)]
                if bad:
                    await conn.execute(insert(fill_conflicts), bad)
        return IngestResult(len(rows), inserted, len(bad))

    async def ingest_naive(self, batch: Sequence[Fill]) -> None:
        """Insert whatever arrives. Only the replay experiment uses this."""
        if batch:
            async with self.engine.begin() as conn:
                await conn.execute(insert(fills_naive).values([_row(f) for f in batch]))

    async def read(
        self, *, as_of: datetime | None = None, naive: bool = False, by_arrival: bool = False
    ) -> list[Fill]:
        """Fills in execution order, the order FIFO needs. by_arrival is the naive reading."""
        t = fills_naive if naive else fills
        q = select(t.c.execution_id, t.c.symbol, t.c.side, t.c.qty, t.c.price, t.c.executed_at)
        if as_of is not None:
            q = q.where(t.c.executed_at <= as_of)
        # Byte order, so that SQL and Python break timestamp ties the same way.
        q = (
            q.order_by(t.c.id)
            if by_arrival
            else q.order_by(t.c.executed_at, t.c.execution_id.collate("C"))
        )
        async with self.engine.connect() as conn:
            rows = (await conn.execute(q)).all()
        return [Fill(r[0], r[1], Side(r[2]), r[3], r[4], r[5]) for r in rows]
