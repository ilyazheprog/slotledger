**English** · [Русский](README.ru.md)

# SlotLedger

[![CI](https://github.com/ilyazheprog/slotledger/actions/workflows/ci.yml/badge.svg)](https://github.com/ilyazheprog/slotledger/actions/workflows/ci.yml)

One studio. One camera. A hundred clients want both for the same hour. This Python reservation API uses PostgreSQL to make the decision and stores a receipt for each request. Losing the response and retrying should give you the same booking.

![The browser lab after a race with one accepted hold and 99 conflicts](docs/race.png)

## Run the experiment

Use Linux, Bash, Python 3.12+, uv and PostgreSQL 16 with the server tools and btree_gist installed. On Ubuntu 24.04 the PostgreSQL packages are `postgresql-16` and `postgresql-client-16`. Run as a regular user. Each invocation of [scripts/local](scripts/local) starts a fresh database on a private Unix socket, then removes it when the command exits.

```sh
git clone https://github.com/ilyazheprog/slotledger.git
cd slotledger
uv sync --locked
scripts/local uv run python -m slotledger race --export race.json
```

```text
100 clients | 1 held | 99 conflicts | 2 resources | retry matched | 1 event
```

The [CLI](slotledger/race.py) releases 100 Python threads at a barrier. Each opens a separate database connection. It retries the winner and checks actual row counts in four tables. A connection error fails the run. The optional JSON file contains a format version and the ordered response codes for [PgTrial](https://github.com/ilyazheprog/pgtrial).

For the browser lab, run `scripts/local uv run python -m slotledger serve` and open [localhost](http://127.0.0.1:8080/). Click **Run**, **Replay**, **Confirm**, then **Cancel**. The first two operations should produce only one event between them. The browser may queue requests. Use the CLI for the coordinated burst.

## API

Open [interactive docs](http://127.0.0.1:8080/docs) with the server running. Each tenant and request ID is a UUID.

| Method and path | Body |
| --- | --- |
| POST /{tenant}/holds | Example below |
| POST /{tenant}/bookings/{id}/move | New request ID, resources, start and end |
| POST /{tenant}/bookings/{id}/confirm | New request ID |
| POST /{tenant}/bookings/{id}/cancel | New request ID |
| GET /{tenant}/events | No body. Returns the event log in sequence order |

```json
{
  "request_id": "1ca1ff42-6a80-42ef-96b8-8cfbf7823a20",
  "resources": ["studio", "camera"],
  "start": "2035-05-08T12:00:00Z",
  "end": "2035-05-08T13:00:00Z",
  "ttl_seconds": 300
}
```

## What stays consistent

- [The schema](slotledger/schema.sql) represents occupancy as half-open time ranges. Adjacent bookings are valid. A GiST exclusion constraint blocks overlaps for the same tenant and resource.
- [The command handler](slotledger/store.py) serializes mutations within a tenant using a transaction advisory lock. This keeps the ordering simple but limits throughput for unrelated rooms in a busy tenant. A savepoint restores all old claims when one resource in a move is unavailable.
- The database clock determines expiry. New commands clear expired holds before applying their changes. The one-shot `sweep` command works against the same persistent database when explicitly configured via libpq. Reading the event log alone does not run cleanup.
- Matching retries return the original status and snapshot, including a rejected request. Reusing the key for a different action or payload returns HTTP 409. A receipt can predate later cancellation or expiry.

## Verification and limits

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy slotledger tests
scripts/local uv run python -m unittest -v
```

[Tests](tests/test_booking.py) cover cross-tenant access, simultaneous retries, rollback, expiration, timezone offsets and randomly generated intervals checked against a simple model. CI also runs ShellCheck and markdownlint.

This is a local engineering lab. Tenant IDs scope records but provide no authentication. The server has no payment processor, notification worker or automatic scheduler. Keep it on loopback. The command-line entry point creates tables in the selected database, so use the disposable launcher.

[Ilya Zhenetskij](https://ilyazheprog.com/en)
