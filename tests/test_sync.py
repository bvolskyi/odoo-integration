"""
Tests for sending orders to Odoo.
Odoo is replaced by a fake that returns whatever the test tells it to, so we
can simulate success, a missing connection or a refusal.
"""

import pytest
import requests

import sync
from helpers import events, make_order, order_row
from odoo_client import OdooError


class FakeSender:
    # Replaces create_order. Each result is either (odoo id, created) or an error to raise.
    # With one result it is used every time, with more they are used in order.

    def __init__(self, *results):
        self.results = list(results)
        self.orders = []

    def __call__(self, order):
        self.orders.append(order)
        result = self.results[0] if len(self.results) == 1 else self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def sender(monkeypatch):
    def install(*results):
        fake = FakeSender(*results)
        monkeypatch.setattr(sync, "create_order", fake)
        return fake
    return install


def down():
    return requests.exceptions.ConnectionError("Odoo is down")


# Error handling rules, no database needed

@pytest.mark.parametrize("error, expected", [
    (OdooError(401, {}), "AUTH"),
    (OdooError(403, {}), "AUTH"),
    (OdooError(404, {}), "ODOO_MISSING_REFERENCE"),
    (OdooError(400, {}), "ODOO_REJECTED"),
    (OdooError(422, {}), "ODOO_REJECTED"),
    (OdooError(500, {}), "NETWORK"),
    (OdooError(503, {}), "NETWORK"),
    (requests.exceptions.ConnectionError(), "NETWORK"),
    (requests.exceptions.Timeout(), "NETWORK"),
    (ValueError("bad data"), "VALIDATION"),
    (KeyError("odd"), "UNKNOWN"),
])
def test_errors_are_sorted_into_types(error, expected):
    assert sync.classify(error) == expected


def test_error_text_uses_the_odoo_message_and_is_cut_short():
    assert sync.describe(OdooError(422, {"message": "Missing field"})) == "Missing field"
    assert len(sync.describe(ValueError("x" * 1000))) == 500
    assert sync.describe(OdooError(500, "plain text")).startswith("HTTP 500")


# Sending orders

def test_valid_order_is_sent_and_marked(db, load_orders, sender):
    load_orders([make_order("A-1")])
    fake = sender((42, True))

    counts, stopped = sync.run_sync()

    assert counts == {"sent": 1, "already_in_odoo": 0, "failed": 0}
    assert stopped is False
    row = order_row(db, "A-1")
    assert (row["status"], row["odoo_order_id"], row["retry_count"]) == ("SENT", 42, 0)
    assert events(db, "A-1") == ["INGESTED_VALID", "SENT"]
    assert len(fake.orders) == 1


def test_order_is_built_from_the_validated_tables(db, load_orders, sender):
    items = [{"sku": "KEY-001", "quantity": 2}, {"sku": "LAP-001", "quantity": 1}]
    load_orders([make_order("A-1", customer="  Anna Nowak ", items=items)])
    fake = sender((1, True))

    sync.run_sync()

    assert fake.orders == [{
        "external_order_id": "A-1",
        "customer_name": "Anna Nowak",
        "items": [{"sku": "KEY-001", "quantity": 2}, {"sku": "LAP-001", "quantity": 1}],
    }]


def test_order_that_already_exists_in_odoo_is_marked_sent(db, load_orders, sender):
    load_orders([make_order("A-1")])
    sender((5, False))

    counts, _ = sync.run_sync()

    assert counts["already_in_odoo"] == 1 and counts["sent"] == 0
    assert order_row(db, "A-1")["status"] == "SENT"
    assert events(db, "A-1")[-1] == "ALREADY_IN_ODOO"


def test_invalid_orders_are_never_sent(db, load_orders, sender):
    load_orders([make_order("A-1", customer="")])
    fake = sender((1, True))

    counts, _ = sync.run_sync()

    assert fake.orders == []
    assert counts == {"sent": 0, "already_in_odoo": 0, "failed": 0}


# Failures and retries

def test_network_error_marks_the_order_failed_and_counts_the_try(db, load_orders, sender):
    load_orders([make_order("A-1")])
    fake = sender(down())

    counts, _ = sync.run_sync()

    assert counts["failed"] == 1
    assert len(fake.orders) == 1
    row = order_row(db, "A-1")
    assert (row["status"], row["last_error_type"], row["retry_count"]) == ("FAILED", "NETWORK", 1)
    assert "Odoo is down" in row["error_message"]
    assert events(db, "A-1")[-1] == "FAILED"


def test_network_errors_are_retried_only_three_times(db, load_orders, sender):
    load_orders([make_order("A-1")])
    fake = sender(down())

    for _ in range(5):
        sync.run_sync()

    assert len(fake.orders) == sync.MAX_RETRIES
    row = order_row(db, "A-1")
    assert row["status"] == "FAILED" and row["retry_count"] == sync.MAX_RETRIES


def test_order_recovers_when_odoo_comes_back(db, load_orders, sender):
    load_orders([make_order("A-1")])
    sender(down(), (42, True))

    sync.run_sync()
    sync.run_sync()

    row = order_row(db, "A-1")
    assert (row["status"], row["odoo_order_id"], row["retry_count"]) == ("SENT", 42, 1)
    assert row["last_error_type"] is None
    assert events(db, "A-1") == ["INGESTED_VALID", "FAILED", "SENT"]


def test_retry_waits_for_the_delay(db, load_orders, sender):
    load_orders([make_order("A-1")])
    fake = sender(down())

    sync.run_sync(retry_delay=3600)
    sync.run_sync(retry_delay=3600)

    assert len(fake.orders) == 1


@pytest.mark.parametrize("status, expected", [
    (400, "ODOO_REJECTED"),
    (422, "ODOO_REJECTED"),
    (404, "ODOO_MISSING_REFERENCE"),
])
def test_rejections_from_odoo_are_not_retried(db, load_orders, sender, status, expected):
    load_orders([make_order("A-1")])
    fake = sender(OdooError(status, {"message": "Odoo said no"}))

    sync.run_sync()
    sync.run_sync()

    assert len(fake.orders) == 1
    row = order_row(db, "A-1")
    assert row["status"] == "FAILED"
    assert row["last_error_type"] == expected
    assert row["error_message"] == "Odoo said no"


def test_server_error_from_odoo_is_retried(db, load_orders, sender):
    load_orders([make_order("A-1")])
    fake = sender(OdooError(502, {"message": "bad gateway"}))

    sync.run_sync()
    sync.run_sync()

    assert len(fake.orders) == 2
    assert order_row(db, "A-1")["last_error_type"] == "NETWORK"


def test_unexpected_error_is_recorded_and_not_retried(db, load_orders, sender):
    load_orders([make_order("A-1")])
    fake = sender(RuntimeError("something odd"))

    sync.run_sync()
    sync.run_sync()

    assert len(fake.orders) == 1
    assert order_row(db, "A-1")["last_error_type"] == "UNKNOWN"


def test_refused_api_key_stops_the_run_and_keeps_the_orders(db, load_orders, sender):
    load_orders([make_order("A-1"), make_order("A-2")])
    fake = sender(OdooError(401, {"message": "Invalid apikey"}))

    counts, stopped = sync.run_sync()

    assert stopped is True
    assert len(fake.orders) == 1
    first = order_row(db, "A-1")
    assert (first["status"], first["retry_count"]) == ("VALID", 0)
    assert events(db, "A-1")[-1] == "STOPPED_AUTH"
    assert order_row(db, "A-2")["status"] == "VALID"


def test_order_without_validated_data_fails_with_a_validation_error(db, sender):
    with db.cursor() as cur:
        cur.execute("INSERT INTO orders_staging (external_order_id, payload, status) "
                    "VALUES ('A-1', '{}', 'VALID')")
    fake = sender((1, True))

    sync.run_sync()

    assert fake.orders == []
    row = order_row(db, "A-1")
    assert (row["status"], row["last_error_type"]) == ("FAILED", "VALIDATION")


# Two workers

def test_two_workers_never_pick_the_same_order(db, load_orders, open_connection):
    load_orders([make_order("A-1"), make_order("A-2")])
    first_worker = open_connection()
    second_worker = open_connection()
    args = (sync.MAX_RETRIES, 0)
    try:
        with first_worker.cursor() as a, second_worker.cursor() as b:
            a.execute(sync.PICK_ORDER, args + ([],))
            first = a.fetchone()
            # The first worker still holds its row, so the second gets the next one.
            b.execute(sync.PICK_ORDER, args + ([],))
            second = b.fetchone()
            # Nothing is left for the second worker after that.
            b.execute(sync.PICK_ORDER, args + ([second[0]],))
            third = b.fetchone()
    finally:
        first_worker.rollback()
        second_worker.rollback()
        first_worker.close()
        second_worker.close()

    assert first[1] == "A-1"
    assert second[1] == "A-2"
    assert third is None
