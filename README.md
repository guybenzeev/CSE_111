# CSE_111

## StockFlow

Multi-warehouse inventory and order management, by Guy Ben Zeev and Vishwa Reddy.
Built with Python, Flask, and SQLite.

### Run the app

From the repo root, in PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python app\app.py
```

If pip reports a certificate error, add `--use-feature=truststore` to the install command.

Then open http://127.0.0.1:5000. Only the last command is needed after the first time.

### Reset the data

Erases anything added through the app and restores the sample data:

```powershell
python Database\build_checkpoint3_db.py
```

### Files

| File | Purpose |
|---|---|
| `app/app.py` | Pages, buttons, and input validation |
| `app/db.py` | Every SQL statement the app runs, all parameterized |
| `app/templates/`, `app/static/` | HTML pages and styling |
| `Database/create_schema.sql` | Tables |
| `Database/seed_data.sql` | Sample data |
| `Database/Checkpoint3-script.sql` | Views and triggers used by the app |
| `Database/Checkpoint3-dbase.sqlite3` | The app's database |
