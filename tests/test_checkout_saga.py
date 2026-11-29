"""The checkout under injected faults: real service code, in process.

The first tests reproduce the model checker's counterexamples on the original
``/checkout``; the rest hold the crash-safe ``/checkout/saga`` to the invariants of
``formal/CheckoutSaga.tla`` under random lost requests, lost replies, crashes,
duplicates and concurrent callers. This is testing, not a proof about the code.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from services.cart.main import app as cart_app
from services.checkout import main as checkout
from services.checkout import saga
from services.common.database import Base, create_db_engine
from services.inventory import main as inventory
from services.order import main as order
from services.payment import main as payment

STOCK = 2
PRODUCT = "prod-saga"
APPS = {8002: cart_app, 8003: inventory.app, 8004: payment.app, 8005: order.app}
RealClient = httpx.AsyncClient


class Crash(BaseException):
    """The orchestrator process dies; deliberately not an ``Exception``."""


class FaultyNetwork(httpx.AsyncBaseTransport):
    def __init__(self, seed: int = 0, rate: float = 0.0) -> None:
        self.rng, self.rate = random.Random(seed), rate
        self.transports = {port: httpx.ASGITransport(app=app) for port, app in APPS.items()}
        self.script: dict[str, list[str]] = {}  # url fragment -> faults to apply, in order
        self.successes: list[str] = []
        self.transactions: dict[str, set[str]] = {}  # charge URL -> distinct charges the gateway made

    async def _deliver(self, request: httpx.Request) -> httpx.Response:
        response = await self.transports[request.url.port].handle_async_request(request)
        await response.aread()
        if response.status_code < 300:
            self.successes.append(request.url.path)
            if request.url.path.endswith("/charge"):
                self.transactions.setdefault(request.url.path, set()).add(response.json()["transaction_id"])
        return response

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        fault = next((q.pop(0) for part, q in self.script.items() if part in request.url.path and q), "")
        if not fault and request.url.port != 8002 and self.rng.random() < self.rate:
            fault = self.rng.choice(["lost_request", "lost_reply", "crash_before", "crash_after", "duplicate"])
        if fault == "lost_request":
            raise httpx.ConnectError("injected: request lost", request=request)
        if fault == "crash_before":
            raise Crash
        response = await self._deliver(request)
        if fault == "lost_reply":
            raise httpx.ReadTimeout("injected: reply lost", request=request)
        if fault == "crash_after":
            raise Crash
        if fault == "duplicate":
            response = await self._deliver(request)
        return response


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[sessionmaker]:
    """Fresh databases for every service, with ``STOCK`` units of one product."""
    engine = create_db_engine(f"sqlite:///{tmp_path / 'shop.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    with sessions() as db:
        db.add(inventory.InventoryRecord(product_id=PRODUCT, available_qty=STOCK, reserved_qty=0))
        db.commit()

    def session() -> Iterator:
        db = sessions()
        try:
            yield db
        finally:
            db.close()

    inventory.app.dependency_overrides[inventory.get_db_session] = session
    order.app.dependency_overrides[order.get_db_session] = session
    for name in ("CHECKOUT_SAGA_DB", "PAYMENT_SAGA_DB", "ORDER_SAGA_DB"):
        monkeypatch.setenv(name, str(tmp_path / f"{name}.db"))
    yield sessions
    inventory.app.dependency_overrides.clear()
    order.app.dependency_overrides.clear()


def _use(network: FaultyNetwork, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checkout.httpx, "AsyncClient", lambda **kw: RealClient(transport=network, **kw))


async def _fill_cart(cart_id: str) -> None:
    async with RealClient(transport=httpx.ASGITransport(app=cart_app), base_url="http://cart") as c:
        item = {"product_id": PRODUCT, "product_name": "Thing", "quantity": 1, "unit_price": 10.0}
        (await c.post(f"/cart/{cart_id}/items", json=item)).raise_for_status()


async def _buy(path: str, cart_id: str, key: str | None = None) -> httpx.Response:
    async with RealClient(transport=httpx.ASGITransport(app=checkout.app), base_url="http://checkout") as c:
        headers = {"Idempotency-Key": key} if key else {}
        return await c.post(path, json={"cart_id": cart_id}, headers=headers)


def _stock(sessions: sessionmaker) -> tuple[int, int]:
    with sessions() as db:
        row = db.get(inventory.InventoryRecord, PRODUCT)
        return row.available_qty, row.reserved_qty


# --- the original checkout: the model's counterexamples, on the real code -------------


async def test_original_checkout_charges_twice_after_a_lost_reply(world, monkeypatch) -> None:
    network = FaultyNetwork()
    network.script = {"/payment/process": ["lost_reply"]}
    _use(network, monkeypatch)
    await _fill_cart("cart-naive-1")
    assert (await _buy("/checkout", "cart-naive-1")).status_code == 503
    assert (await _buy("/checkout", "cart-naive-1")).status_code == 200  # customer retries
    assert network.successes.count("/payment/process") == 2


async def test_original_checkout_strands_stock_when_payment_fails(world, monkeypatch) -> None:
    monkeypatch.setenv("PAYMENT_FAILURE_RATE", "1.0")
    _use(FaultyNetwork(), monkeypatch)
    await _fill_cart("cart-naive-2")
    assert (await _buy("/checkout", "cart-naive-2")).status_code == 402
    assert _stock(world) == (STOCK - 1, 1)  # still reserved, nobody will release it


# --- the crash-safe checkout -------------------------------------------------------


async def test_saga_survives_the_same_lost_reply_with_one_charge(world, monkeypatch) -> None:
    network = FaultyNetwork()
    network.script = {"/charge": ["lost_reply"]}
    _use(network, monkeypatch)
    await _fill_cart("cart-saga-1")
    first = await _buy("/checkout/saga", "cart-saga-1", "key-saga-0001")
    assert first.status_code == 202 and first.json()["status"] == "pay"
    second = await _buy("/checkout/saga", "cart-saga-1", "key-saga-0001")
    assert second.status_code == 200 and second.json()["status"] == "done"
    third = await _buy("/checkout/saga", "cart-saga-1", "key-saga-0001")  # harmless repeat
    assert third.json() == second.json()
    assert payment.CHARGES.get("key-saga-0001")["state"] == "ok"
    assert _stock(world) == (STOCK - 1, 0)


async def test_saga_releases_stock_when_the_card_is_declined(world, monkeypatch) -> None:
    monkeypatch.setenv("PAYMENT_FAILURE_RATE", "1.0")
    _use(FaultyNetwork(), monkeypatch)
    await _fill_cart("cart-saga-2")
    result = await _buy("/checkout/saga", "cart-saga-2", "key-saga-0002")
    assert result.json()["status"] == "aborted" and _stock(world) == (STOCK, 0)


async def test_saga_refunds_a_rejected_order(world, monkeypatch) -> None:
    monkeypatch.setenv("ORDER_REJECT_RATE", "1.0")
    _use(FaultyNetwork(), monkeypatch)
    await _fill_cart("cart-saga-3")
    result = await _buy("/checkout/saga", "cart-saga-3", "key-saga-0003")
    assert result.json()["status"] == "aborted"
    assert payment.CHARGES.get("key-saga-0003")["state"] == "refunded" and _stock(world) == (STOCK, 0)


async def test_key_reuse_for_another_cart_is_refused(world, monkeypatch) -> None:
    _use(FaultyNetwork(), monkeypatch)
    await _fill_cart("cart-saga-4")
    await _fill_cart("cart-saga-5")
    await _buy("/checkout/saga", "cart-saga-4", "key-saga-0004")
    assert (await _buy("/checkout/saga", "cart-saga-5", "key-saga-0004")).status_code == 409


@pytest.mark.parametrize("seed", range(60))
async def test_saga_invariants_under_random_faults(seed: int, world, monkeypatch) -> None:
    rng = random.Random(seed)
    monkeypatch.setattr(payment.random, "random", rng.random)
    monkeypatch.setenv("PAYMENT_FAILURE_RATE", "0.2")
    monkeypatch.setenv("ORDER_REJECT_RATE", "0.2")
    network = FaultyNetwork(seed, rate=0.35)
    keys = [f"key-{seed:03d}-{n}" for n in range(3)]  # three buyers, two units

    async with RealClient(transport=network) as client:
        def worker() -> saga.Orchestrator:
            return saga.Orchestrator(client, "http://x:8003", "http://x:8004", "http://x:8005")

        for key in keys:
            worker().begin(key, f"cart-{key}", "u", [{"product_id": PRODUCT, "quantity": 1, "unit_price": 10.0}], 10.0)

        async def attempt(key: str) -> None:
            try:
                await worker().advance(key)
            except Crash:
                pass  # a new process picks the saga up from its stored step

        for _ in range(6):  # concurrent callers, including two for the same checkout
            await asyncio.gather(*(attempt(k) for k in [*keys, rng.choice(keys)]))
        network.rate = 0.0  # faults stop; recovery must now finish everything
        assert await worker().recover() == 0

    assert all(len(ids) == 1 for ids in network.transactions.values()), "a customer was charged twice"
    sold = 0
    with world() as db:
        for key in keys:
            end = saga.LOG.get(key)["pc"]
            charge = (payment.CHARGES.get(key) or {}).get("state")
            stock = db.get(inventory.InventorySaga, key).state
            placed = db.get(order.OrderRecord, f"ord_{key}") is not None
            if end == "done":
                sold += 1
                assert (charge, stock, placed) == ("ok", "sold", True)
            else:
                assert charge in (None, "declined", "refunded") and stock in ("released", "rejected") and not placed
    assert _stock(world) == (STOCK - sold, 0) and sold <= STOCK
