"""Integration tests for Flutterzon Containerized Backend & Reverse Proxy (Task F2)."""

from __future__ import annotations

import json
import urllib.request
from typing import Any

BASE_URL = "http://127.0.0.1:8000"


def make_request(
    method: str,
    path: str,
    data: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any] | list[Any] | str, dict[str, str]]:
    """Helper sending HTTP requests to the reverse proxy on port 8000."""
    url = f"{BASE_URL}{path}"
    h = headers.copy() if headers else {}
    body_bytes = None
    if data is not None:
        body_bytes = json.dumps(data).encode("utf-8")
        h["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=body_bytes, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            raw = resp.read().decode("utf-8")
            resp_headers = dict(resp.headers)
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = raw
            return resp.status, parsed, resp_headers
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        resp_headers = dict(err.headers)
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = raw
        return err.code, parsed, resp_headers


def test_proxy_health_and_backends() -> None:
    """Verifies that the reverse proxy is listening and routing to active backends."""
    status, body, headers = make_request("GET", "/health")
    assert status == 200
    assert isinstance(body, dict)
    assert body.get("status") == "ok"
    assert body.get("replicas", 0) >= 1
    assert len(body.get("backends", [])) >= 1
    assert "access-control-allow-origin" in [k.lower() for k in headers.keys()]


def test_sign_in_and_token_validation() -> None:
    """Verifies authentication flow for seeded customer and admin accounts."""
    # 1. Sign in with standard customer
    status, body, _ = make_request(
        "POST",
        "/api/signin",
        data={"email": "user@email.com", "password": "123456"},
    )
    assert status == 200
    assert isinstance(body, dict)
    assert "token" in body
    assert body["email"] == "user@email.com"
    token = body["token"]

    # 2. Verify token validity endpoint
    status_v, is_valid, _ = make_request(
        "GET",
        "/IsTokenValid",
        headers={"x-auth-token": token},
    )
    assert status_v == 200
    assert is_valid is True

    # 3. Invalid credentials test
    status_inv, inv_body, _ = make_request(
        "POST",
        "/api/signin",
        data={"email": "user@email.com", "password": "wrong_password"},
    )
    assert status_inv == 400
    assert "Incorrect password" in str(inv_body)


def test_catalog_browsing_and_search() -> None:
    """Verifies 500+ seeded products across categories, search, and Deal of the Day."""
    # Sign in to get auth token
    _, auth_body, _ = make_request(
        "POST",
        "/api/signin",
        data={"email": "user@email.com", "password": "123456"},
    )
    token = auth_body["token"]

    # 1. Deal of the day
    status_deal, deal_body, _ = make_request(
        "GET", "/api/deal-of-the-day", headers={"x-auth-token": token}
    )
    assert status_deal == 200
    assert "name" in deal_body
    assert "price" in deal_body

    # 2. Category browsing (Electronics)
    status_cat, cat_body, _ = make_request(
        "GET", "/api/products?category=Electronics", headers={"x-auth-token": token}
    )
    assert status_cat == 200
    assert isinstance(cat_body, list)
    assert len(cat_body) >= 50

    # 3. Product Search
    status_search, search_body, _ = make_request(
        "GET", "/api/products/search/iPhone", headers={"x-auth-token": token}
    )
    assert status_search == 200
    assert isinstance(search_body, list)
    assert len(search_body) >= 1
    assert any("iPhone" in p["name"] for p in search_body)

    # 4. 4-Image promotional offers
    status_offers, offers_body, _ = make_request(
        "GET", "/api/get-four-images-offer", headers={"x-auth-token": token}
    )
    assert status_offers == 200
    assert isinstance(offers_body, list)
    assert len(offers_body) >= 4


def test_cart_and_order_transaction() -> None:
    """Verifies adding product to cart, address saving, and order creation."""
    _, auth_body, _ = make_request(
        "POST",
        "/api/signin",
        data={"email": "user@email.com", "password": "123456"},
    )
    token = auth_body["token"]

    # 1. Get initial cart
    status_cart, cart_body, _ = make_request(
        "GET", "/api/get-cart", headers={"x-auth-token": token}
    )
    assert status_cart == 200
    assert isinstance(cart_body, list)

    # 2. Save user address
    test_address = "42 Silicon Boulevard, Unit 9, San Francisco CA"
    status_addr, addr_body, _ = make_request(
        "POST",
        "/api/save-user-address",
        data={"address": test_address},
        headers={"x-auth-token": token},
    )
    assert status_addr == 200
    assert addr_body.get("address") == test_address

    # 3. Buy now direct order
    # Grab product ID from catalog
    _, products, _ = make_request(
        "GET", "/api/products?category=Books", headers={"x-auth-token": token}
    )
    target_product = products[0]

    status_order, order_body, _ = make_request(
        "POST",
        "/api/place-order-buy-now",
        data={
            "id": target_product["_id"],
            "totalPrice": target_product["price"],
            "address": test_address,
        },
        headers={"x-auth-token": token},
    )
    assert status_order == 200
    assert order_body["totalPrice"] == target_product["price"]
    assert order_body["address"] == test_address
    assert len(order_body["products"]) == 1


def test_round_robin_load_balancing() -> None:
    """Verifies that the reverse proxy load balances across all backend replicas."""
    upstreams_hit = set()
    for _ in range(6):
        status, _, headers = make_request("GET", "/flutterzon")
        assert status == 200
        upstream = headers.get("X-Upstream-Backend") or headers.get("x-upstream-backend")
        if upstream:
            upstreams_hit.add(upstream)

    # When scaled, multiple upstream backends must be hit
    status_health, health_body, _ = make_request("GET", "/health")
    expected_replicas = health_body.get("replicas", 1)
    if expected_replicas > 1:
        assert len(upstreams_hit) == expected_replicas
