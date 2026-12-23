/*
Views used to see what is going on in the staging database.
They only read data, so they are safe to run more than once.
*/

-- How many orders are in each status.
CREATE OR REPLACE VIEW v_status_summary AS
SELECT status, COUNT(*) AS orders
FROM orders_staging
GROUP BY status;

-- Problems grouped by kind, with the time of the most recent one.
CREATE OR REPLACE VIEW v_errors_by_type AS
SELECT last_error_type AS error_type,
       status,
       COUNT(*) AS orders,
       MAX(updated_at) AS last_seen
FROM orders_staging
WHERE last_error_type IS NOT NULL
GROUP BY last_error_type, status;

/*
Orders that need a person to look at them. A failed order is listed when it
will not be tried again: either it ran out of attempts, or the problem is not
a network problem. Orders that wait too long to be sent are listed as well.
The number 3 must match MAX_RETRIES in sync.py.
*/
CREATE OR REPLACE VIEW v_stuck_orders AS
SELECT id,
       external_order_id,
       status,
       retry_count,
       last_error_type,
       error_message,
       updated_at,
       CASE
           WHEN status = 'FAILED' AND last_error_type = 'NETWORK' THEN 'retries used up'
           WHEN status = 'FAILED' THEN 'will not be retried'
           ELSE 'waiting too long'
       END AS reason
FROM orders_staging
WHERE (status = 'FAILED' AND (last_error_type <> 'NETWORK' OR retry_count >= 3))
   OR (status IN ('PENDING', 'VALID') AND updated_at < CURRENT_TIMESTAMP - INTERVAL '15 minutes');

-- Everything that happened to each order, oldest first.
CREATE OR REPLACE VIEW v_order_history AS
SELECT o.external_order_id,
       l.created_at,
       l.event,
       l.details
FROM sync_log l
JOIN orders_staging o ON o.id = l.order_id
ORDER BY o.external_order_id, l.created_at, l.id;
