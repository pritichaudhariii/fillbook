"""fillbook replay | fillbook serve"""

import argparse
import asyncio
import json
import os
import platform
import sys
from pathlib import Path
from typing import Any

import uvicorn
from sqlalchemy.ext.asyncio import create_async_engine

from fillbook.api import create_app
from fillbook.broker import SESSION, SESSION_OPEN, SimulatedBroker
from fillbook.experiment import LIMITS, check, run
from fillbook.ledger import Ledger

DEFAULT_URL = "postgresql+asyncpg://fillbook:fillbook@localhost:55433/fillbook"


async def _replay(url: str, seed: int, fills: int) -> dict[str, Any]:
    engine = create_async_engine(url)
    try:
        ledger = Ledger(engine)
        await ledger.drop_schema()
        await ledger.create_schema()
        result = await run(ledger, seed=seed, fills=fills)
    finally:
        await engine.dispose()
    result["machine"] = (
        f"{platform.system()} {platform.machine()}, Python {platform.python_version()}"
    )
    result["failed_claims"] = check(result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(prog="fillbook", description=__doc__)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL", DEFAULT_URL))
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--fills", type=int, default=20_000)
    sub = parser.add_subparsers(dest="command", required=True)
    replay = sub.add_parser("replay", help="DROPS the fillbook tables, then replays a session")
    replay.add_argument("--check", action="store_true", help="3,000 fills; same assertions")
    replay.add_argument("--out", type=Path)
    sub.add_parser("serve", help="read endpoints over the last replay (same --seed and --fills)")
    args = parser.parse_args()
    if args.command == "replay":
        fills = 3_000 if args.check else args.fills
        result = asyncio.run(_replay(args.database_url, args.seed, fills))
        text = json.dumps(result, indent=2, default=str)
        print(text)
        if args.out:
            args.out.write_text(text + "\n")
        sys.exit(1 if result["failed_claims"] else 0)
    close = SESSION_OPEN + SESSION
    quotes = SimulatedBroker(args.seed, args.fills).quotes(close.date())
    ledger = Ledger(create_async_engine(args.database_url))
    uvicorn.run(create_app(ledger, lambda: quotes, LIMITS, lambda: close), port=8080)
