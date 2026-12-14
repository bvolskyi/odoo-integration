"""
Copies the list of products from Odoo into the staging database.
Run this before loading orders, and again whenever products change in Odoo.
"""

import os

import psycopg2
from dotenv import load_dotenv

from odoo_client import call

load_dotenv()

UPSERT_PRODUCT = """
INSERT INTO odoo_products (sku, odoo_product_id, name)
VALUES (%s, %s, %s)
ON CONFLICT (sku) DO UPDATE
SET odoo_product_id = EXCLUDED.odoo_product_id,
    name = EXCLUDED.name,
    synced_at = CURRENT_TIMESTAMP
"""


def connect():
    return psycopg2.connect(
        host="localhost",
        port=5433,
        dbname="staging",
        user="staging",
        password=os.environ["STAGING_DB_PASSWORD"],
    )


def main():
    # Only products that have a reference code can be matched.
    rows = call("product.product", "search_read",
                domain=[["default_code", "!=", False]],
                fields=["id", "default_code", "name"])

    conn = connect()
    try:
        with conn:
            with conn.cursor() as cur:
                for row in rows:
                    cur.execute(UPSERT_PRODUCT,
                                (row["default_code"], row["id"], row["name"]))
                # Remove products that no longer exist in Odoo.
                skus = [row["default_code"] for row in rows]
                cur.execute("DELETE FROM odoo_products WHERE sku <> ALL(%s::text[])",
                            (skus,))
                removed = cur.rowcount
    finally:
        conn.close()

    print(f"Products copied from Odoo: {len(rows)}")
    print(f"Products removed because they are gone from Odoo: {removed}")


if __name__ == "__main__":
    main()
