"""
Puts a failed order back in the queue so the next sync run tries it again.
Use it after the cause of the failure has been fixed, for example when Odoo
was down for a long time. The action is written to the event log.

Usage: python src/requeue.py ORD-2026-0006
"""

import os
import sys

import psycopg2
from dotenv import load_dotenv
from psycopg2.extras import Json

load_dotenv()


def connect():
    return psycopg2.connect(
        host="localhost",
        port=5433,
        dbname="staging",
        user="staging",
        password=os.environ["STAGING_DB_PASSWORD"],
    )


def requeue(cur, external_id):
    cur.execute(
        "SELECT id, status, last_error_type, error_message "
        "FROM orders_staging WHERE external_order_id = %s FOR UPDATE",
        (external_id,),
    )
    row = cur.fetchone()
    if row is None:
        return f"{external_id}: no such order"

    order_id, status, error_type, message = row
    if status != "FAILED":
        # INVALID orders are fixed by loading a corrected file, not by requeueing.
        return f"{external_id}: status is {status}, only FAILED orders can be requeued"

    cur.execute(
        "UPDATE orders_staging SET status = 'VALID', retry_count = 0, "
        "last_error_type = NULL, error_message = NULL, "
        "updated_at = CURRENT_TIMESTAMP WHERE id = %s",
        (order_id,),
    )
    cur.execute(
        "INSERT INTO sync_log (order_id, event, details) VALUES (%s, %s, %s)",
        (order_id, "MANUAL_REQUEUE",
         Json({"previous_error_type": error_type, "previous_message": message})),
    )
    return f"{external_id}: back in the queue"


def main():
    if len(sys.argv) < 2:
        print("Usage: python src/requeue.py ORDER_ID [ORDER_ID ...]")
        sys.exit(1)

    conn = connect()
    try:
        with conn:
            with conn.cursor() as cur:
                for external_id in sys.argv[1:]:
                    print(requeue(cur, external_id))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
