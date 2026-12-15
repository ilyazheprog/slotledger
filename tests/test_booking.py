import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from slotledger.api import app
from slotledger.race import race
from slotledger.store import (
    Command,
    Hold,
    Period,
    connect,
    events,
    execute,
    migrate,
    sweep,
)

BASE = datetime(2035, 5, 8, 12, tzinfo=UTC)


def request(*resources: str, hour: int = 0) -> Hold:
    return Hold(
        request_id=uuid4(),
        resources=list(resources),
        start=BASE + timedelta(hours=hour),
        end=BASE + timedelta(hours=hour + 1),
    )


class BookingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        migrate()

    def setUp(self) -> None:
        self.tenant = uuid4()
        self.a = request("a")
        code, body = execute(self.tenant, self.a)
        self.assertEqual(code, 201)
        self.booking_id = UUID(body["id"])

    def test_receipt_replay_and_namespace(self) -> None:
        migrate()
        self.assertEqual(UUID(execute(self.tenant, self.a)[1]["id"]), self.booking_id)
        self.assertEqual(len(events(self.tenant)), 1)
        self.assertEqual(
            execute(self.tenant, self.a.model_copy(update={"resources": ["b"]}))[1][
                "error"
            ],
            "request_id_reused",
        )
        other = uuid4()
        self.assertEqual(execute(other, self.a)[0], 201)
        self.assertEqual(
            execute(other, Command(request_id=uuid4()), "cancel", self.booking_id)[0],
            404,
        )

    def test_rollback_of_claims_and_failed_move(self) -> None:
        self.assertEqual(execute(self.tenant, request("c"))[0], 201)
        self.assertEqual(execute(self.tenant, request("b", "c"))[0], 409)
        self.assertEqual(execute(self.tenant, request("b"))[0], 201)
        move = Period(
            request_id=uuid4(), resources=["b"], start=self.a.start, end=self.a.end
        )
        self.assertEqual(execute(self.tenant, move, "move", self.booking_id)[0], 409)
        self.assertEqual(execute(self.tenant, request("a"))[0], 409)
        self.assertEqual(
            execute(
                self.tenant,
                move.model_copy(update={"resources": ["d"], "request_id": uuid4()}),
                "move",
                self.booking_id,
            )[0],
            200,
        )
        self.assertEqual(execute(self.tenant, request("a"))[0], 201)

    def test_adjacent_and_cancel(self) -> None:
        self.assertEqual(execute(self.tenant, request("a", hour=1))[0], 201)
        self.assertEqual(
            execute(
                self.tenant, Command(request_id=uuid4()), "confirm", self.booking_id
            )[1]["state"],
            "confirmed",
        )
        self.assertEqual(
            execute(
                self.tenant, Command(request_id=uuid4()), "cancel", self.booking_id
            )[1]["state"],
            "cancelled",
        )
        self.assertEqual(execute(self.tenant, request("a"))[0], 201)

    def backdate(self) -> None:
        with connect() as db:
            db.execute(
                "UPDATE booking SET expires=now()-interval '1 second' WHERE tenant=%s",
                (self.tenant,),
            )

    def test_expiry_without_worker(self) -> None:
        self.backdate()
        self.assertEqual(execute(self.tenant, request("a"))[0], 201)
        self.assertEqual(
            execute(
                self.tenant, Command(request_id=uuid4()), "confirm", self.booking_id
            )[0],
            409,
        )
        self.assertEqual(
            [r["event"] for r in events(self.tenant)], ["held", "expired", "held"]
        )

    def test_confirm_against_sweep(self) -> None:
        self.backdate()
        with ThreadPoolExecutor(2) as pool:
            worker = pool.submit(sweep)
            self.assertEqual(
                execute(
                    self.tenant, Command(request_id=uuid4()), "confirm", self.booking_id
                )[0],
                409,
            )
            worker.result()
        self.assertEqual([e["event"] for e in events(self.tenant)], ["held", "expired"])

    def test_one_hundred(self) -> None:
        self.assertIn("99 conflicts", race())

    def test_http_and_timezones(self) -> None:
        with TestClient(app) as client:
            url = f"/{self.tenant}/holds"
            data = self.a.model_dump(mode="json")
            self.assertEqual(client.post(url, json=data).status_code, 201)
            data["start"] = "2035-05-08T12:00:00"
            self.assertEqual(client.post(url, json=data).status_code, 422)
            data.update(start="2035-05-08T19:00:00+07:00", request_id=str(uuid4()))
            self.assertEqual(client.post(url, json=data).status_code, 409)
            self.assertEqual(
                client.post(
                    f"/{self.tenant}/bookings/{self.booking_id}/confirm",
                    json={"request_id": str(uuid4())},
                ).status_code,
                200,
            )
            self.assertEqual(len(client.get(f"/{self.tenant}/events").json()), 2)

    @settings(max_examples=14, deadline=None)
    @given(
        st.lists(
            st.tuples(st.integers(0, 5), st.integers(1, 3)), min_size=1, max_size=10
        )
    )
    def test_random_intervals(self, steps: list[tuple[int, int]]) -> None:
        tenant = uuid4()
        occupied: set[int] = set()
        for hour, length in steps:
            slots = set(range(hour, hour + length))
            cmd = request("room", hour=hour)
            cmd.end = cmd.start + timedelta(hours=length)
            expected = 409 if slots & occupied else 201
            self.assertEqual(execute(tenant, cmd)[0], expected)
            if expected == 201:
                occupied.update(slots)

    def test_dashboard(self) -> None:
        with TestClient(app) as client:
            response = client.get("/")
            self.assertEqual(response.status_code, 200)
            self.assertIn("100 requests", response.text)

    def test_simultaneous_replays(self) -> None:
        cmd = request("last")
        with ThreadPoolExecutor(12) as pool:
            responses = list(pool.map(lambda _: execute(self.tenant, cmd), range(12)))
        self.assertEqual(responses[0][0], 201)
        self.assertTrue(all(result == responses[0] for result in responses))
        self.assertEqual(len(events(self.tenant)), 2)

    def test_rejected_receipt_survives_release(self) -> None:
        conflicting = request("a")
        first = execute(self.tenant, conflicting)
        self.assertEqual(first[0], 409)
        execute(self.tenant, Command(request_id=uuid4()), "cancel", self.booking_id)
        self.assertEqual(execute(self.tenant, conflicting), first)
        self.assertEqual(execute(self.tenant, request("a"))[0], 201)
