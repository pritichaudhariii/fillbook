# fillbook

An append-only ledger for equity and option fills, with a reconciliation job and a small risk
engine on top. Python 3.12, asyncio, SQLAlchemy 2 and PostgreSQL 17.

**The broker here is simulated.** It is a seeded generator that trades 40 made-up symbols (30
equities, 10 options), reports positions on average cost, and delivers fills late, out of order and
more than once. This project has never been connected to Alpaca or any other broker, and contains no
real market or account data.

![Symbols with a wrong FIFO cost out of 40: plain insert 40, deduplicated in arrival order 33, fillbook 0](docs/results.svg)

## The problem

A broker's fill feed is at-least-once. If each delivery is simply inserted and summed, two things
go wrong:

1. **Duplicates** change the position.
2. **Arrival order** changes FIFO cost and realized P&L, even after duplicates are removed. FIFO
   closes the oldest lot, and "oldest" means execution time, not the time a message arrived.

The second is easy to miss because the share count is right.

## Result

20,000 unique fills, each delivered twice (40,000 deliveries), 5% of them up to 10 minutes late.
Distance from the broker's true tape at the end of the session:

| Ingest path | Symbols with wrong quantity | Quantity drift (units) | Symbols with wrong FIFO cost | Realized P&L drift |
|---|---|---|---|---|
| Plain insert, arrival order | 40 of 40 | 81,911 | 40 of 40 | $366,198.46 |
| Deduplicated, arrival order | 0 | 0 | 33 of 40 | $1,753.75 |
| fillbook | 0 | 0 | 0 | $0.00 |

Drift is the sum of absolute differences over symbols; units are shares or contracts.

Reconciliation ran 78 times, every 5 simulated minutes:

- At the close, **38 of 40 symbols** had a cost-basis break and none had a quantity break. All 38 are
  explained by the method: the broker uses average cost and the ledger uses FIFO lots.
- During the session there were 902 quantity breaks, at least one in every run. These are fills the
  broker had executed but not yet delivered. They cleared once the fills arrived.
- Total P&L at mid is -$162,911.09 under both methods. Only the split differs: realized is
  -$101,239.39 on FIFO and -$91,318.89 on average cost.

From [results/replay.json](results/replay.json), written by
`uv run fillbook replay --out results/replay.json` (seed 7) on an Apple M2 with PostgreSQL in Docker;
18.6 seconds. The symbols trade at random, so the counts describe this generator, not a real account.

## How it works

```
simulated broker --deliveries--> ledger.ingest --> fills (append-only) --> FIFO lots --> risk, API
        \--statement (average cost)--------------> reconcile <--/   \--> recon_runs, recon_breaks
```

- **Append-only in the database.** A trigger rejects `UPDATE`, `DELETE` and `TRUNCATE` on `fills`.
- **Idempotent.** `execution_id` is unique and inserts use `ON CONFLICT DO NOTHING`. A repeated ID
  with *different* contents is not applied, but is written to `fill_conflicts` instead of vanishing.
- **Concurrent consumers.** Each batch is inserted in execution ID order. Without that, two
  consumers replaying the same fills in opposite orders deadlock on the unique index.
- **Ordering.** Lots are built by `(executed_at, execution_id)`. A late fill therefore changes
  realized P&L that was already reported, which is correct: the earlier number was wrong. The ID
  tie-break is arbitrary but repeatable.
- **Lots.** Shorts work, and a fill that crosses through zero is split into a close and an open. An
  option contract is 100 shares. Money is `Decimal` in Python and `NUMERIC` in PostgreSQL.
- **Break classes.** `quantity`: fills are missing or extra. `cost_method`: same quantity, and the
  ledger recomputed on average cost matches the broker to the cent. `cost_unexplained`: same
  quantity, but average cost does not explain it.
- **Risk.** Gross exposure, Black-Scholes option delta, limits, and intraday P&L computed from cash
  flows, so no cost method is involved. An option whose spread is over 10% of mid is marked at the
  bid if long and at the ask if short; in this run that lowers value by $10,004.

The third break class came from a wrong assumption. The first version asserted it would never occur.
With seed 11, two late sells and a late buy netted to zero, so the quantity matched while the cost did
not. A quantity check alone cannot see that.

## Run it

Needs [uv](https://docs.astral.sh/uv/) and Docker.

```
docker run -d --name fillbook-pg -p 55433:5432 -e POSTGRES_USER=fillbook \
  -e POSTGRES_PASSWORD=fillbook -e POSTGRES_DB=fillbook postgres:17-alpine
uv sync
uv run fillbook replay --check   # 3,000 fills; exits 1 if a conclusion above fails
uv run fillbook replay           # 20,000 fills
uv run fillbook serve            # after a full replay: localhost:8080/docs
```

`replay` drops and recreates the fillbook tables. Set `DATABASE_URL` to use another database.
Endpoints: `GET /positions`, `/reconciliations/latest`, `/risk`.

## Tests

`uv run pytest` needs the same PostgreSQL and uses its own schema. It covers:

- Hypothesis properties: lots sum to the signed quantity, and total P&L under both cost methods
  equals an independent cash-flow calculation.
- A 20,000-fill replay, each fill delivered twice, ending with zero drift.
- The trigger, redelivery, conflicting contents, timestamp ties and concurrent consumers.
- Black-Scholes against a textbook value and against a numerical slope.

Removing the trigger, the conflict record, the insert order, the execution-time ordering or the ask
mark for shorts each makes at least one test fail.

## Design choices

- **Positions are rebuilt from all fills on every read.** Nothing cached can drift and late fills
  need no special case, but cost grows with history. Long histories would need daily snapshots.
- **Reconciliation compares as of now**, so in-flight fills show up as quantity breaks. A real desk
  would add a grace period before alerting; here every break is stored.
- **A missing quote is an error**, not a zero. Risk returns 503 rather than a number that is too low.

## What this does not do

- No Alpaca client and no live feed.
- The 5-minute loop (`recon.run_every`) is tested with short intervals. The replay steps a simulated
  clock instead, and no process has run the loop for a real trading day.
- The simulated broker and the average-cost check share one implementation. A match shows the fills
  agree; the arithmetic is covered by the property tests, not by an outside broker.
- No broker corrections or busts, fees, splits, dividends, exercise, assignment or expiry.
- Black-Scholes is European without dividends; listed US equity options are American.
- A table owner can disable the trigger. Production would use a separate role with INSERT and SELECT.
- The API has no authentication and limits only report breaches; nothing blocks an order.
