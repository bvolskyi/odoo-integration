/*
Local copy of the product codes that exist in Odoo.
The ingest script uses it to reject orders with unknown products early.
Safe to run more than once.
*/

CREATE TABLE IF NOT EXISTS odoo_products (
    sku VARCHAR(100) PRIMARY KEY,
    odoo_product_id INTEGER NOT NULL,
    name TEXT,
    synced_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
