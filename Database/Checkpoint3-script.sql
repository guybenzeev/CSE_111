-- ============================================================================
-- CSE 111 Fall 2026: Project Checkpoint 3 Script
-- Project Title: StockFlow: Multi-Warehouse Inventory & Order Management System
-- Team Members: Guy Ben Zeev, Vishwa Reddy
-- File: Checkpoint3-script.sql
-- ============================================================================
-- CHANGES SINCE CHECKPOINT 2
-- No tables or columns changed. This script adds the views and triggers that
-- the web application depends on. View_LowStock and trg_ReceiveDelivery come
-- from Checkpoint 2 (Statements 30 and 32); everything else is new.
--
-- Run AFTER create_schema.sql and seed_data.sql. If the triggers existed while
-- the sample orders were being inserted, they would reduce stock a second time.
-- build_checkpoint3_db.py runs all three files in the right order.
-- ============================================================================

PRAGMA foreign_keys = ON;

-- ----------------------------------------------------------------------------
-- View 1: Low Stock (from Checkpoint 2)
-- Explanation: Lists every warehouse/product pair whose quantity on hand is
--              below its reorder level.
-- ----------------------------------------------------------------------------
DROP VIEW IF EXISTS View_LowStock;

CREATE VIEW View_LowStock AS
SELECT
    w.warehouse_id,
    w.name AS warehouse_name,
    p.product_id,
    p.sku,
    p.name AS product_name,
    ps.quantity_on_hand,
    ps.reorder_level,
    ps.reorder_level - ps.quantity_on_hand AS units_short
FROM ProductStock AS ps
INNER JOIN Warehouse AS w
    ON ps.warehouse_id = w.warehouse_id
INNER JOIN Product AS p
    ON ps.product_id = p.product_id
WHERE ps.quantity_on_hand < ps.reorder_level;

-- ----------------------------------------------------------------------------
-- View 2: Order Summary
-- Explanation: Shows one row per order with its customer, warehouse, number of
--              line items, and total value.
-- ----------------------------------------------------------------------------
DROP VIEW IF EXISTS View_OrderSummary;

CREATE VIEW View_OrderSummary AS
SELECT
    o.order_id,
    o.order_date,
    o.status,
    o.shipping_address,
    o.customer_id,
    c.name AS customer_name,
    o.warehouse_id,
    w.name AS warehouse_name,
    w.city AS warehouse_city,
    COUNT(oli.product_id) AS line_count,
    ROUND(COALESCE(SUM(oli.quantity * oli.unit_price), 0), 2) AS order_total
FROM Orders AS o
INNER JOIN Customer AS c
    ON o.customer_id = c.customer_id
INNER JOIN Warehouse AS w
    ON o.warehouse_id = w.warehouse_id
LEFT JOIN OrderLineItem AS oli
    ON o.order_id = oli.order_id
GROUP BY o.order_id;

-- ----------------------------------------------------------------------------
-- Trigger 1: Check Stock Before Adding an Order Line
-- Explanation: Rejects an order line if the order's warehouse does not have
--              enough of the product on hand, which prevents overselling.
-- ----------------------------------------------------------------------------
DROP TRIGGER IF EXISTS trg_CheckStock;

CREATE TRIGGER trg_CheckStock
BEFORE INSERT ON OrderLineItem
FOR EACH ROW
WHEN NEW.quantity > COALESCE((
    SELECT ps.quantity_on_hand
    FROM ProductStock AS ps
    INNER JOIN Orders AS o
        ON ps.warehouse_id = o.warehouse_id
    WHERE o.order_id = NEW.order_id
        AND ps.product_id = NEW.product_id
), 0)
BEGIN
    SELECT RAISE(ABORT, 'Not enough stock in this warehouse');
END;

-- ----------------------------------------------------------------------------
-- Trigger 2: Reserve Stock for an Order Line
-- Explanation: After an order line is added, subtracts its quantity from the
--              stock of the warehouse that fulfills the order.
-- ----------------------------------------------------------------------------
DROP TRIGGER IF EXISTS trg_ReserveStock;

CREATE TRIGGER trg_ReserveStock
AFTER INSERT ON OrderLineItem
FOR EACH ROW
BEGIN
    UPDATE ProductStock
    SET quantity_on_hand = quantity_on_hand - NEW.quantity
    WHERE product_id = NEW.product_id
        AND warehouse_id = (
            SELECT warehouse_id
            FROM Orders
            WHERE order_id = NEW.order_id
        );
END;

-- ----------------------------------------------------------------------------
-- Trigger 3: Enforce the Order Workflow
-- Explanation: Only allows PENDING -> SHIPPED, PENDING -> CANCELLED, and
--              SHIPPED -> DELIVERED. Any other status change is rejected.
-- ----------------------------------------------------------------------------
DROP TRIGGER IF EXISTS trg_OrderWorkflow;

CREATE TRIGGER trg_OrderWorkflow
BEFORE UPDATE OF status ON Orders
FOR EACH ROW
WHEN NOT (
    (OLD.status = 'PENDING' AND NEW.status IN ('SHIPPED', 'CANCELLED'))
    OR (OLD.status = 'SHIPPED' AND NEW.status = 'DELIVERED')
)
BEGIN
    SELECT RAISE(ABORT, 'That status change is not allowed');
END;

-- ----------------------------------------------------------------------------
-- Trigger 4: Return Stock When an Order Is Cancelled
-- Explanation: When a pending order is cancelled, adds the quantity of each of
--              its lines back to the warehouse it was reserved from.
-- ----------------------------------------------------------------------------
DROP TRIGGER IF EXISTS trg_ReturnStock;

CREATE TRIGGER trg_ReturnStock
AFTER UPDATE OF status ON Orders
FOR EACH ROW
WHEN OLD.status = 'PENDING' AND NEW.status = 'CANCELLED'
BEGIN
    UPDATE ProductStock
    SET quantity_on_hand = quantity_on_hand + (
        SELECT oli.quantity
        FROM OrderLineItem AS oli
        WHERE oli.order_id = NEW.order_id
            AND oli.product_id = ProductStock.product_id
    )
    WHERE warehouse_id = NEW.warehouse_id
        AND product_id IN (
            SELECT oli.product_id
            FROM OrderLineItem AS oli
            WHERE oli.order_id = NEW.order_id
        );
END;

-- ----------------------------------------------------------------------------
-- Trigger 5: Receive Delivery (from Checkpoint 2)
-- Explanation: When a delivery's status changes to RECEIVED, adds a stock row
--              for any new product, then adds each item's quantity to stock.
-- ----------------------------------------------------------------------------
DROP TRIGGER IF EXISTS trg_ReceiveDelivery;

CREATE TRIGGER trg_ReceiveDelivery
AFTER UPDATE OF status ON Delivery
FOR EACH ROW
WHEN OLD.status <> 'RECEIVED' AND NEW.status = 'RECEIVED'
BEGIN
    INSERT OR IGNORE INTO ProductStock (warehouse_id, product_id, quantity_on_hand)
    SELECT NEW.warehouse_id, di.product_id, 0
    FROM DeliveryItem AS di
    WHERE di.delivery_id = NEW.delivery_id;

    UPDATE ProductStock
    SET quantity_on_hand = quantity_on_hand + (
        SELECT di.quantity
        FROM DeliveryItem AS di
        WHERE di.delivery_id = NEW.delivery_id
            AND di.product_id = ProductStock.product_id
    )
    WHERE warehouse_id = NEW.warehouse_id
        AND product_id IN (
            SELECT di.product_id
            FROM DeliveryItem AS di
            WHERE di.delivery_id = NEW.delivery_id
        );
END;
