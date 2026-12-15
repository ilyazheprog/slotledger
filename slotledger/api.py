from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from .store import Command, Hold, Period, Result, events, execute

app = FastAPI(
    title="SlotLedger",
    version="0.1.0",
    description="Local lab. Tenant IDs scope data, they do not authenticate users.",
)


def reply(result: Result) -> JSONResponse:
    status, data = result
    return JSONResponse(data, status_code=status)


@app.post("/{tenant}/holds", status_code=201)
def hold(tenant: UUID, body: Hold) -> JSONResponse:
    return reply(execute(tenant, body))


@app.post("/{tenant}/bookings/{booking}/move")
def move(tenant: UUID, booking: UUID, body: Period) -> JSONResponse:
    return reply(execute(tenant, body, "move", booking))


@app.post("/{tenant}/bookings/{booking}/{action}")
def transition(
    tenant: UUID, booking: UUID, action: Literal["confirm", "cancel"], body: Command
) -> JSONResponse:
    return reply(execute(tenant, body, action, booking))


@app.get("/{tenant}/events")
def history(tenant: UUID) -> list[dict[str, Any]]:
    return events(tenant)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def dashboard() -> str:
    return Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")
