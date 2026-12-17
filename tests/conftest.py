import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from fillbook.cli import DEFAULT_URL
from fillbook.ledger import Ledger
from fillbook.model import Fill, Side

T0 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)


def fill(
    execution_id: str, qty: int | str, price: str, minute: int = 0, symbol: str = "EQAA"
) -> Fill:
    """Negative qty sells."""
    signed = Decimal(qty)
    side = Side.BUY if signed > 0 else Side.SELL
    at = T0 + timedelta(minutes=minute)
    return Fill(execution_id, symbol, side, abs(signed), Decimal(price), at)


@pytest.fixture
async def ledger() -> AsyncIterator[Ledger]:
    """A fresh schema per test, so tests never touch tables left by a replay."""
    url = os.environ.get("DATABASE_URL", DEFAULT_URL)
    admin = create_async_engine(url)
    async with admin.begin() as conn:
        await conn.execute(text("DROP SCHEMA IF EXISTS fillbook_test CASCADE"))
        await conn.execute(text("CREATE SCHEMA fillbook_test"))
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": "fillbook_test"}}
    )
    book = Ledger(engine)
    await book.create_schema()
    yield book
    await engine.dispose()
    async with admin.begin() as conn:
        await conn.execute(text("DROP SCHEMA fillbook_test CASCADE"))
    await admin.dispose()
