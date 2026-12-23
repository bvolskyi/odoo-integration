"""
Tests for the Odoo client with no real Odoo.
The HTTP call and the Odoo answers are replaced with fakes.
"""

import pytest

import odoo_client


class FakeResponse:
    def __init__(self, status=200, payload=None, text="", json_fails=False):
        self.status_code = status
        self.ok = status < 400
        self.text = text
        self._payload = payload
        self._json_fails = json_fails

    def json(self):
        if self._json_fails:
            raise ValueError("no json")
        return self._payload


class FakeOdoo:
    # Remembers customers and orders the way Odoo would.

    def __init__(self):
        self.partners = {}
        self.orders = {}
        self.created_orders = []
        self.products = {"LAP-001": 10, "KEY-001": 11}
        self.next_id = 100

    def __call__(self, model, method, **body):
        if (model, method) == ("sale.order", "search_read"):
            ref = body["domain"][0][2]
            return [{"id": self.orders[ref]}] if ref in self.orders else []
        if (model, method) == ("res.partner", "search_read"):
            name = body["domain"][0][2]
            return [{"id": self.partners[name]}] if name in self.partners else []
        if (model, method) == ("res.partner", "create"):
            self.next_id += 1
            self.partners[body["vals_list"][0]["name"]] = self.next_id
            return [self.next_id]
        if (model, method) == ("product.product", "search_read"):
            wanted = body["domain"][0][2]
            return [{"id": self.products[s], "default_code": s}
                    for s in wanted if s in self.products]
        if (model, method) == ("sale.order", "create"):
            vals = body["vals_list"][0]
            self.next_id += 1
            self.orders[vals["client_order_ref"]] = self.next_id
            self.created_orders.append(vals)
            return [self.next_id]
        raise AssertionError(f"unexpected call {model} {method}")


@pytest.fixture
def odoo(monkeypatch):
    fake = FakeOdoo()
    monkeypatch.setattr(odoo_client, "call", fake)
    return fake


def an_order(external_id="A-1", customer="Jan Kowalski", items=None):
    if items is None:
        items = [{"sku": "LAP-001", "quantity": 1}, {"sku": "KEY-001", "quantity": 2}]
    return {"external_order_id": external_id, "customer_name": customer, "items": items}


# The HTTP call

def test_call_sends_json_with_the_key_and_database(monkeypatch):
    seen = {}

    def fake_post(url, json, headers, timeout):
        seen.update(url=url, json=json, headers=headers, timeout=timeout)
        return FakeResponse(200, [{"id": 1}])

    monkeypatch.setattr(odoo_client.requests, "post", fake_post)

    result = odoo_client.call("res.partner", "search_read", domain=[], limit=1)

    assert result == [{"id": 1}]
    assert seen["url"].endswith("/json/2/res.partner/search_read")
    assert seen["json"] == {"domain": [], "limit": 1}
    assert seen["headers"]["Authorization"].startswith("bearer ")
    assert "X-Odoo-Database" in seen["headers"]
    assert seen["timeout"] == 10


def test_error_answer_becomes_an_odoo_error(monkeypatch):
    answer = {"name": "odoo.exceptions.ValidationError", "message": "Missing required field"}
    monkeypatch.setattr(odoo_client.requests, "post",
                        lambda *args, **kwargs: FakeResponse(422, answer))

    with pytest.raises(odoo_client.OdooError) as info:
        odoo_client.call("sale.order", "create", vals_list=[{}])

    assert info.value.status == 422
    assert info.value.payload["message"] == "Missing required field"


def test_error_answer_without_json_keeps_the_text(monkeypatch):
    monkeypatch.setattr(odoo_client.requests, "post",
                        lambda *args, **kwargs: FakeResponse(502, json_fails=True, text="Bad gateway"))

    with pytest.raises(odoo_client.OdooError) as info:
        odoo_client.call("sale.order", "create", vals_list=[{}])

    assert info.value.status == 502
    assert info.value.payload == "Bad gateway"


# Creating orders

def test_new_order_creates_the_customer_and_the_order(odoo):
    order_id, created = odoo_client.create_order(an_order())

    assert created is True
    vals = odoo.created_orders[0]
    assert vals["partner_id"] == odoo.partners["Jan Kowalski"]
    assert vals["client_order_ref"] == "A-1"
    assert vals["order_line"] == [
        [0, 0, {"product_id": 10, "product_uom_qty": 1}],
        [0, 0, {"product_id": 11, "product_uom_qty": 2}],
    ]


def test_same_order_twice_creates_only_one(odoo):
    first_id, first_created = odoo_client.create_order(an_order())
    second_id, second_created = odoo_client.create_order(an_order())

    assert (first_created, second_created) == (True, False)
    assert first_id == second_id
    assert len(odoo.created_orders) == 1


def test_known_customer_is_reused(odoo):
    odoo_client.create_order(an_order("A-1"))
    odoo_client.create_order(an_order("A-2"))

    assert len(odoo.partners) == 1
    assert len(odoo.created_orders) == 2


def test_unknown_product_creates_neither_order_nor_customer(odoo):
    order = an_order(items=[{"sku": "GHOST-1", "quantity": 1}])

    with pytest.raises(ValueError, match="GHOST-1"):
        odoo_client.create_order(order)

    assert odoo.created_orders == []
    assert odoo.partners == {}
