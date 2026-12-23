"""
Tests for putting a failed order back in the queue.
The whole file is skipped when src/requeue.py does not exist.
"""

import pytest

requeue = pytest.importorskip("requeue")

from helpers import events, make_order, order_row


def test_failed_order_goes_back_to_the_queue(db, load_orders):
    load_orders([make_order("A-1")])
    with db.cursor() as cur:
        cur.execute("UPDATE orders_staging SET status = 'FAILED', retry_count = 3, "
                    "last_error_type = 'NETWORK', error_message = 'down' "
                    "WHERE external_order_id = 'A-1'")
        message = requeue.requeue(cur, "A-1")

    assert "back in the queue" in message
    row = order_row(db, "A-1")
    assert (row["status"], row["retry_count"]) == ("VALID", 0)
    assert row["last_error_type"] is None and row["error_message"] is None
    assert events(db, "A-1")[-1] == "MANUAL_REQUEUE"


def test_only_failed_orders_can_be_requeued(db, load_orders):
    load_orders([make_order("A-1")])
    with db.cursor() as cur:
        message = requeue.requeue(cur, "A-1")

    assert "only FAILED orders" in message
    assert order_row(db, "A-1")["status"] == "VALID"


def test_unknown_order_is_reported(db):
    with db.cursor() as cur:
        assert "no such order" in requeue.requeue(cur, "NOPE")
