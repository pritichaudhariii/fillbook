from datetime import timedelta

from httpx import ASGITransport, AsyncClient

from fillbook.api import create_app
from fillbook.broker import SESSION, SESSION_OPEN, SimulatedBroker
from fillbook.experiment import LIMITS, check, run


def test_broker_is_deterministic_and_delivers_out_of_order():
    a, b = SimulatedBroker(1, 500), SimulatedBroker(1, 500)
    queue = a.deliveries()
    assert queue == b.deliveries()
    assert len(queue) == 1000
    times = [d.fill.executed_at for d in queue]
    assert times != sorted(times)
    assert all(d.at >= d.fill.executed_at for d in queue)


async def test_replay_of_20k_duplicated_fills_ends_with_zero_drift(ledger):
    result = await run(ledger, seed=11, fills=20_000)
    assert result["deliveries"] == 40_000
    assert check(result) == []


async def test_api_serves_what_the_replay_stored(ledger):
    close = SESSION_OPEN + SESSION
    quotes = SimulatedBroker(3, 400).quotes(close.date())
    app = create_app(ledger, lambda: quotes, LIMITS, lambda: close + timedelta(minutes=1))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        assert (await client.get("/reconciliations/latest")).status_code == 404
        result = await run(ledger, seed=3, fills=400)
        positions = (await client.get("/positions")).json()
        latest = (await client.get("/reconciliations/latest")).json()
        risk = (await client.get("/risk")).json()
        quotes.clear()
        assert (await client.get("/risk")).status_code == 503
    assert len(positions) == result["symbols"]
    assert len(latest["breaks"]) == sum(result["reconciliation"]["final_breaks"].values())
    assert risk["gross_exposure"] == str(result["risk"]["gross_exposure"])
