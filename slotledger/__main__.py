import argparse
from pathlib import Path

import uvicorn

from .store import migrate, sweep

parser = argparse.ArgumentParser()
parser.add_argument("command", choices=["serve", "migrate", "sweep", "race"])
parser.add_argument(
    "--export", type=Path, help="Write anonymous race outcomes for PgTrial"
)
args = parser.parse_args()
migrate()
if args.command == "serve":
    uvicorn.run("slotledger.api:app", host="127.0.0.1", port=8080)
elif args.command == "sweep":
    print("Expired", sweep())
elif args.command == "race":
    from .race import race

    print(race(export=args.export))
