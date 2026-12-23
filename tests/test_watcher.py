"""
Tests for the folder watcher.
The folders are temporary, the database is the test database and Odoo is faked.
"""

import json

import pytest

import sync
import watcher
from helpers import make_order, order_row
from odoo_client import OdooError


@pytest.fixture
def folders(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    processed = tmp_path / "processed"
    rejected = tmp_path / "rejected"
    for folder in (inbox, processed, rejected):
        folder.mkdir()
    monkeypatch.setattr(watcher, "INBOX", inbox)
    monkeypatch.setattr(watcher, "PROCESSED", processed)
    monkeypatch.setattr(watcher, "REJECTED", rejected)
    return inbox, processed, rejected


def test_good_file_is_loaded_and_moved_to_processed(db, folders):
    inbox, processed, rejected = folders
    path = inbox / "orders.json"
    path.write_text(json.dumps([make_order("A-1")]), encoding="utf-8")

    watcher.handle_file(path)

    assert not path.exists()
    assert len(list(processed.glob("*orders.json"))) == 1
    assert order_row(db, "A-1")["status"] == "VALID"


@pytest.mark.parametrize("content", ["not json", '{"a": 1}'])
def test_unusable_file_is_moved_to_rejected(db, folders, content):
    inbox, processed, rejected = folders
    path = inbox / "bad.json"
    path.write_text(content, encoding="utf-8")

    watcher.handle_file(path)

    assert not path.exists()
    assert len(list(rejected.glob("*bad.json"))) == 1
    assert list(processed.iterdir()) == []


def test_file_stays_in_the_inbox_when_the_product_list_is_empty(db, folders):
    inbox, processed, rejected = folders
    with db.cursor() as cur:
        cur.execute("DELETE FROM odoo_products")
    path = inbox / "orders.json"
    path.write_text(json.dumps([make_order("A-1")]), encoding="utf-8")

    watcher.handle_file(path)

    assert path.exists()
    assert list(processed.iterdir()) == []


def test_cycle_loads_the_file_and_sends_the_orders(db, folders, monkeypatch):
    inbox, processed, rejected = folders
    monkeypatch.setattr(sync, "create_order", lambda order: (42, True))
    (inbox / "orders.json").write_text(json.dumps([make_order("A-1")]), encoding="utf-8")

    assert watcher.run_cycle() is True

    row = order_row(db, "A-1")
    assert (row["status"], row["odoo_order_id"]) == ("SENT", 42)
    assert len(list(processed.iterdir())) == 1


def test_cycle_stops_when_odoo_refuses_the_key(db, folders, monkeypatch):
    inbox, processed, rejected = folders

    def refuse(order):
        raise OdooError(401, {"message": "Invalid apikey"})

    monkeypatch.setattr(sync, "create_order", refuse)
    (inbox / "orders.json").write_text(json.dumps([make_order("A-1")]), encoding="utf-8")

    assert watcher.run_cycle() is False
    assert order_row(db, "A-1")["status"] == "VALID"
