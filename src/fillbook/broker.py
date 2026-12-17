"""A seeded, simulated broker. No real account, market data or network is involved.

It keeps the true tape, reports positions on average cost, and delivers fills the way an
at-least-once feed may: late, out of order, and more than once.
"""

import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fillbook.lots import AverageCostBook, build
from fillbook.model import Fill, Instrument, Side, execution_order
from fillbook.recon import CENT, BrokerPosition
from fillbook.risk import Quote, black_scholes

SESSION_OPEN = datetime(2026, 12, 14, 14, 30, tzinfo=UTC)
SESSION = timedelta(hours=6, minutes=30)
EQUITIES = 30
OPTIONS = 10


@dataclass(frozen=True, slots=True)
class Delivery:
    at: datetime
    fill: Fill


def _cents(value: float) -> Decimal:
    return Decimal(f"{max(value, 0.01):.2f}")


class SimulatedBroker:
    """40 symbols: 30 equities and 10 options on the first 10 of them."""

    def __init__(self, seed: int, fills: int) -> None:
        self._rng = random.Random(seed)
        rng = self._rng
        equities = [f"EQ{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(EQUITIES)]
        self._spot = {s: rng.uniform(20, 400) for s in equities}
        self._vol = {s: rng.uniform(0.2, 0.6) for s in equities}
        self.options = [
            f"{s}270115{rng.choice('CP')}{round(self._spot[s]) * 1000:08d}"
            for s in equities[:OPTIONS]
        ]
        self.symbols = equities + self.options
        self.tape = execution_order(self._trade(n, fills) for n in range(fills))

    def _fair(self, symbol: str, today: date) -> float:
        inst = Instrument.parse(symbol)
        spot = self._spot[inst.underlying]
        if inst.expiry is None or inst.strike is None:
            return spot
        years = (inst.expiry - today).days / 365
        vol = self._vol[inst.underlying]
        return black_scholes(spot, float(inst.strike), years, vol, 0.04, bool(inst.is_call))[0]

    def _trade(self, n: int, total: int) -> Fill:
        rng = self._rng
        at = SESSION_OPEN + SESSION * ((n + rng.random()) / total)
        symbol = rng.choice(self.symbols)
        underlying = Instrument.parse(symbol).underlying
        self._spot[underlying] *= 1 + rng.gauss(0, 0.001)
        price = _cents(self._fair(symbol, at.date()) * (1 + rng.gauss(0, 0.0005)))
        qty = Decimal(rng.randint(1, 10) if symbol in self.options else rng.randint(1, 300))
        side = rng.choice((Side.BUY, Side.SELL))
        return Fill(f"{rng.getrandbits(64):016x}", symbol, side, qty, price, at)

    def deliveries(self, duplicates: int = 1) -> list[Delivery]:
        """Every fill once, plus this many repeats. 5% of first deliveries are minutes late."""
        rng = self._rng
        out = []
        for f in self.tape:
            late = rng.uniform(0, 600) if rng.random() < 0.05 else rng.uniform(0, 1)
            out.append(Delivery(f.executed_at + timedelta(seconds=late), f))
            for _ in range(duplicates):
                again = timedelta(seconds=late + rng.uniform(0, 1800))
                out.append(Delivery(f.executed_at + again, f))
        return sorted(out, key=lambda d: d.at)

    def statement(self, as_of: datetime) -> dict[str, BrokerPosition]:
        """Positions on average cost, rounded to the cent as a statement would print them."""
        positions = build((f for f in self.tape if f.executed_at <= as_of), AverageCostBook)
        return {
            s: BrokerPosition(s, p.qty, p.cost_basis.quantize(CENT)) for s, p in positions.items()
        }

    def quotes(self, today: date) -> dict[str, Quote]:
        """Closing quotes. Every third option gets a 30% spread, the rest 4%."""
        quotes = {}
        for i, symbol in enumerate(self.symbols):
            fair = self._fair(symbol, today)
            option = symbol in self.options
            half = (0.15 if i % 3 == 0 else 0.02) if option else 0.0002
            vol = self._vol[Instrument.parse(symbol).underlying] if option else None
            quotes[symbol] = Quote(_cents(fair * (1 - half)), _cents(fair * (1 + half)), vol)
        return quotes
