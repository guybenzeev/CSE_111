"""Database layer for StockFlow: every SQL statement the app runs is in this file.

Safety rules followed throughout:
  * User input is never pasted into SQL text. It is always passed separately and
    bound to a placeholder (? or :name), which prevents SQL injection.
  * Every change runs inside transaction(), so it either fully succeeds or is
    fully rolled back.
  * Foreign keys are switched on for every connection (SQLite's default is off).

Optional filters use the pattern (:x IS NULL OR column = :x): passing None for
a filter turns it off, so the SQL text never has to change.
"""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "Database" / "Checkpoint3-dbase.sqlite3"


# ---------------------------------------------------------------------------
# Connections and transactions
# ---------------------------------------------------------------------------
def connect():
    """Open a connection with foreign keys enforced and rows readable by name."""
    if not DB_PATH.exists():
        raise FileNotFoundError(
            f"{DB_PATH.name} not found. Run: python Database/build_checkpoint3_db.py"
        )
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def query(sql, params=()):
    """Run a SELECT and return all of its rows."""
    conn = connect()
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def query_one(sql, params=()):
    """Run a SELECT and return its first row, or None if there isn't one."""
    rows = query(sql, params)
    return rows[0] if rows else None


@contextmanager
def transaction():
    """Commit if the block succeeds; undo everything if it raises an error."""
    conn = connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Lists for dropdown menus
# ---------------------------------------------------------------------------
def warehouses():
    return query("SELECT warehouse_id, name, city FROM Warehouse ORDER BY warehouse_id")


def categories():
    return query("SELECT category_id, name FROM Category ORDER BY name")


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------
def dashboard_totals():
    """Headline numbers, each from its own scalar subquery."""
    return query_one("""
        SELECT
            (SELECT COUNT(*) FROM Orders WHERE status = 'PENDING') AS pending_orders,
            (SELECT COUNT(*) FROM View_LowStock) AS low_stock,
            (SELECT COUNT(*) FROM Delivery WHERE status = 'SCHEDULED') AS incoming,
            (SELECT SUM(order_total) FROM View_OrderSummary
             WHERE status <> 'CANCELLED') AS sales
    """)


def warehouse_summary():
    """Stock value and order counts by status for each warehouse (CTE + CASE)."""
    return query("""
        WITH StockValue AS (
            SELECT ps.warehouse_id,
                   SUM(ps.quantity_on_hand * p.unit_price) AS stock_value
            FROM ProductStock AS ps
            INNER JOIN Product AS p ON ps.product_id = p.product_id
            GROUP BY ps.warehouse_id
        )
        SELECT w.city, w.manager_name, sv.stock_value,
               COUNT(CASE WHEN o.status = 'PENDING' THEN 1 END) AS pending,
               COUNT(CASE WHEN o.status = 'SHIPPED' THEN 1 END) AS shipped,
               COUNT(CASE WHEN o.status = 'DELIVERED' THEN 1 END) AS delivered,
               COUNT(CASE WHEN o.status = 'CANCELLED' THEN 1 END) AS cancelled
        FROM Warehouse AS w
        LEFT JOIN StockValue AS sv ON w.warehouse_id = sv.warehouse_id
        LEFT JOIN Orders AS o ON w.warehouse_id = o.warehouse_id
        GROUP BY w.warehouse_id
        ORDER BY w.warehouse_id
    """)


# ---------------------------------------------------------------------------
# Inventory and reordering
# ---------------------------------------------------------------------------
def search_inventory(text="", warehouse_id=None, category_id=None):
    """Find stock by product name or SKU, warehouse, and category (4-table join)."""
    return query("""
        SELECT p.sku, p.name AS product_name, c.name AS category_name, w.city,
               p.unit_price, ps.quantity_on_hand, ps.reorder_level
        FROM ProductStock AS ps
        INNER JOIN Product AS p ON ps.product_id = p.product_id
        INNER JOIN Category AS c ON p.category_id = c.category_id
        INNER JOIN Warehouse AS w ON ps.warehouse_id = w.warehouse_id
        WHERE (p.name LIKE '%' || :text || '%' OR p.sku LIKE '%' || :text || '%')
          AND (:warehouse_id IS NULL OR ps.warehouse_id = :warehouse_id)
          AND (:category_id IS NULL OR p.category_id = :category_id)
        ORDER BY p.name, w.city
    """, {"text": text, "warehouse_id": warehouse_id, "category_id": category_id})


def low_stock(warehouse_id=None):
    """Low-stock items, the cheapest supplier for each, and units on the way.

    Uses View_LowStock, two CTEs, and ROW_NUMBER to pick one cheapest supplier.
    suggested_qty refills to twice the reorder level after counting deliveries.
    """
    return query("""
        WITH RankedSuppliers AS (
            SELECT product_id, supplier_id, unit_cost, lead_time_days,
                   ROW_NUMBER() OVER (
                       PARTITION BY product_id
                       ORDER BY unit_cost, lead_time_days
                   ) AS cost_rank
            FROM SupplierProduct
        ),
        Incoming AS (
            SELECT d.warehouse_id, di.product_id, SUM(di.quantity) AS units
            FROM Delivery AS d
            INNER JOIN DeliveryItem AS di ON d.delivery_id = di.delivery_id
            WHERE d.status = 'SCHEDULED'
            GROUP BY d.warehouse_id, di.product_id
        )
        SELECT ls.*, w.city, s.name AS supplier_name, rs.unit_cost, rs.lead_time_days,
               COALESCE(i.units, 0) AS incoming_units,
               MAX(0, 2 * ls.reorder_level - ls.quantity_on_hand
                      - COALESCE(i.units, 0)) AS suggested_qty
        FROM View_LowStock AS ls
        INNER JOIN Warehouse AS w ON ls.warehouse_id = w.warehouse_id
        LEFT JOIN RankedSuppliers AS rs
            ON ls.product_id = rs.product_id AND rs.cost_rank = 1
        LEFT JOIN Supplier AS s ON rs.supplier_id = s.supplier_id
        LEFT JOIN Incoming AS i
            ON ls.warehouse_id = i.warehouse_id AND ls.product_id = i.product_id
        WHERE (:warehouse_id IS NULL OR ls.warehouse_id = :warehouse_id)
        ORDER BY ls.units_short DESC
    """, {"warehouse_id": warehouse_id})


def reorder(warehouse_id, product_id, quantity):
    """Schedule a delivery from the cheapest supplier. Returns the delivery id."""
    with transaction() as conn:
        cursor = conn.execute("""
            INSERT INTO Delivery (supplier_id, warehouse_id, delivery_date)
            SELECT supplier_id, ?,
                   date('now', 'localtime', '+' || COALESCE(lead_time_days, 7) || ' days')
            FROM SupplierProduct
            WHERE product_id = ?
            ORDER BY unit_cost, lead_time_days
            LIMIT 1
        """, (warehouse_id, product_id))
        if cursor.rowcount == 0:
            raise ValueError("No supplier sells that product.")
        delivery_id = cursor.lastrowid
        conn.execute(
            "INSERT INTO DeliveryItem (delivery_id, product_id, quantity) VALUES (?, ?, ?)",
            (delivery_id, product_id, quantity),
        )
    return delivery_id


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------
def list_orders(status=None, warehouse_id=None, customer_id=None):
    """Orders from View_OrderSummary, newest first, with optional filters."""
    return query("""
        SELECT * FROM View_OrderSummary
        WHERE (:status IS NULL OR status = :status)
          AND (:warehouse_id IS NULL OR warehouse_id = :warehouse_id)
          AND (:customer_id IS NULL OR customer_id = :customer_id)
        ORDER BY order_date DESC, order_id DESC
    """, {"status": status, "warehouse_id": warehouse_id, "customer_id": customer_id})


def get_order(order_id):
    return query_one("SELECT * FROM View_OrderSummary WHERE order_id = ?", (order_id,))


def get_order_lines(order_id):
    return query("""
        SELECT p.sku, p.name AS product_name, oli.quantity, oli.unit_price,
               oli.quantity * oli.unit_price AS line_total
        FROM OrderLineItem AS oli
        INNER JOIN Product AS p ON oli.product_id = p.product_id
        WHERE oli.order_id = ?
        ORDER BY p.name
    """, (order_id,))


def order_catalog():
    """Every product, with the most units that any one warehouse could ship."""
    return query("""
        SELECT p.product_id, p.sku, p.name, p.description, p.unit_price, p.category_id,
               c.name AS category_name,
               COALESCE(MAX(ps.quantity_on_hand), 0) AS available
        FROM Product AS p
        INNER JOIN Category AS c ON p.category_id = c.category_id
        LEFT JOIN ProductStock AS ps ON p.product_id = ps.product_id
        GROUP BY p.product_id
        ORDER BY c.name, p.name
    """)


def find_warehouse(conn, quantities):
    """Find a warehouse that can supply the full quantity of every item.

    The cart is passed as one JSON parameter, and json_each turns it into rows.
    A warehouse qualifies if it matches as many rows as the cart has. Among those
    that qualify, prefer the one left with the fewest low-stock items, then the
    one left with the most units.
    """
    return conn.execute("""
        WITH Cart AS (
            SELECT CAST(key AS INTEGER) AS product_id, value AS quantity
            FROM json_each(?)
        )
        SELECT ps.warehouse_id
        FROM Cart
        INNER JOIN ProductStock AS ps
            ON Cart.product_id = ps.product_id
            AND ps.quantity_on_hand >= Cart.quantity
        GROUP BY ps.warehouse_id
        HAVING COUNT(*) = (SELECT COUNT(*) FROM Cart)
        ORDER BY SUM(ps.quantity_on_hand - Cart.quantity < ps.reorder_level),
                 SUM(ps.quantity_on_hand - Cart.quantity) DESC
        LIMIT 1
    """, (json.dumps(quantities),)).fetchone()


def explain_shortage(conn, quantities):
    """Say why no warehouse can fill an order, with the quantities available."""
    short = []
    for product_id, quantity in quantities.items():
        product = conn.execute("""
            SELECT p.name, COALESCE(MAX(ps.quantity_on_hand), 0) AS available
            FROM Product AS p
            LEFT JOIN ProductStock AS ps ON p.product_id = ps.product_id
            WHERE p.product_id = ?
            GROUP BY p.product_id
        """, (product_id,)).fetchone()
        if product is None:
            return "That product does not exist."
        if product["available"] < quantity:
            short.append(f"{product['name']} (asked for {quantity}, {product['available']} available)")
    if short:
        return "Not enough stock in any one warehouse: " + "; ".join(short) + "."
    return "No single warehouse can fill this whole order. Try placing separate orders."


def place_order(customer_id, quantities, shipping_address=""):
    """Assign a warehouse, then create an order and its lines in one transaction.

    quantities maps product_id to the number ordered. For each line the database
    triggers check stock (trg_CheckStock) and then subtract it (trg_ReserveStock).
    If anything fails, the whole order is rolled back and no stock is reserved.
    A blank shipping address means "use the customer's address on file".
    """
    with transaction() as conn:
        warehouse = find_warehouse(conn, quantities)
        if warehouse is None:
            raise ValueError(explain_shortage(conn, quantities))
        cursor = conn.execute("""
            INSERT INTO Orders (customer_id, warehouse_id, order_date, shipping_address)
            SELECT customer_id, ?, datetime('now', 'localtime'),
                   COALESCE(NULLIF(?, ''), address)
            FROM Customer
            WHERE customer_id = ?
        """, (warehouse["warehouse_id"], shipping_address, customer_id))
        if cursor.rowcount == 0:
            raise ValueError("Choose a customer.")
        order_id = cursor.lastrowid
        # The price is copied from Product, so later price changes do not alter
        # past orders and the browser cannot choose its own price.
        conn.executemany("""
            INSERT INTO OrderLineItem (order_id, product_id, quantity, unit_price)
            SELECT ?, product_id, ?, unit_price
            FROM Product
            WHERE product_id = ?
        """, [(order_id, quantity, product_id) for product_id, quantity in quantities.items()])
    return order_id


def update_order_status(order_id, new_status):
    """Move an order forward or cancel it. Triggers enforce the rules and
    return stock to the warehouse when an order is cancelled."""
    with transaction() as conn:
        conn.execute("UPDATE Orders SET status = ? WHERE order_id = ?", (new_status, order_id))


# ---------------------------------------------------------------------------
# Deliveries
# ---------------------------------------------------------------------------
def list_deliveries(status=None):
    """Deliveries with their contents combined into one text column."""
    return query("""
        SELECT d.delivery_id, d.delivery_date, d.status, s.name AS supplier_name, w.city,
               GROUP_CONCAT(di.quantity || ' × ' || p.name, char(10)) AS items
        FROM Delivery AS d
        INNER JOIN Supplier AS s ON d.supplier_id = s.supplier_id
        INNER JOIN Warehouse AS w ON d.warehouse_id = w.warehouse_id
        INNER JOIN DeliveryItem AS di ON d.delivery_id = di.delivery_id
        INNER JOIN Product AS p ON di.product_id = p.product_id
        WHERE (:status IS NULL OR d.status = :status)
        GROUP BY d.delivery_id
        ORDER BY d.status = 'RECEIVED',
                 CASE WHEN d.status = 'SCHEDULED' THEN d.delivery_date END,
                 d.delivery_date DESC
    """, {"status": status})


def supplier_catalog(supplier_id):
    """Products one supplier sells, for the new-delivery form."""
    return query("""
        SELECT p.product_id, p.sku, p.name, sp.unit_cost, sp.lead_time_days
        FROM SupplierProduct AS sp
        INNER JOIN Product AS p ON sp.product_id = p.product_id
        WHERE sp.supplier_id = ?
        ORDER BY p.name
    """, (supplier_id,))


def schedule_delivery(supplier_id, warehouse_id, delivery_date, quantities):
    """Record a delivery and its items. A supplier can only send what it sells."""
    with transaction() as conn:
        delivery_id = conn.execute("""
            INSERT INTO Delivery (supplier_id, warehouse_id, delivery_date) VALUES (?, ?, ?)
        """, (supplier_id, warehouse_id, delivery_date)).lastrowid
        for product_id, quantity in quantities.items():
            cursor = conn.execute("""
                INSERT INTO DeliveryItem (delivery_id, product_id, quantity)
                SELECT ?, product_id, ?
                FROM SupplierProduct
                WHERE supplier_id = ? AND product_id = ?
            """, (delivery_id, quantity, supplier_id, product_id))
            if cursor.rowcount == 0:
                raise ValueError("That supplier does not sell one of those products.")
    return delivery_id


def receive_delivery(delivery_id):
    """Mark a delivery received today; trg_ReceiveDelivery adds its items to stock."""
    with transaction() as conn:
        cursor = conn.execute("""
            UPDATE Delivery
            SET status = 'RECEIVED', delivery_date = date('now', 'localtime')
            WHERE delivery_id = ? AND status = 'SCHEDULED'
        """, (delivery_id,))
        if cursor.rowcount == 0:
            raise ValueError("That delivery was already received.")


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------
def list_customers():
    """Customers with order count and spending; LEFT JOIN keeps those with none."""
    return query("""
        SELECT c.customer_id, c.name, c.email, c.phone, c.address,
               COUNT(os.order_id) AS order_count,
               COALESCE(SUM(CASE WHEN os.status <> 'CANCELLED'
                                 THEN os.order_total END), 0) AS total_spent
        FROM Customer AS c
        LEFT JOIN View_OrderSummary AS os ON c.customer_id = os.customer_id
        GROUP BY c.customer_id
        ORDER BY c.name
    """)


def get_customer(customer_id):
    return query_one("SELECT * FROM Customer WHERE customer_id = ?", (customer_id,))


def add_customer(name, email, phone, address):
    with transaction() as conn:
        try:
            conn.execute(
                "INSERT INTO Customer (name, email, phone, address) VALUES (?, ?, ?, ?)",
                (name, email, phone or None, address),
            )
        except sqlite3.IntegrityError as error:
            raise ValueError("A customer with that email already exists.") from error


def delete_customer(customer_id):
    """Delete a customer. The foreign key on Orders blocks this if they have any."""
    with transaction() as conn:
        try:
            conn.execute("DELETE FROM Customer WHERE customer_id = ?", (customer_id,))
        except sqlite3.IntegrityError as error:
            raise ValueError("Customers with orders can't be deleted.") from error


# ---------------------------------------------------------------------------
# Catalog: products, categories, and suppliers
# The save functions update a row, or add a new one when the id is None.
# ---------------------------------------------------------------------------
def get_product(product_id):
    return query_one("SELECT * FROM Product WHERE product_id = ?", (product_id,))


def save_product(product_id, sku, name, description, unit_price, category_id):
    """Save a product and return its id."""
    values = (sku, name, description or None, unit_price, category_id)
    with transaction() as conn:
        try:
            if product_id is None:
                return conn.execute("""
                    INSERT INTO Product (sku, name, description, unit_price, category_id)
                    VALUES (?, ?, ?, ?, ?)
                """, values).lastrowid
            conn.execute("""
                UPDATE Product
                SET sku = ?, name = ?, description = ?, unit_price = ?, category_id = ?
                WHERE product_id = ?
            """, (*values, product_id))
            return product_id
        except sqlite3.IntegrityError as error:
            raise ValueError("Choose a category and a SKU no other product uses.") from error


def delete_product(product_id):
    """Delete a product that has no stock, orders, or deliveries."""
    with transaction() as conn:
        try:
            cursor = conn.execute("""
                DELETE FROM Product
                WHERE product_id = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM ProductStock AS ps
                      WHERE ps.product_id = Product.product_id AND ps.quantity_on_hand > 0
                  )
            """, (product_id,))
        except sqlite3.IntegrityError as error:
            raise ValueError("Products with orders or deliveries can't be deleted.") from error
        if cursor.rowcount == 0:
            raise ValueError("Products that are still in stock can't be deleted.")


def product_suppliers(product_id):
    return query("""
        SELECT s.supplier_id, s.name, sp.unit_cost, sp.lead_time_days
        FROM SupplierProduct AS sp
        INNER JOIN Supplier AS s ON sp.supplier_id = s.supplier_id
        WHERE sp.product_id = ?
        ORDER BY sp.unit_cost
    """, (product_id,))


def save_product_supplier(product_id, supplier_id, unit_cost, lead_time_days):
    """Link a supplier to a product, or update the cost if already linked."""
    with transaction() as conn:
        conn.execute("""
            INSERT INTO SupplierProduct (supplier_id, product_id, unit_cost, lead_time_days)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (supplier_id, product_id) DO UPDATE
            SET unit_cost = excluded.unit_cost, lead_time_days = excluded.lead_time_days
        """, (supplier_id, product_id, unit_cost, lead_time_days))


def remove_product_supplier(product_id, supplier_id):
    with transaction() as conn:
        conn.execute(
            "DELETE FROM SupplierProduct WHERE product_id = ? AND supplier_id = ?",
            (product_id, supplier_id),
        )


def list_categories():
    """Categories with product counts; LEFT JOIN keeps the empty ones."""
    return query("""
        SELECT c.category_id, c.name, c.description, COUNT(p.product_id) AS product_count
        FROM Category AS c
        LEFT JOIN Product AS p ON c.category_id = p.category_id
        GROUP BY c.category_id
        ORDER BY c.name
    """)


def save_category(category_id, name, description):
    with transaction() as conn:
        try:
            if category_id is None:
                conn.execute(
                    "INSERT INTO Category (name, description) VALUES (?, ?)",
                    (name, description or None),
                )
            else:
                conn.execute(
                    "UPDATE Category SET name = ?, description = ? WHERE category_id = ?",
                    (name, description or None, category_id),
                )
        except sqlite3.IntegrityError as error:
            raise ValueError("A category with that name already exists.") from error


def delete_category(category_id):
    with transaction() as conn:
        try:
            conn.execute("DELETE FROM Category WHERE category_id = ?", (category_id,))
        except sqlite3.IntegrityError as error:
            raise ValueError("Categories with products can't be deleted.") from error


def list_suppliers():
    """Suppliers with the number of products each one sells."""
    return query("""
        SELECT s.*, COUNT(sp.product_id) AS product_count
        FROM Supplier AS s
        LEFT JOIN SupplierProduct AS sp ON s.supplier_id = sp.supplier_id
        GROUP BY s.supplier_id
        ORDER BY s.name
    """)


def save_supplier(supplier_id, name, contact_name, phone, email):
    values = (name, contact_name or None, phone or None, email or None)
    with transaction() as conn:
        try:
            if supplier_id is None:
                conn.execute(
                    "INSERT INTO Supplier (name, contact_name, phone, email) VALUES (?, ?, ?, ?)",
                    values,
                )
            else:
                conn.execute("""
                    UPDATE Supplier SET name = ?, contact_name = ?, phone = ?, email = ?
                    WHERE supplier_id = ?
                """, (*values, supplier_id))
        except sqlite3.IntegrityError as error:
            raise ValueError("A supplier with that name already exists.") from error


def delete_supplier(supplier_id):
    with transaction() as conn:
        try:
            conn.execute("DELETE FROM Supplier WHERE supplier_id = ?", (supplier_id,))
        except sqlite3.IntegrityError as error:
            raise ValueError("Suppliers with deliveries can't be deleted.") from error


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------
def sales_rankings(category_id=None, warehouse_id=None, top_n=3):
    """Top N products by revenue within each category (CTE + DENSE_RANK)."""
    return query("""
        WITH Ranked AS (
            SELECT c.name AS category_name, p.name AS product_name,
                   SUM(oli.quantity) AS units_sold,
                   SUM(oli.quantity * oli.unit_price) AS revenue,
                   DENSE_RANK() OVER (
                       PARTITION BY p.category_id
                       ORDER BY SUM(oli.quantity * oli.unit_price) DESC
                   ) AS sales_rank
            FROM OrderLineItem AS oli
            INNER JOIN Orders AS o ON oli.order_id = o.order_id
            INNER JOIN Product AS p ON oli.product_id = p.product_id
            INNER JOIN Category AS c ON p.category_id = c.category_id
            WHERE o.status <> 'CANCELLED'
              AND (:category_id IS NULL OR p.category_id = :category_id)
              AND (:warehouse_id IS NULL OR o.warehouse_id = :warehouse_id)
            GROUP BY p.product_id
        )
        SELECT * FROM Ranked
        WHERE sales_rank <= :top_n
        ORDER BY category_name, sales_rank
    """, {"category_id": category_id, "warehouse_id": warehouse_id, "top_n": top_n})
