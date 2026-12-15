"""A burst of independent clients, followed by a lost-response retry."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

from .store import Hold, Result, connect, execute


def race(size: int = 100, export: Path | None = None) -> str:
    tenant = uuid4()
    gate = Barrier(size, timeout=30)
    start = datetime(2035, 5, 8, 12, tzinfo=UTC)
    requests = [
        Hold(
            request_id=uuid4(),
            start=start,
            end=start + timedelta(hours=1),
            resources=["studio", "camera"],
        )
        for _ in range(size)
    ]

    def contest(cmd: Hold) -> Result:
        gate.wait()
        return execute(tenant, cmd)

    with ThreadPoolExecutor(max_workers=size) as pool:
        results = list(pool.map(contest, requests))
    winners = [i for i, (code, _) in enumerate(results) if code == 201]
    rejected = results.count((409, {"error": "unavailable"}))
    if len(winners) != 1 or rejected != size - 1:
        raise RuntimeError(
            f"Unexpected outcomes: {len(winners)} held, {rejected} conflicts"
        )
    winner = winners[0]
    if execute(tenant, requests[winner]) != results[winner]:
        raise RuntimeError("The winner changed on retry")
    with connect() as db:
        counts = db.execute(
            """SELECT
          (SELECT count(*) FROM booking WHERE tenant=%s AND state='held') AS held,
          (SELECT count(*) FROM claim WHERE tenant=%s) AS claims,
          (SELECT count(*) FROM receipt WHERE tenant=%s) AS receipts,
          (SELECT count(*) FROM history WHERE tenant=%s) AS events""",
            (tenant, tenant, tenant, tenant),
        ).fetchone()
    if counts != {"held": 1, "claims": 2, "receipts": size, "events": 1}:
        raise RuntimeError(f"Database invariants failed: {counts}")
    if export:
        export.write_text(
            json.dumps({"version": 1, "outcomes": [s for s, _ in results]}, indent=2)
            + "\n"
        )
    return f"{size} clients | 1 held | {rejected} conflicts | 2 resources | retry matched | 1 event"
