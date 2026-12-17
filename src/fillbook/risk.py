"""Exposure, delta and P&L rederived from ledger positions.

Black-Scholes runs in floats because it is a model estimate. Marks, exposure and P&L stay Decimal.
"""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from fillbook.lots import ZERO, FifoBook, Position, build
from fillbook.model import Fill, Instrument


class MissingQuote(LookupError):
    """A held symbol has no quote. Risk refuses to guess a price."""


@dataclass(frozen=True, slots=True)
class Quote:
    bid: Decimal
    ask: Decimal
    implied_vol: float | None = None

    def __post_init__(self) -> None:
        if self.bid < 0 or self.ask < self.bid:
            raise ValueError(f"crossed or negative quote {self.bid}/{self.ask}")

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / 2


@dataclass(frozen=True, slots=True)
class Limits:
    gross_exposure: Decimal
    option_delta_shares: Decimal
    wide_spread: Decimal = Decimal("0.10")  # (ask - bid) / mid
    rate: float = 0.04


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def black_scholes(
    spot: float, strike: float, years: float, vol: float, rate: float, is_call: bool
) -> tuple[float, float]:
    """(price, delta) of a European option without dividends."""
    if years <= 0 or vol <= 0:
        intrinsic = spot - strike if is_call else strike - spot
        return max(intrinsic, 0.0), (0.0 if intrinsic <= 0 else 1.0 if is_call else -1.0)
    root = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + vol * vol / 2) * years) / root
    discounted = strike * math.exp(-rate * years)
    call = spot * _norm_cdf(d1) - discounted * _norm_cdf(d1 - root)
    if is_call:
        return call, _norm_cdf(d1)
    return call - spot + discounted, _norm_cdf(d1) - 1.0


def mark(instrument: Instrument, qty: Decimal, quote: Quote, wide_spread: Decimal) -> Decimal:
    """Mid, except an option with a wide spread is marked where it could be closed.

    That is the bid for a long and the ask for a short. Marking a short at the bid would
    understate the liability.
    """
    if instrument.is_option and quote.ask - quote.bid > wide_spread * quote.mid:
        return quote.bid if qty > 0 else quote.ask
    return quote.mid


@dataclass(frozen=True, slots=True)
class RiskReport:
    gross_exposure: Decimal
    option_delta_shares: Decimal
    market_value: Decimal
    realized: Decimal
    unrealized: Decimal
    haircut: Decimal
    haircut_symbols: tuple[str, ...]
    breaches: tuple[str, ...]


def _quote(quotes: Mapping[str, Quote], symbol: str) -> Quote:
    try:
        return quotes[symbol]
    except KeyError:
        raise MissingQuote(symbol) from None


def assess(
    positions: Iterable[Position], quotes: Mapping[str, Quote], today: date, limits: Limits
) -> RiskReport:
    """Gross exposure sums absolute market value; nothing nets against anything else."""
    gross = value = realized = unrealized = haircut = delta = ZERO
    wide = []
    for p in positions:
        realized += p.realized
        if not p.qty:
            continue
        inst, quote = Instrument.parse(p.symbol), _quote(quotes, p.symbol)
        price = mark(inst, p.qty, quote, limits.wide_spread)
        position_value = p.qty * price * p.multiplier
        gross += abs(position_value)
        value += position_value
        unrealized += p.unrealized(price)
        if price != quote.mid:
            haircut += p.qty * (quote.mid - price) * p.multiplier
            wide.append(p.symbol)
        if inst.expiry is not None and inst.strike is not None:
            if quote.implied_vol is None:
                raise MissingQuote(f"{p.symbol}: no implied volatility")
            spot = float(_quote(quotes, inst.underlying).mid)
            years = (inst.expiry - today).days / 365
            _, unit = black_scholes(
                spot, float(inst.strike), years, quote.implied_vol, limits.rate, bool(inst.is_call)
            )
            delta += p.qty * p.multiplier * Decimal(f"{unit:.6f}")
    breaches = []
    if gross > limits.gross_exposure:
        breaches.append("gross_exposure")
    if abs(delta) > limits.option_delta_shares:
        breaches.append("option_delta")
    return RiskReport(
        gross, delta, value, realized, unrealized, haircut, tuple(wide), tuple(breaches)
    )


def intraday_pnl(
    fills: list[Fill],
    session_open: datetime,
    open_marks: Mapping[str, Decimal],
    marks: Mapping[str, Decimal],
) -> Decimal:
    """Change in value since the open, less the cash put in by today's fills.

    Needs no cost method, so FIFO and average cost cannot disagree about it.
    """
    before = build([f for f in fills if f.executed_at < session_open], FifoBook)
    now = build(fills, FifoBook)
    opening = sum((p.qty * open_marks[s] * p.multiplier for s, p in before.items() if p.qty), ZERO)
    closing = sum((p.qty * marks[s] * p.multiplier for s, p in now.items() if p.qty), ZERO)
    spent = sum(
        (
            f.signed_qty * f.price * Instrument.parse(f.symbol).multiplier
            for f in fills
            if f.executed_at >= session_open
        ),
        ZERO,
    )
    return closing - opening - spent
