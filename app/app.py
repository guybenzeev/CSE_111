"""StockFlow web app: the pages and forms the user interacts with.

    python app/app.py      then open http://127.0.0.1:5000

Each function below handles one page or one button. It reads and validates the
user's input, calls a function in db.py, and shows the result. There is no SQL
in this file.
"""

import os
import sqlite3
from datetime import date

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for

import db

app = Flask(__name__)
app.secret_key = os.urandom(16)  # signs the login cookie; restarting logs everyone out

ORDER_STATUSES = ["PENDING", "SHIPPED", "DELIVERED", "CANCELLED"]
DELIVERY_STATUSES = ["SCHEDULED", "RECEIVED"]
MAX_QUANTITY = 1_000_000


# ---------------------------------------------------------------------------
# Input validation helpers
# ---------------------------------------------------------------------------
def choice(name, allowed):
    """Read a dropdown filter; anything not in the allowed list means 'all'."""
    value = request.args.get(name)
    return value if value in allowed else None


def positive_int(value, label):
    """Convert form text to a whole number from 1 to MAX_QUANTITY."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 0
    if not 1 <= number <= MAX_QUANTITY:
        raise ValueError(f"{label} must be a whole number of at least 1.")
    return number


def amount(value, label):
    """Convert form text to a dollar amount from 0 to 1,000,000."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = -1
    if not 0 <= number <= 1_000_000:
        raise ValueError(f"{label} must be a dollar amount of zero or more.")
    return round(number, 2)


def text_fields(*names, required=()):
    """Read text boxes from the form, checking that the required ones are filled."""
    fields = {name: request.form.get(name, "").strip() for name in names}
    for name in required:
        if not fields[name]:
            raise ValueError(f"Enter a value for {name}.")
    return fields


def form_quantities():
    """Read boxes named qty_<product_id>; blank or 0 means the item is not wanted."""
    quantities = {
        int(key[4:]): positive_int(value, "Quantity")
        for key, value in request.form.items()
        if key.startswith("qty_") and key[4:].isdigit() and value.strip() not in ("", "0")
    }
    if not quantities:
        raise ValueError("Enter a quantity for at least one product.")
    return quantities


def attempt(action, success):
    """Run a database change, then show a success or error message."""
    try:
        result = action()
    except (ValueError, sqlite3.IntegrityError) as error:
        flash(str(error), "error")
        return None
    flash(success, "success")
    return result


@app.errorhandler(OverflowError)
def number_too_large(error):
    """A number too big for SQLite can only come from a hand-edited request."""
    return "That number is too large.", 400


@app.template_filter("money")
def money(value):
    return f"${value or 0:,.2f}"


# ---------------------------------------------------------------------------
# Login
# This is a simple role picker for the demo: there are no passwords. The choice
# is kept in a signed cookie, and check_access() runs before every page.
# ---------------------------------------------------------------------------
CUSTOMER_PAGES = {"new_order", "orders", "order_detail", "order_status"}
CUSTOMER_ONLY = {"new_order"}


@app.before_request
def check_access():
    """Send visitors to the login page and keep each role on its own pages."""
    g.customer = None  # the logged-in customer, or None for a manager
    if request.endpoint in ("login", "logout", "static"):
        return None
    if session.get("role") == "customer":
        g.customer = db.get_customer(session["customer_id"])
        if g.customer and request.endpoint not in CUSTOMER_PAGES:
            return redirect(url_for("new_order"))
        if g.customer:
            return None
    elif session.get("role") == "manager":
        if request.endpoint in CUSTOMER_ONLY:
            return redirect(url_for("dashboard"))
        return None
    session.clear()
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        session.clear()
        if request.form.get("role") == "manager":
            session["role"] = "manager"
            return redirect(url_for("dashboard"))
        customer = db.get_customer(request.form.get("customer_id", type=int))
        if customer:
            session.update(role="customer", customer_id=customer["customer_id"])
            return redirect(url_for("new_order"))
        flash("Choose a customer.", "error")
    elif session.get("role"):
        return redirect(url_for("dashboard"))  # already logged in
    return render_template("login.html", customers=db.list_customers())


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# Dashboard, inventory, and reordering
# ---------------------------------------------------------------------------
@app.get("/")
def dashboard():
    return render_template(
        "dashboard.html",
        totals=db.dashboard_totals(),
        summary=db.warehouse_summary(),
        pending=db.list_orders(status="PENDING"),
    )


@app.get("/inventory")
def inventory():
    return render_template(
        "inventory.html",
        rows=db.search_inventory(
            request.args.get("text", "").strip(),
            request.args.get("warehouse_id", type=int),
            request.args.get("category_id", type=int),
        ),
        warehouses=db.warehouses(),
        categories=db.categories(),
    )


@app.get("/low-stock")
def low_stock():
    return render_template(
        "low_stock.html",
        rows=db.low_stock(request.args.get("warehouse_id", type=int)),
        warehouses=db.warehouses(),
    )


@app.post("/reorder")
def reorder():
    def action():
        return db.reorder(
            positive_int(request.form.get("warehouse_id"), "Warehouse"),
            positive_int(request.form.get("product_id"), "Product"),
            positive_int(request.form.get("quantity"), "Quantity"),
        )

    attempt(action, "Delivery scheduled with the cheapest supplier.")
    return redirect(url_for("low_stock"))


# ---------------------------------------------------------------------------
# Orders
# ---------------------------------------------------------------------------
@app.get("/orders")
def orders():
    return render_template(
        "orders.html",
        rows=db.list_orders(
            choice("status", ORDER_STATUSES),
            request.args.get("warehouse_id", type=int),
            # Customers only ever see their own orders.
            g.customer["customer_id"] if g.customer else request.args.get("customer_id", type=int),
        ),
        customers=db.list_customers(),
        statuses=ORDER_STATUSES,
        warehouses=db.warehouses(),
    )


def visible_order(order_id):
    """Get an order, or show "not found" if it belongs to another customer."""
    order = db.get_order(order_id)
    if order is None or (g.customer and order["customer_id"] != g.customer["customer_id"]):
        abort(404)
    return order


@app.get("/orders/<int:order_id>")
def order_detail(order_id):
    order = visible_order(order_id)
    return render_template("order_detail.html", order=order, lines=db.get_order_lines(order_id))


@app.route("/orders/new", methods=["GET", "POST"])
def new_order():
    """Show the order form (GET) or place the order (POST)."""
    if request.method == "POST":
        order_id = attempt(
            lambda: db.place_order(
                g.customer["customer_id"],
                form_quantities(),
                request.form.get("shipping_address", "").strip(),
            ),
            "Order placed. A warehouse was assigned and the stock is reserved.",
        )
        if order_id:
            return redirect(url_for("order_detail", order_id=order_id))
    # After an error the form is shown again with what the user had typed.
    return render_template(
        "new_order.html",
        categories=db.categories(),
        products=db.order_catalog(),
    )


@app.post("/orders/<int:order_id>/status")
def order_status(order_id):
    new_status = request.form.get("status")
    if new_status not in ORDER_STATUSES:
        abort(400)
    visible_order(order_id)
    if g.customer and new_status != "CANCELLED":
        abort(403)  # customers can cancel, but only managers ship and deliver
    message = f"Order {order_id} is now {new_status.lower()}."
    if new_status == "CANCELLED":
        message += " Its stock was returned to the warehouse."
    attempt(lambda: db.update_order_status(order_id, new_status), message)
    return redirect(url_for("order_detail", order_id=order_id))


# ---------------------------------------------------------------------------
# Deliveries
# ---------------------------------------------------------------------------
@app.get("/deliveries")
def deliveries():
    return render_template(
        "deliveries.html",
        rows=db.list_deliveries(choice("status", DELIVERY_STATUSES)),
        statuses=DELIVERY_STATUSES,
    )


@app.route("/deliveries/new", methods=["GET", "POST"])
def new_delivery():
    """Choose a supplier, then record what it is sending and to which warehouse."""
    supplier_id = request.values.get("supplier_id", type=int)
    if request.method == "POST":
        def action():
            try:
                delivery_date = date.fromisoformat(request.form.get("delivery_date", ""))
            except ValueError:
                raise ValueError("Choose a delivery date.") from None
            return db.schedule_delivery(
                supplier_id,
                positive_int(request.form.get("warehouse_id"), "Warehouse"),
                delivery_date.isoformat(),
                form_quantities(),
            )

        if attempt(action, "Delivery scheduled. Click Receive when it arrives."):
            return redirect(url_for("deliveries"))
    return render_template(
        "new_delivery.html",
        supplier_id=supplier_id,
        suppliers=db.list_suppliers(),
        warehouses=db.warehouses(),
        products=db.supplier_catalog(supplier_id),
        today=date.today().isoformat(),
    )


@app.post("/deliveries/<int:delivery_id>/receive")
def receive_delivery(delivery_id):
    attempt(
        lambda: db.receive_delivery(delivery_id),
        f"Delivery {delivery_id} received. Its items were added to stock.",
    )
    return redirect(url_for("deliveries"))


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------
@app.get("/customers")
def customers():
    return render_template("customers.html", rows=db.list_customers())


@app.post("/customers")
def add_customer():
    def action():
        required = ("name", "email", "address")
        db.add_customer(**text_fields("name", "email", "phone", "address", required=required))

    attempt(action, "Customer added.")
    return redirect(url_for("customers"))


@app.post("/customers/<int:customer_id>/delete")
def delete_customer(customer_id):
    attempt(lambda: db.delete_customer(customer_id), "Customer deleted.")
    return redirect(url_for("customers"))


# ---------------------------------------------------------------------------
# Catalog: products, categories, and suppliers
# The save pages add a new row (no id in the address) or edit one (id given).
# ---------------------------------------------------------------------------
@app.get("/products")
def products():
    return render_template("products.html", rows=db.order_catalog())


@app.route("/products/new", methods=["GET", "POST"])
@app.route("/products/<int:product_id>", methods=["GET", "POST"])
def product_form(product_id=None):
    product = db.get_product(product_id) if product_id is not None else None
    if product_id is not None and product is None:
        abort(404)
    if request.method == "POST":
        def action():
            return db.save_product(
                product_id,
                **text_fields("sku", "name", "description", required=("sku", "name")),
                unit_price=amount(request.form.get("unit_price"), "Price"),
                category_id=positive_int(request.form.get("category_id"), "Category"),
            )

        saved_id = attempt(action, "Product saved.")
        if saved_id:
            return redirect(url_for("product_form", product_id=saved_id))
    return render_template(
        "product_form.html",
        product=product,
        # Show what was typed after an error; otherwise show the saved values.
        values=dict(request.form or product or {}),
        categories=db.categories(),
        linked=db.product_suppliers(product_id),
        suppliers=db.list_suppliers(),
    )


@app.post("/products/<int:product_id>/delete")
def delete_product(product_id):
    attempt(lambda: db.delete_product(product_id), "Product deleted.")
    return redirect(url_for("products"))


@app.post("/products/<int:product_id>/suppliers")
def save_product_supplier(product_id):
    attempt(
        lambda: db.save_product_supplier(
            product_id,
            positive_int(request.form.get("supplier_id"), "Supplier"),
            amount(request.form.get("unit_cost"), "Cost"),
            positive_int(request.form.get("lead_time_days"), "Lead time"),
        ),
        "Supplier saved for this product.",
    )
    return redirect(url_for("product_form", product_id=product_id))


@app.post("/products/<int:product_id>/suppliers/<int:supplier_id>/delete")
def remove_product_supplier(product_id, supplier_id):
    attempt(lambda: db.remove_product_supplier(product_id, supplier_id), "Supplier removed.")
    return redirect(url_for("product_form", product_id=product_id))


@app.get("/categories")
def categories():
    return render_template("categories.html", rows=db.list_categories())


@app.post("/categories")
@app.post("/categories/<int:category_id>")
def save_category(category_id=None):
    attempt(
        lambda: db.save_category(category_id, **text_fields("name", "description", required=("name",))),
        "Category saved.",
    )
    return redirect(url_for("categories"))


@app.post("/categories/<int:category_id>/delete")
def delete_category(category_id):
    attempt(lambda: db.delete_category(category_id), "Category deleted.")
    return redirect(url_for("categories"))


@app.get("/suppliers")
def suppliers():
    return render_template("suppliers.html", rows=db.list_suppliers())


@app.post("/suppliers")
@app.post("/suppliers/<int:supplier_id>")
def save_supplier(supplier_id=None):
    attempt(
        lambda: db.save_supplier(
            supplier_id, **text_fields("name", "contact_name", "phone", "email", required=("name",))
        ),
        "Supplier saved.",
    )
    return redirect(url_for("suppliers"))


@app.post("/suppliers/<int:supplier_id>/delete")
def delete_supplier(supplier_id):
    attempt(lambda: db.delete_supplier(supplier_id), "Supplier deleted.")
    return redirect(url_for("suppliers"))


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------
@app.get("/reports")
def reports():
    return render_template(
        "reports.html",
        rows=db.sales_rankings(
            request.args.get("category_id", type=int),
            request.args.get("warehouse_id", type=int),
            request.args.get("top_n", default=3, type=int),
        ),
        categories=db.categories(),
        warehouses=db.warehouses(),
    )


if __name__ == "__main__":
    app.run(port=5000)
