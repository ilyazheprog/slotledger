"""One transaction per command. The tenant lock lasts until commit."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

type DB = psycopg.Connection[DictRow]
type Result = tuple[int, dict[str, Any]]
type Resource = Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,48}$")]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


class Period(Command):
    resources: list[Resource] = Field(min_length=1, max_length=12)
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def check_period(self) -> "Period":
        if self.end <= self.start or len(set(self.resources)) != len(self.resources):
            raise ValueError("Choose distinct resources and a positive interval")
        self.resources.sort()
        return self


class Hold(Period):
    ttl_seconds: int = Field(default=300, ge=1, le=3600)


def connect() -> DB:
    return psycopg.connect(
        row_factory=dict_row, options="-c timezone=UTC -c lock_timeout=15000"
    )


def migrate() -> None:
    with connect() as db:
        db.execute(Path(__file__).with_name("schema.sql").read_text())


def lock(db: DB, tenant: UUID) -> datetime:
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s::text,0))", (tenant,))
    row = db.execute("SELECT clock_timestamp() AS now").fetchone()
    assert row and isinstance(row["now"], datetime)
    return row["now"]


def journal(db: DB, tenant: UUID, booking: UUID, event: str) -> dict[str, Any]:
    row = db.execute(
        """INSERT INTO history(tenant,id,event,snapshot)
        SELECT tenant,id,%s,to_jsonb(b) FROM booking b WHERE tenant=%s AND id=%s
        RETURNING snapshot""",
        (event, tenant, booking),
    ).fetchone()
    assert row and isinstance(row["snapshot"], dict)
    return row["snapshot"]


def expire(db: DB, tenant: UUID, now: datetime) -> int:
    due = db.execute(
        """UPDATE booking SET state='expired'
        WHERE tenant=%s AND state='held' AND expires<=%s RETURNING id""",
        (tenant, now),
    ).fetchall()
    for item in due:
        db.execute("DELETE FROM claim WHERE tenant=%s AND id=%s", (tenant, item["id"]))
        journal(db, tenant, item["id"], "expired")
    return len(due)


def sweep() -> int:
    with connect() as db:
        tenants = db.execute(
            "SELECT DISTINCT tenant FROM booking WHERE state='held' AND expires<=now()"
        ).fetchall()
    count = 0
    for row in tenants:
        with connect() as db:
            tenant = row["tenant"]
            count += expire(db, tenant, lock(db, tenant))
    return count


def apply(
    db: DB, tenant: UUID, now: datetime, command: Command, action: str, booking: UUID
) -> Result:
    if isinstance(command, Hold):
        db.execute(
            """INSERT INTO booking VALUES (%s,%s,'held',%s,%s,%s,%s + %s * interval '1 second')""",
            (
                tenant,
                booking,
                command.resources,
                command.start,
                command.end,
                now,
                command.ttl_seconds,
            ),
        )
    else:
        row = db.execute(
            "SELECT state FROM booking WHERE tenant=%s AND id=%s", (tenant, booking)
        ).fetchone()
        if not row:
            return 404, {"error": "unknown_booking"}
        if row["state"] not in ("held", "confirmed") or (
            action == "confirm" and row["state"] != "held"
        ):
            return 409, {"error": "invalid_transition", "state": row["state"]}
        if action in ("cancel", "move"):
            db.execute("DELETE FROM claim WHERE tenant=%s AND id=%s", (tenant, booking))
        if isinstance(command, Period):
            db.execute(
                "UPDATE booking SET resources=%s,starts=%s,ends=%s WHERE tenant=%s AND id=%s",
                (command.resources, command.start, command.end, tenant, booking),
            )
        else:
            db.execute(
                "UPDATE booking SET state=%s WHERE tenant=%s AND id=%s",
                ("confirmed" if action == "confirm" else "cancelled", tenant, booking),
            )
    if isinstance(command, Period):
        for resource in command.resources:
            db.execute(
                "INSERT INTO claim VALUES (%s,%s,%s,tstzrange(%s,%s,'[)'))",
                (tenant, booking, resource, command.start, command.end),
            )
    event = {
        "hold": "held",
        "confirm": "confirmed",
        "cancel": "cancelled",
        "move": "moved",
    }[action]
    return (201 if action == "hold" else 200), journal(db, tenant, booking, event)


def execute(
    tenant: UUID, command: Command, action: str = "hold", booking: UUID | None = None
) -> Result:
    if not (
        (action == "hold" and type(command) is Hold and booking is None)
        or (action == "move" and type(command) is Period and booking is not None)
        or (
            action in ("confirm", "cancel")
            and type(command) is Command
            and booking is not None
        )
    ):
        raise ValueError("Invalid command")
    payload = {
        "action": action,
        "target": str(booking) if booking else None,
        **command.model_dump(mode="json"),
    }
    with connect() as db:
        now = lock(db, tenant)
        previous = db.execute(
            "SELECT * FROM receipt WHERE tenant=%s AND request_id=%s",
            (tenant, command.request_id),
        ).fetchone()
        if previous:
            if previous["command"] != payload:
                return 409, {"error": "request_id_reused"}
            return previous["status"], previous["response"]
        expire(db, tenant, now)
        try:
            # A savepoint restores all old claims on a failed move.
            with db.transaction():
                status, body = apply(
                    db, tenant, now, command, action, booking or uuid4()
                )
        except psycopg.errors.ExclusionViolation:
            status, body = 409, {"error": "unavailable"}
        db.execute(
            "INSERT INTO receipt VALUES (%s,%s,%s,%s,%s)",
            (tenant, command.request_id, Jsonb(payload), status, Jsonb(body)),
        )
        return status, body


def events(tenant: UUID) -> list[DictRow]:
    with connect() as db:
        return db.execute(
            """SELECT sequence,event,recorded,snapshot FROM history
            WHERE tenant=%s ORDER BY sequence""",
            (tenant,),
        ).fetchall()
