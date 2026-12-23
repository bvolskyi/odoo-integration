"""
Reads orders from a JSON file, checks them, and saves them in the staging
database. Good orders get the status VALID and are also copied into the
customers, orders and order_lines tables. Bad ones get INVALID with a short
reason. Running it again never creates duplicates.
"""

import json
import os
import sys

import psycopg2
from dotenv import load_dotenv
from psycopg2.extras import Json

load_dotenv()

"""
A new order is inserted. An existing order is only updated when it was
INVALID, so a corrected version can be loaded again. Anything else is
left alone and no row comes back. The xmax trick tells us whether the row
was just inserted or updated.
"""
SAVE_ORDER = """
INSERT INTO orders_staging
    (external_order_id, payload, status, error_message, last_error_type)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (external_order_id) DO UPDATE
SET payload = EXCLUDED.payload,
    status = EXCLUDED.status,
    error_message = EXCLUDED.error_message,
    last_error_type = EXCLUDED.last_error_type,
    updated_at = CURRENT_TIMESTAMP
WHERE orders_staging.status = 'INVALID'
RETURNING id, (xmax = 0) AS was_inserted
"""

"""
Lists the product codes in an order that do not exist in the copy of the
Odoo product list. The order is unpacked into one row per item and each
code is looked up in odoo_products.
"""
FIND_UNKNOWN_SKUS = """
SELECT DISTINCT trim(item->>'sku')
FROM jsonb_array_elements(%s::jsonb -> 'items') AS item
LEFT JOIN odoo_products p ON p.sku = trim(item->>'sku')
WHERE p.sku IS NULL
ORDER BY 1
"""

# The do nothing update is only there so RETURNING also works for existing customers.
SAVE_CUSTOMER = """
INSERT INTO customers (name) VALUES (%s)
ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name
RETURNING id
"""

SAVE_VALIDATED_ORDER = """
INSERT INTO orders (staging_order_id, external_order_id, customer_id)
VALUES (%s, %s, %s)
ON CONFLICT (staging_order_id) DO NOTHING
RETURNING id
"""

SAVE_LINE = """
INSERT INTO order_lines (order_id, line_number, sku, quantity)
VALUES (%s, %s, %s, %s)
"""


def connect():
    return psycopg2.connect(
        host="localhost",
        port=5433,
        dbname="staging",
        user="staging",
        password=os.environ["STAGING_DB_PASSWORD"],
    )


def check_order(order):
    # Returns a list of problems found in the structure of the order.
    problems = []

    name = str(order.get("customer_name") or "").strip()
    if not name:
        problems.append("customer name is empty")
    elif len(name) > 200:
        problems.append("customer name is too long")

    items = order.get("items")
    if not isinstance(items, list) or not items:
        problems.append("order has no items")
        return problems

    for number, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            problems.append(f"item {number} is not an object")
            continue
        sku = str(item.get("sku") or "").strip()
        if not sku:
            problems.append(f"item {number} has no product code")
        elif len(sku) > 100:
            problems.append(f"item {number} has a product code that is too long")
        quantity = item.get("quantity")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            problems.append(f"item {number} has an invalid quantity")

    return problems


def check_products(cur, order):
    # Returns a problem for every product code that Odoo does not know.
    cur.execute(FIND_UNKNOWN_SKUS, (Json(order),))
    unknown = [row[0] for row in cur.fetchall()]
    if unknown:
        return [f"unknown product code: {', '.join(unknown)}"]
    return []


def log_event(cur, order_id, event, details=None):
    cur.execute(
        "INSERT INTO sync_log (order_id, event, details) VALUES (%s, %s, %s)",
        (order_id, event, Json(details) if details else None),
    )


def save_validated(cur, staging_id, external_id, order):
    # Copies a valid order into the customers, orders and order_lines tables.
    cur.execute(SAVE_CUSTOMER, (str(order["customer_name"]).strip(),))
    customer_id = cur.fetchone()[0]

    cur.execute(SAVE_VALIDATED_ORDER, (staging_id, external_id, customer_id))
    row = cur.fetchone()
    if row is None:
        # The order was already copied before.
        return

    for number, item in enumerate(order["items"], start=1):
        cur.execute(SAVE_LINE,
                    (row[0], number, str(item["sku"]).strip(), item["quantity"]))


def save_order(cur, external_id, order):
    # Returns inserted, reprocessed or duplicate.
    problems = check_order(order)
    if not problems:
        # Only look products up when the structure is already fine.
        problems = check_products(cur, order)

    status = "INVALID" if problems else "VALID"
    message = "; ".join(problems) if problems else None
    error_type = "VALIDATION" if problems else None

    cur.execute(SAVE_ORDER, (external_id, Json(order), status, message, error_type))
    row = cur.fetchone()

    if row is None:
        # The order exists and is not INVALID, so we skip it.
        cur.execute(
            "SELECT id FROM orders_staging WHERE external_order_id = %s",
            (external_id,),
        )
        log_event(cur, cur.fetchone()[0], "DUPLICATE_SKIPPED")
        return "duplicate"

    order_id, was_inserted = row
    if status == "VALID":
        save_validated(cur, order_id, external_id, order)

    prefix = "INGESTED_" if was_inserted else "REPROCESSED_"
    log_event(cur, order_id, prefix + status, {"problems": problems})
    return "inserted" if was_inserted else "reprocessed"


def ingest_file(path):
    """
    Loads one JSON file. Returns the number of orders in the file and a
    dictionary with the counts. Raises ValueError when the file is not a list
    of orders and RuntimeError when the product list has not been copied yet.
    """
    with open(path, encoding="utf-8") as f:
        orders = json.load(f)
    if not isinstance(orders, list):
        raise ValueError("the file must contain a list of orders")

    counts = {"inserted": 0, "reprocessed": 0, "duplicate": 0, "skipped": 0}
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM odoo_products")
            if cur.fetchone()[0] == 0:
                raise RuntimeError(
                    "The product list is empty. Run src/sync_products.py first.")

        for order in orders:
            external_id = ""
            if isinstance(order, dict):
                external_id = str(order.get("external_order_id") or "").strip()
            if not external_id or len(external_id) > 100:
                counts["skipped"] += 1
                continue
            with conn.cursor() as cur:
                counts[save_order(cur, external_id, order)] += 1
            conn.commit()
    finally:
        conn.close()

    return len(orders), counts


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "data/sample_order.json"
    try:
        total, counts = ingest_file(path)
    except RuntimeError as exc:
        print(exc)
        sys.exit(1)

    print(f"Read {total} orders from {path}")
    print(f"New: {counts['inserted']}")
    print(f"Loaded again after being invalid: {counts['reprocessed']}")
    print(f"Duplicates skipped: {counts['duplicate']}")
    print(f"Skipped without a usable id: {counts['skipped']}")


if __name__ == "__main__":
    main()
