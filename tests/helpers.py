"""
Small helpers that make the tests shorter.
"""

from psycopg2.extras import RealDictCursor


def make_order(external_id, customer="Jan Kowalski", items=None):
    if items is None:
        items = [{"sku": "LAP-001", "quantity": 1}]
    return {
        "external_order_id": external_id,
        "customer_name": customer,
        "items": items,
    }


def fetch_all(db, sql, params=()):
    with db.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def order_row(db, external_id):
    rows = fetch_all(db, "SELECT * FROM orders_staging WHERE external_order_id = %s",
                     (external_id,))
    return rows[0] if rows else None


def events(db, external_id):
    rows = fetch_all(
        db,
        "SELECT l.event FROM sync_log l JOIN orders_staging o ON o.id = l.order_id "
        "WHERE o.external_order_id = %s ORDER BY l.id",
        (external_id,),
    )
    return [row["event"] for row in rows]


def count(db, table):
    return fetch_all(db, f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]
