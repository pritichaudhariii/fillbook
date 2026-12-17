"""Position accounting under two cost methods.

Both take signed quantities, handle shorts, and split a fill that crosses through zero into a
close and an open. cost_basis is signed: negative for a short (the proceeds received).
"""

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from fillbook.model import Fill, Instrument

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class Position:
    symbol: str
    multiplier: int
    qty: Decimal
    cost_basis: Decimal
    realized: Decimal

    def unrealized(self, mark: Decimal) -> Decimal:
        return self.qty * mark * self.multiplier - self.cost_basis

    def total_pnl(self, mark: Decimal) -> Decimal:
        return self.realized + self.unrealized(mark)


@dataclass(slots=True)
class Lot:
    qty: Decimal
    price: Decimal


class FifoBook:
    """Closes the oldest open lot first."""

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.multiplier = Instrument.parse(symbol).multiplier
        self.lots: deque[Lot] = deque()
        self.realized = ZERO

    def apply(self, signed_qty: Decimal, price: Decimal) -> None:
        remaining = signed_qty
        while remaining and self.lots and (self.lots[0].qty > 0) != (remaining > 0):
            lot = self.lots[0]
            size = min(abs(lot.qty), abs(remaining))
            closed = size if lot.qty > 0 else -size
            self.realized += closed * (price - lot.price) * self.multiplier
            lot.qty -= closed
            remaining += closed
            if not lot.qty:
                self.lots.popleft()
        if remaining:
            self.lots.append(Lot(remaining, price))

    def position(self) -> Position:
        qty = sum((lot.qty for lot in self.lots), ZERO)
        cost = sum((lot.qty * lot.price for lot in self.lots), ZERO) * self.multiplier
        return Position(self.symbol, self.multiplier, qty, cost, self.realized)


class AverageCostBook:
    """One blended price per position, which is how the simulated broker reports cost."""

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.multiplier = Instrument.parse(symbol).multiplier
        self.qty = ZERO
        self.cost = ZERO
        self.realized = ZERO

    def apply(self, signed_qty: Decimal, price: Decimal) -> None:
        remaining = signed_qty
        if self.qty and (self.qty > 0) != (remaining > 0):
            size = min(abs(self.qty), abs(remaining))
            closed = size if self.qty > 0 else -size
            # Dividing last, and zeroing a flat position, keeps rounding from accumulating.
            released = self.cost if closed == self.qty else self.cost * closed / self.qty
            self.realized += closed * price * self.multiplier - released
            self.cost -= released
            self.qty -= closed
            remaining += closed
        if remaining:
            self.qty += remaining
            self.cost += remaining * price * self.multiplier

    def position(self) -> Position:
        return Position(self.symbol, self.multiplier, self.qty, self.cost, self.realized)


def build(
    fills: Iterable[Fill], book: type[FifoBook] | type[AverageCostBook]
) -> dict[str, Position]:
    """Fold fills in the order given. Callers choose the order; see model.execution_order."""
    books: dict[str, FifoBook | AverageCostBook] = {}
    for f in fills:
        if f.symbol not in books:
            books[f.symbol] = book(f.symbol)
        books[f.symbol].apply(f.signed_qty, f.price)
    return {symbol: b.position() for symbol, b in books.items()}
