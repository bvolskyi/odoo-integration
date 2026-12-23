/*
Validated order data in normal tables.
The raw JSON stays in orders_staging.payload as the original. These tables
hold the cleaned version that is actually sent to Odoo.
Safe to run more than once.
*/

CREATE TABLE IF NOT EXISTS customers (
    id SERIAL PRIMARY KEY,
    name VARCHAR(200) NOT NULL UNIQUE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS orders (
    id SERIAL PRIMARY KEY,
    staging_order_id INTEGER NOT NULL UNIQUE
        REFERENCES orders_staging(id) ON DELETE CASCADE,
    external_order_id VARCHAR(100) NOT NULL UNIQUE,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- There is no foreign key to odoo_products on purpose, because that table is only a copy and rows can disappear from it.
CREATE TABLE IF NOT EXISTS order_lines (
    id SERIAL PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    line_number INTEGER NOT NULL CHECK (line_number > 0),
    sku VARCHAR(100) NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    UNIQUE (order_id, line_number)
);

CREATE INDEX IF NOT EXISTS order_lines_sku_idx ON order_lines (sku);

-- Copy the orders that were stored before these tables existed.
INSERT INTO customers (name)
SELECT DISTINCT trim(payload->>'customer_name')
FROM orders_staging
WHERE status IN ('VALID', 'SENT')
   OR (status = 'FAILED' AND last_error_type = 'NETWORK')
ON CONFLICT (name) DO NOTHING;

INSERT INTO orders (staging_order_id, external_order_id, customer_id)
SELECT s.id, s.external_order_id, c.id
FROM orders_staging s
JOIN customers c ON c.name = trim(s.payload->>'customer_name')
WHERE s.status IN ('VALID', 'SENT')
   OR (s.status = 'FAILED' AND s.last_error_type = 'NETWORK')
ON CONFLICT (staging_order_id) DO NOTHING;

INSERT INTO order_lines (order_id, line_number, sku, quantity)
SELECT o.id, item.position::int, trim(item.value->>'sku'), (item.value->>'quantity')::int
FROM orders o
JOIN orders_staging s ON s.id = o.staging_order_id
CROSS JOIN LATERAL jsonb_array_elements(s.payload->'items') WITH ORDINALITY AS item(value, position)
ON CONFLICT (order_id, line_number) DO NOTHING;
