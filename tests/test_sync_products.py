"""
Tests for copying the product list from Odoo into the staging database.
"""

import pytest

import sync_products
from helpers import fetch_all


def answer(*items):
    return [{"id": i, "default_code": sku, "name": name} for i, sku, name in items]


def test_products_are_copied_updated_and_removed(db, monkeypatch):
    monkeypatch.setattr(sync_products, "call", lambda *args, **kwargs: answer(
        (20, "LAP-001", "Laptop Pro"), (21, "MON-001", "Monitor")))

    copied, removed = sync_products.refresh_products()

    # KEY-001 was in the table before and is gone from Odoo now.
    assert (copied, removed) == (2, 1)
    table = {row["sku"]: (row["odoo_product_id"], row["name"])
             for row in fetch_all(db, "SELECT * FROM odoo_products")}
    assert table == {"LAP-001": (20, "Laptop Pro"), "MON-001": (21, "Monitor")}


def test_empty_answer_keeps_the_old_copy(db, monkeypatch):
    monkeypatch.setattr(sync_products, "call", lambda *args, **kwargs: [])

    with pytest.raises(RuntimeError):
        sync_products.refresh_products()

    assert len(fetch_all(db, "SELECT * FROM odoo_products")) == 2
