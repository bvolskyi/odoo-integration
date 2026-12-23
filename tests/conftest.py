"""
Shared setup for all tests.
Tests run against a separate database called staging_test that is created in
the same PostgreSQL container. The real staging database is never touched,
because the connect function of every module is replaced during a test.
The tests do not need Odoo. Calls to Odoo are replaced with fake ones.
"""

import json
import os
import sys
from pathlib import Path

import psycopg2
import pytest
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

load_dotenv(ROOT / ".env")
# These are only read when a module is imported, the real Odoo is never called.
os.environ.setdefault("ODOO_URL", "http://localhost:8069")
os.environ.setdefault("ODOO_DB", "odoo_erp")
os.environ.setdefault("ODOO_API_KEY", "test-key")

TEST_DB = "staging_test"


def open_test_connection():
    return psycopg2.connect(
        host="localhost",
        port=5433,
        dbname=TEST_DB,
        user="staging",
        password=os.environ["STAGING_DB_PASSWORD"],
    )


@pytest.fixture(scope="session")
def test_database():
    # Build a fresh test database from the migration files.
    admin = psycopg2.connect(
        host="localhost",
        port=5433,
        dbname="staging",
        user="staging",
        password=os.environ["STAGING_DB_PASSWORD"],
    )
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        cur.execute(f"CREATE DATABASE {TEST_DB}")
    admin.close()

    # The init file runs first, then the numbered files in order.
    files = sorted((ROOT / "sql").glob("*.sql"),
                   key=lambda p: (not p.name.endswith("init.sql"), p.name))
    conn = open_test_connection()
    conn.autocommit = True
    with conn.cursor() as cur:
        for path in files:
            cur.execute(path.read_text(encoding="utf-8"))
    conn.close()


@pytest.fixture
def db(test_database, monkeypatch):
    # Points the code at the test database and starts every test with clean tables.
    import ingest
    import sync
    import sync_products

    for module in (ingest, sync, sync_products):
        monkeypatch.setattr(module, "connect", open_test_connection)

    conn = open_test_connection()
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("TRUNCATE sync_log, order_lines, orders, customers, "
                    "orders_staging, odoo_products RESTART IDENTITY CASCADE")
        cur.execute("INSERT INTO odoo_products (sku, odoo_product_id, name) VALUES "
                    "('LAP-001', 10, 'Laptop'), ('KEY-001', 11, 'Mechanical Keyboard')")
    yield conn
    conn.close()


@pytest.fixture
def open_connection():
    # For tests that need a second, separate connection.
    return open_test_connection


@pytest.fixture
def load_orders(tmp_path, db):
    # Writes the orders to a JSON file and loads it like the real ingest does.
    import ingest

    counter = {"files": 0}

    def load(orders):
        counter["files"] += 1
        path = tmp_path / f"orders_{counter['files']}.json"
        path.write_text(json.dumps(orders), encoding="utf-8")
        return ingest.ingest_file(path)

    return load
