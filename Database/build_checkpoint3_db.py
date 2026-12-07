"""Build a fresh Checkpoint3-dbase.sqlite3 for the web app.

    python Database/build_checkpoint3_db.py

This ERASES any orders, deliveries, or customers added through the app, so use
it to reset the data before a demo. The Checkpoint 2 database is not touched.
"""

import sqlite3
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "Checkpoint3-dbase.sqlite3"

# The sample data was written as if today were 2026-11-16. Moving every date
# forward three weeks makes it current for demo week (December 7-11).
DATE_SHIFT = "+21 days"


def build(db_path: Path = DB_PATH) -> None:
    """Create the tables, load the sample data, then add views and triggers."""
    db_path.unlink(missing_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript((HERE / "create_schema.sql").read_text(encoding="utf-8"))
        conn.executescript((HERE / "seed_data.sql").read_text(encoding="utf-8"))
        with conn:
            conn.execute("UPDATE Orders SET order_date = datetime(order_date, ?)", (DATE_SHIFT,))
            conn.execute("UPDATE Delivery SET delivery_date = date(delivery_date, ?)", (DATE_SHIFT,))
        # Triggers go last so that loading the sample orders does not fire them.
        conn.executescript((HERE / "Checkpoint3-script.sql").read_text(encoding="utf-8"))
    finally:
        conn.close()


if __name__ == "__main__":
    build()
    print(f"Built {DB_PATH}")
