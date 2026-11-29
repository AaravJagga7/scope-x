"""Crash-safe checkout orchestrator; mirrors formal/CheckoutSaga.tla.

reserve -> pay -> order -> commit -> done, with refund -> release -> aborted when the
card is declined or the order is rejected. The current step is stored durably *per
idempotency key*. An unanswered call (timeout, crash, 5xx) never changes the step:
the same idempotent call is simply made again, by the client or the recovery worker.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from services.common.saga_store import SagaStore

logger = logging.getLogger("checkout.saga")
LOG = SagaStore("CHECKOUT_SAGA_DB", ".storefront/saga_checkout.db")
FINAL = ("done", "aborted")


class KeyConflict(ValueError):
    """The same idempotency key was used for a different checkout."""


def next_step(step: str, state: str) -> str:
    """``After(s, o)`` in the TLA+ model: decided only from the participant's recorded state."""
    if step == "reserve":
        return "pay" if state == "held" else "aborted" if state in ("rejected", "released") else step
    if step == "pay":
        return "order" if state == "ok" else "release"
    if step == "order":
        return "commit" if state == "created" else "refund"
    return {"commit": "done", "refund": "release", "release": "aborted"}[step]


class Orchestrator:
    def __init__(self, client: httpx.AsyncClient, inventory: str, payment: str, order: str) -> None:
        self.client = client
        self.urls = {"inventory": inventory, "payment": payment, "order": order}

    def _request(self, step: str, key: str, saga: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        inv, pay, order = self.urls["inventory"], self.urls["payment"], self.urls["order"]
        items = [{"product_id": i["product_id"], "quantity": i["quantity"]} for i in saga["items"]]
        if step in ("reserve", "commit", "release"):
            return f"{inv}/inventory/sagas/{key}/{step}", {"items": items}
        if step == "pay":
            return f"{pay}/payment/sagas/{key}/charge", {"amount": saga["amount"]}
        if step == "refund":
            return f"{pay}/payment/sagas/{key}/refund", {"amount": saga["amount"]}
        return f"{order}/orders/sagas/{key}", {
            "cart_id": saga["cart_id"], "user_id": saga["user_id"],
            "total_amount": saga["amount"], "items": saga["items"],
        }

    def begin(self, key: str, cart_id: str, user_id: str, items: list[dict], amount: float) -> dict[str, Any]:
        saga = LOG.first_write(
            key, {"pc": "reserve", "cart_id": cart_id, "user_id": user_id, "items": items, "amount": amount}
        )
        if saga["cart_id"] != cart_id:
            raise KeyConflict("This idempotency key belongs to another checkout")
        return saga

    async def advance(self, key: str) -> dict[str, Any]:
        """Runs steps until the checkout finishes or a call goes unanswered."""
        saga = LOG.get(key)
        if saga is None:
            raise KeyError(key)
        while saga["pc"] not in FINAL:
            step = saga["pc"]
            url, body = self._request(step, key, saga)
            try:
                resp = await self.client.post(url, json=body)
                resp.raise_for_status()
                state = resp.json()["state"]
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                logger.warning("saga %s: %s unanswered (%s); will retry", key, step, exc)
                break
            following = next_step(step, state)
            if following == step:  # no definite answer yet
                break
            saga = LOG.move(key, "pc", step, {"pc": following})
        return saga

    async def recover(self) -> int:
        """Resumes every unfinished checkout; returns how many are still unfinished."""
        left = 0
        for key, saga in LOG.all():
            if saga["pc"] not in FINAL:
                left += (await self.advance(key))["pc"] not in FINAL
        return left
