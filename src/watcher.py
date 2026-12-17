"""
Watches the inbox folder for new JSON order files and processes them.
Every cycle it loads new files into staging, sends the valid orders to Odoo
and then waits. Failed network sends are tried again in later cycles after a
short delay. Stop it with Ctrl+C.

Usage: python src/watcher.py [--once] [--interval SECONDS]
"""

import argparse
import shutil
import time
from pathlib import Path

import psycopg2
import requests

from ingest import ingest_file
from odoo_client import OdooError
from sync import run_sync
from sync_products import refresh_products

INBOX = Path("data/inbox")
PROCESSED = Path("data/processed")
REJECTED = Path("data/rejected")

# How long a failed network send waits before it is tried again.
RETRY_DELAY_SECONDS = 60
# How often the product list is copied from Odoo again.
PRODUCT_REFRESH_SECONDS = 600


def say(message):
    print(f"{time.strftime('%H:%M:%S')}  {message}", flush=True)


def move(path, folder):
    # The time in the name keeps files with the same name apart.
    target = folder / f"{time.strftime('%Y%m%d-%H%M%S')}_{path.name}"
    shutil.move(str(path), str(target))


def handle_file(path):
    try:
        total, counts = ingest_file(path)
    except ValueError as exc:
        # Not valid JSON or not a list of orders, so trying again will not help.
        say(f"{path.name}: rejected, {exc}")
        move(path, REJECTED)
        return
    except (RuntimeError, psycopg2.Error) as exc:
        # The problem is on our side, so the file stays for the next cycle.
        say(f"{path.name}: left in the inbox, {exc}")
        return

    say(f"{path.name}: {total} orders, new {counts['inserted']}, "
        f"loaded again {counts['reprocessed']}, duplicates {counts['duplicate']}, "
        f"skipped {counts['skipped']}")
    move(path, PROCESSED)


def refresh_product_list():
    try:
        copied, removed = refresh_products()
        say(f"Product list refreshed: {copied} products, {removed} removed")
        return True
    except (requests.exceptions.RequestException, OdooError,
            RuntimeError, psycopg2.Error) as exc:
        say(f"Could not refresh the product list: {exc}")
        return False


def run_cycle():
    # Returns False when the watcher should stop.
    for path in sorted(INBOX.glob("*.json")):
        handle_file(path)

    try:
        counts, stopped = run_sync(RETRY_DELAY_SECONDS)
    except psycopg2.Error as exc:
        say(f"Database problem during sync: {exc}")
        return True

    if any(counts.values()):
        say(f"Sync: created {counts['sent']}, already in Odoo "
            f"{counts['already_in_odoo']}, failed {counts['failed']}")
    if stopped:
        say("Odoo refused the API key. Stopping, check the key in .env.")
        return False
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true",
                        help="run one cycle and exit")
    parser.add_argument("--interval", type=int, default=15,
                        help="seconds between cycles")
    args = parser.parse_args()

    for folder in (INBOX, PROCESSED, REJECTED):
        folder.mkdir(parents=True, exist_ok=True)

    say(f"Watching {INBOX}, one cycle every {args.interval} seconds")
    refreshed = refresh_product_list()
    last_refresh = time.time()

    try:
        while True:
            if not refreshed or time.time() - last_refresh > PRODUCT_REFRESH_SECONDS:
                refreshed = refresh_product_list()
                last_refresh = time.time()
            if not run_cycle() or args.once:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        say("Stopped")


if __name__ == "__main__":
    main()
