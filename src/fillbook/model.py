"""Instruments and fills. Money and quantities are Decimal; floats never enter the ledger."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

_OCC = re.compile(r"^([A-Z]{1,6})(\d{6})([CP])(\d{8})$")
OPTION_MULTIPLIER = 100


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True, slots=True)
class Instrument:
    symbol: str
    underlying: str
    multiplier: int
    expiry: date | None = None
    strike: Decimal | None = None
    is_call: bool | None = None

    @property
    def is_option(self) -> bool:
        return self.expiry is not None

    @classmethod
    def parse(cls, symbol: str) -> "Instrument":
        """Read an OCC option symbol (AAPL261218C00200000); anything else is an equity."""
        m = _OCC.match(symbol)
        if m is None:
            return cls(symbol, symbol, 1)
        root, ymd, right, strike = m.groups()
        expiry = datetime.strptime(ymd, "%y%m%d").replace(tzinfo=UTC).date()
        return cls(symbol, root, OPTION_MULTIPLIER, expiry, Decimal(strike) / 1000, right == "C")


@dataclass(frozen=True, slots=True)
class Fill:
    execution_id: str
    symbol: str
    side: Side
    qty: Decimal
    price: Decimal
    executed_at: datetime

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError(f"{self.execution_id}: qty must be positive, got {self.qty}")
        if self.price < 0:
            raise ValueError(f"{self.execution_id}: negative price {self.price}")
        if self.executed_at.tzinfo is None:
            raise ValueError(f"{self.execution_id}: executed_at needs a timezone")

    @property
    def signed_qty(self) -> Decimal:
        return self.qty if self.side is Side.BUY else -self.qty


def execution_order(fills: Iterable[Fill]) -> list[Fill]:
    """The only order lots may be built in. Arrival order is never used.

    Two fills with the same timestamp are ordered by execution ID: arbitrary, but the same on
    every rebuild.
    """
    return sorted(fills, key=lambda f: (f.executed_at, f.execution_id))
