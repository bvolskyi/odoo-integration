"""
Tests for loading and checking orders.
The first group only checks the structure of an order and needs no database.
The second group loads real files into the test database.
"""

import json

import pytest

import ingest
from helpers import count, events, fetch_all, make_order, order_row


# Structure checks

def test_good_order_has_no_problems():
    assert ingest.check_order(make_order("A-1")) == []


@pytest.mark.parametrize("customer", ["", "   ", None])
def test_empty_customer_name_is_a_problem(customer):
    problems = ingest.check_order(make_order("A-1", customer=customer))
    assert "customer name is empty" in problems


def test_too_long_customer_name_is_a_problem():
    problems = ingest.check_order(make_order("A-1", customer="x" * 201))
    assert "customer name is too long" in problems


@pytest.mark.parametrize("items", [None, [], "not a list"])
def test_order_without_items_is_a_problem(items):
    order = make_order("A-1")
    order["items"] = items
    assert ingest.check_order(order) == ["order has no items"]


@pytest.mark.parametrize("quantity", [0, -3, 1.5, "2", True, None])
def test_bad_quantity_is_a_problem(quantity):
    order = make_order("A-1", items=[{"sku": "LAP-001", "quantity": quantity}])
    assert ingest.check_order(order) == ["item 1 has an invalid quantity"]


@pytest.mark.parametrize("sku", ["", "  ", None])
def test_missing_product_code_is_a_problem(sku):
    order = make_order("A-1", items=[{"sku": sku, "quantity": 1}])
    assert ingest.check_order(order) == ["item 1 has no product code"]


def test_too_long_product_code_is_a_problem():
    order = make_order("A-1", items=[{"sku": "x" * 101, "quantity": 1}])
    assert ingest.check_order(order) == ["item 1 has a product code that is too long"]


def test_item_that_is_not_an_object_is_a_problem():
    order = make_order("A-1", items=["LAP-001"])
    assert ingest.check_order(order) == ["item 1 is not an object"]


def test_problems_are_reported_for_the_right_item():
    items = [{"sku": "LAP-001", "quantity": 1}, {"sku": "", "quantity": 0}]
    problems = ingest.check_order(make_order("A-1", items=items))
    assert problems == ["item 2 has no product code", "item 2 has an invalid quantity"]


# Loading into the database

def test_valid_order_is_stored_in_all_tables(db, load_orders):
    items = [{"sku": "LAP-001", "quantity": 1}, {"sku": "KEY-001", "quantity": 2}]
    total, counts = load_orders([make_order("A-1", items=items)])

    assert total == 1 and counts["inserted"] == 1
    row = order_row(db, "A-1")
    assert row["status"] == "VALID"
    assert row["last_error_type"] is None
    lines = fetch_all(
        db,
        "SELECT l.line_number, l.sku, l.quantity FROM order_lines l "
        "JOIN orders o ON o.id = l.order_id WHERE o.external_order_id = %s "
        "ORDER BY l.line_number",
        ("A-1",),
    )
    assert [(l["line_number"], l["sku"], l["quantity"]) for l in lines] == [
        (1, "LAP-001", 1), (2, "KEY-001", 2)]
    assert events(db, "A-1") == ["INGESTED_VALID"]


def test_invalid_order_is_stored_only_in_staging(db, load_orders):
    load_orders([make_order("A-1", customer="")])

    row = order_row(db, "A-1")
    assert row["status"] == "INVALID"
    assert row["last_error_type"] == "VALIDATION"
    assert "customer name is empty" in row["error_message"]
    assert count(db, "orders") == 0
    assert count(db, "customers") == 0


def test_unknown_product_code_rejects_the_whole_order(db, load_orders):
    items = [{"sku": "LAP-001", "quantity": 1}, {"sku": "GHOST-1", "quantity": 2}]
    load_orders([make_order("A-1", items=items)])

    row = order_row(db, "A-1")
    assert row["status"] == "INVALID"
    assert row["error_message"] == "unknown product code: GHOST-1"
    assert count(db, "order_lines") == 0


def test_product_code_with_spaces_is_accepted_and_cleaned(db, load_orders):
    items = [{"sku": " LAP-001 ", "quantity": 1}]
    load_orders([make_order("A-1", items=items)])

    assert order_row(db, "A-1")["status"] == "VALID"
    lines = fetch_all(db, "SELECT sku FROM order_lines")
    assert [l["sku"] for l in lines] == ["LAP-001"]


def test_duplicate_inside_one_file_is_skipped(db, load_orders):
    total, counts = load_orders([make_order("A-1"),
                                 make_order("A-1", customer="Someone Else")])

    assert counts["inserted"] == 1 and counts["duplicate"] == 1
    assert count(db, "orders_staging") == 1
    assert order_row(db, "A-1")["payload"]["customer_name"] == "Jan Kowalski"
    assert events(db, "A-1") == ["INGESTED_VALID", "DUPLICATE_SKIPPED"]


def test_loading_the_same_file_twice_creates_nothing_new(db, load_orders):
    orders = [make_order("A-1"), make_order("A-2", customer="Anna Nowak")]
    load_orders(orders)
    total, counts = load_orders(orders)

    assert counts == {"inserted": 0, "reprocessed": 0, "duplicate": 2, "skipped": 0}
    assert count(db, "orders_staging") == 2
    assert count(db, "orders") == 2
    assert count(db, "order_lines") == 2


def test_corrected_invalid_order_can_be_loaded_again(db, load_orders):
    load_orders([make_order("A-1", customer="")])
    total, counts = load_orders([make_order("A-1", customer="Jan Kowalski")])

    assert counts["reprocessed"] == 1 and counts["inserted"] == 0
    row = order_row(db, "A-1")
    assert row["status"] == "VALID"
    assert row["error_message"] is None and row["last_error_type"] is None
    assert count(db, "orders") == 1
    assert events(db, "A-1") == ["INGESTED_INVALID", "REPROCESSED_VALID"]


def test_sent_order_is_never_overwritten(db, load_orders):
    load_orders([make_order("A-1")])
    with db.cursor() as cur:
        cur.execute("UPDATE orders_staging SET status = 'SENT', odoo_order_id = 7 "
                    "WHERE external_order_id = 'A-1'")

    total, counts = load_orders([make_order("A-1", customer="")])

    assert counts["duplicate"] == 1
    row = order_row(db, "A-1")
    assert row["status"] == "SENT" and row["odoo_order_id"] == 7
    assert row["payload"]["customer_name"] == "Jan Kowalski"


def test_same_customer_is_stored_once(db, load_orders):
    load_orders([make_order("A-1", customer="Anna Nowak"),
                 make_order("A-2", customer=" Anna Nowak ")])

    assert count(db, "customers") == 1
    assert count(db, "orders") == 2


def test_orders_without_a_usable_id_are_skipped(db, load_orders):
    total, counts = load_orders([
        {"customer_name": "X"},
        "just text",
        make_order("", customer="X"),
        make_order("x" * 101),
    ])

    assert total == 4 and counts["skipped"] == 4
    assert count(db, "orders_staging") == 0


def test_ingest_refuses_to_run_without_a_product_list(db, load_orders):
    with db.cursor() as cur:
        cur.execute("DELETE FROM odoo_products")

    with pytest.raises(RuntimeError, match="sync_products"):
        load_orders([make_order("A-1")])
    assert count(db, "orders_staging") == 0


@pytest.mark.parametrize("content", ['{"a": 1}', "not json at all"])
def test_file_that_is_not_a_list_of_orders_is_rejected(db, tmp_path, content):
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError):
        ingest.ingest_file(path)
