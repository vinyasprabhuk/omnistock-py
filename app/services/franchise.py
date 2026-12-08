"""
Franchise transfer: the central kitchen supplies dishes (by the kg) to
franchise outlets in named shipments (e.g. Morning / Evening) and bills
them.

Admin configures three things -- the outlets (name, location, owner,
company, phone), the dishes supplied with their food cost per kg, and the
shipments. The Franchise Transfer page then takes a kg per dish, prices it
from that configuration, adds GST (No GST / 5% / 18%) and generates an
invoice with status SHIPPED, which can be edited afterwards.

An invoice snapshots the outlet's details and each line's dish name and
rate when it is made, so later edits to the setup (a new price, a renamed
outlet) never rewrite a bill that has already gone out.

The tables are created on first use (CREATE TABLE IF NOT EXISTS), so a
deploy needs no manual migration -- tools/migrate_add_franchise.py runs the
same SQL for anyone who prefers to do it by hand.
"""
from __future__ import annotations

import math
import sqlite3

from app.dates import now_db, today_key
from app.db import new_id

GST_RATES = (0, 5, 18)
GST_LABELS = {0: "No GST", 5: "5%", 18: "18%"}
STATUS_SHIPPED = "SHIPPED"
MAX_KG = 100_000
MAX_COST_PER_KG = 1_000_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS Franchise (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    ownerName TEXT NOT NULL DEFAULT '',
    companyName TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    createdAt TEXT NOT NULL,
    updatedAt TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS FranchiseDish (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    costPerKg REAL NOT NULL DEFAULT 0,
    sortOrder INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    createdAt TEXT NOT NULL,
    updatedAt TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS FranchiseShipment (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sortOrder INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    createdAt TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS FranchiseInvoice (
    id TEXT PRIMARY KEY,
    invoiceNumber TEXT NOT NULL UNIQUE,
    franchiseId TEXT REFERENCES Franchise(id),
    franchiseName TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    ownerName TEXT NOT NULL DEFAULT '',
    companyName TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    shipmentId TEXT REFERENCES FranchiseShipment(id),
    shipmentName TEXT NOT NULL,
    invoiceDate TEXT NOT NULL,
    gstRate REAL NOT NULL DEFAULT 0,
    subtotal REAL NOT NULL DEFAULT 0,
    gstAmount REAL NOT NULL DEFAULT 0,
    total REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'SHIPPED',
    createdById TEXT REFERENCES User(id),
    createdAt TEXT NOT NULL,
    updatedAt TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS FranchiseInvoice_date_idx ON FranchiseInvoice(invoiceDate);

CREATE TABLE IF NOT EXISTS FranchiseInvoiceLine (
    id TEXT PRIMARY KEY,
    invoiceId TEXT NOT NULL REFERENCES FranchiseInvoice(id) ON DELETE CASCADE,
    dishId TEXT REFERENCES FranchiseDish(id),
    dishName TEXT NOT NULL,
    qtyKg REAL NOT NULL,
    ratePerKg REAL NOT NULL,
    amount REAL NOT NULL,
    sortOrder INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS FranchiseInvoiceLine_invoice_idx ON FranchiseInvoiceLine(invoiceId);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


# --- Input helpers ---

def _text(value: str | None, label: str, required: bool = False, limit: int = 120) -> str:
    text = " ".join((value or "").split())
    if required and not text:
        raise ValueError(f"{label} is required.")
    if len(text) > limit:
        raise ValueError(f"{label} is too long (at most {limit} characters).")
    return text


def _number(raw: str | float | None, label: str, maximum: float) -> float | None:
    """None for a blank box; ValueError (fit to show) for anything that isn't a
    sensible non-negative number."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a number.") from None
    if not math.isfinite(value) or value < 0 or value > maximum:
        raise ValueError(f"{label} must be a number from 0 up to {maximum:,.0f}.")
    return value


def parse_gst(raw: str | float | None) -> int:
    try:
        rate = int(float(raw if raw not in (None, "") else 0))
    except (TypeError, ValueError):
        raise ValueError("Choose No GST, 5% or 18%.") from None
    if rate not in GST_RATES:
        raise ValueError("Choose No GST, 5% or 18%.")
    return rate


def _money(value: float) -> float:
    return round(value + 1e-9, 2)


# --- Outlets ---

def list_outlets(conn: sqlite3.Connection) -> list[dict]:
    ensure_schema(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM Franchise WHERE active = 1 ORDER BY name COLLATE NOCASE")]


def _outlet_fields(name, location, owner_name, company_name, phone) -> dict:
    return {
        "name": _text(name, "Outlet name", required=True),
        "location": _text(location, "Location"),
        "ownerName": _text(owner_name, "Owner name"),
        "companyName": _text(company_name, "Company name"),
        "phone": _text(phone, "Phone number", limit=30),
    }


def create_outlet(conn, name, location, owner_name, company_name, phone) -> str:
    ensure_schema(conn)
    f = _outlet_fields(name, location, owner_name, company_name, phone)
    outlet_id, now = new_id(), now_db()
    conn.execute(
        "INSERT INTO Franchise (id, name, location, ownerName, companyName, phone, active, createdAt, updatedAt) "
        "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (outlet_id, f["name"], f["location"], f["ownerName"], f["companyName"], f["phone"], now, now),
    )
    conn.commit()
    return outlet_id


def update_outlet(conn, outlet_id, name, location, owner_name, company_name, phone) -> None:
    ensure_schema(conn)
    if conn.execute("SELECT 1 FROM Franchise WHERE id = ? AND active = 1", (outlet_id,)).fetchone() is None:
        raise LookupError(outlet_id)
    f = _outlet_fields(name, location, owner_name, company_name, phone)
    conn.execute(
        "UPDATE Franchise SET name = ?, location = ?, ownerName = ?, companyName = ?, phone = ?, updatedAt = ? WHERE id = ?",
        (f["name"], f["location"], f["ownerName"], f["companyName"], f["phone"], now_db(), outlet_id),
    )
    conn.commit()


def remove_outlet(conn, outlet_id) -> str:
    """Soft-removes (existing invoices keep their snapshot). Returns the name."""
    ensure_schema(conn)
    row = conn.execute("SELECT name FROM Franchise WHERE id = ? AND active = 1", (outlet_id,)).fetchone()
    if row is None:
        raise LookupError(outlet_id)
    conn.execute("UPDATE Franchise SET active = 0, updatedAt = ? WHERE id = ?", (now_db(), outlet_id))
    conn.commit()
    return row["name"]


# --- Dishes ---

def list_dishes(conn: sqlite3.Connection) -> list[dict]:
    ensure_schema(conn)
    return [dict(r) for r in conn.execute(
        "SELECT * FROM FranchiseDish WHERE active = 1 ORDER BY sortOrder, name COLLATE NOCASE")]


def _dish_fields(conn, name, cost, exclude_id=None) -> tuple[str, float]:
    name = _text(name, "Dish name", required=True)
    cost_value = _number(cost, "Food cost per kg", MAX_COST_PER_KG)
    if cost_value is None:
        raise ValueError("Food cost per kg is required.")
    clash = conn.execute(
        "SELECT id FROM FranchiseDish WHERE active = 1 AND lower(name) = lower(?) AND id != ?",
        (name, exclude_id or ""),
    ).fetchone()
    if clash:
        raise ValueError(f"{name} is already in the list.")
    return name, cost_value


def create_dish(conn, name, cost) -> str:
    ensure_schema(conn)
    name, cost_value = _dish_fields(conn, name, cost)
    max_sort = conn.execute("SELECT MAX(sortOrder) FROM FranchiseDish").fetchone()[0]
    dish_id, now = new_id(), now_db()
    conn.execute(
        "INSERT INTO FranchiseDish (id, name, costPerKg, sortOrder, active, createdAt, updatedAt) VALUES (?, ?, ?, ?, 1, ?, ?)",
        (dish_id, name, cost_value, (max_sort if max_sort is not None else -1) + 1, now, now),
    )
    conn.commit()
    return dish_id


def update_dish(conn, dish_id, name, cost) -> None:
    ensure_schema(conn)
    if conn.execute("SELECT 1 FROM FranchiseDish WHERE id = ? AND active = 1", (dish_id,)).fetchone() is None:
        raise LookupError(dish_id)
    name, cost_value = _dish_fields(conn, name, cost, exclude_id=dish_id)
    conn.execute("UPDATE FranchiseDish SET name = ?, costPerKg = ?, updatedAt = ? WHERE id = ?",
                 (name, cost_value, now_db(), dish_id))
    conn.commit()


def remove_dish(conn, dish_id) -> str:
    ensure_schema(conn)
    row = conn.execute("SELECT name FROM FranchiseDish WHERE id = ? AND active = 1", (dish_id,)).fetchone()
    if row is None:
        raise LookupError(dish_id)
    conn.execute("UPDATE FranchiseDish SET active = 0, updatedAt = ? WHERE id = ?", (now_db(), dish_id))
    conn.commit()
    return row["name"]


# --- Shipments ---

def list_shipments(conn: sqlite3.Connection) -> list[dict]:
    ensure_schema(conn)
    return [dict(r) for r in conn.execute(
        "SELECT * FROM FranchiseShipment WHERE active = 1 ORDER BY sortOrder, name COLLATE NOCASE")]


def _shipment_name(conn, name, exclude_id=None) -> str:
    name = _text(name, "Shipment name", required=True, limit=60)
    clash = conn.execute(
        "SELECT id FROM FranchiseShipment WHERE active = 1 AND lower(name) = lower(?) AND id != ?",
        (name, exclude_id or ""),
    ).fetchone()
    if clash:
        raise ValueError(f"{name} already exists.")
    return name


def create_shipment(conn, name) -> str:
    ensure_schema(conn)
    name = _shipment_name(conn, name)
    max_sort = conn.execute("SELECT MAX(sortOrder) FROM FranchiseShipment").fetchone()[0]
    shipment_id = new_id()
    conn.execute(
        "INSERT INTO FranchiseShipment (id, name, sortOrder, active, createdAt) VALUES (?, ?, ?, 1, ?)",
        (shipment_id, name, (max_sort if max_sort is not None else -1) + 1, now_db()),
    )
    conn.commit()
    return shipment_id


def update_shipment(conn, shipment_id, name) -> None:
    ensure_schema(conn)
    if conn.execute("SELECT 1 FROM FranchiseShipment WHERE id = ? AND active = 1", (shipment_id,)).fetchone() is None:
        raise LookupError(shipment_id)
    conn.execute("UPDATE FranchiseShipment SET name = ? WHERE id = ?", (_shipment_name(conn, name, shipment_id), shipment_id))
    conn.commit()


def remove_shipment(conn, shipment_id) -> str:
    ensure_schema(conn)
    row = conn.execute("SELECT name FROM FranchiseShipment WHERE id = ? AND active = 1", (shipment_id,)).fetchone()
    if row is None:
        raise LookupError(shipment_id)
    conn.execute("UPDATE FranchiseShipment SET active = 0 WHERE id = ?", (shipment_id,))
    conn.commit()
    return row["name"]


# --- Invoices ---

def _next_invoice_number(conn) -> str:
    highest = 0
    for row in conn.execute("SELECT invoiceNumber FROM FranchiseInvoice WHERE invoiceNumber LIKE 'INV-%'"):
        tail = row["invoiceNumber"][4:]
        if tail.isdigit():
            highest = max(highest, int(tail))
    return f"INV-{highest + 1:04d}"


def _totals(amounts: list[float], gst_rate: int) -> tuple[float, float, float]:
    subtotal = _money(sum(amounts))
    gst_amount = _money(subtotal * gst_rate / 100)
    return subtotal, gst_amount, _money(subtotal + gst_amount)


def _date(raw: str | None) -> str:
    value = (raw or "").strip() or today_key()
    parts = value.split("-")
    if len(parts) != 3 or not all(p.isdigit() for p in parts) or len(parts[0]) != 4:
        raise ValueError("Enter the invoice date as a valid date.")
    try:
        from datetime import date
        date(int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        raise ValueError("Enter the invoice date as a valid date.") from None
    return value


def _read_quantities(raw: dict[str, str]) -> dict[str, float]:
    """{id: kg-text} -> {id: kg} dropping blank/zero boxes; ValueError names nothing
    but the problem so the message can be shown as is."""
    out: dict[str, float] = {}
    for key, text in raw.items():
        kg = _number(text, "Kg", MAX_KG)
        if kg:
            out[key] = kg
    return out


def create_invoice(conn, user_id, franchise_id, shipment_id, invoice_date, gst, quantities: dict[str, str]) -> str:
    """quantities: {dishId: kg-text}. Returns the new invoice id (status SHIPPED)."""
    ensure_schema(conn)
    outlet = conn.execute("SELECT * FROM Franchise WHERE id = ? AND active = 1", (franchise_id,)).fetchone()
    if outlet is None:
        raise ValueError("Choose a franchise outlet.")
    shipment = conn.execute("SELECT * FROM FranchiseShipment WHERE id = ? AND active = 1", (shipment_id,)).fetchone()
    if shipment is None:
        raise ValueError("Choose a shipment.")
    gst_rate = parse_gst(gst)
    date_key = _date(invoice_date)
    kgs = _read_quantities(quantities)
    if not kgs:
        raise ValueError("Enter the kg for at least one dish.")

    dishes = {d["id"]: d for d in list_dishes(conn)}
    lines = []
    for dish_id, kg in kgs.items():
        dish = dishes.get(dish_id)
        if dish is None:
            raise ValueError("One of the dishes is no longer in the list. Reload the page and try again.")
        lines.append((dish, kg))
    lines.sort(key=lambda pair: (pair[0]["sortOrder"], pair[0]["name"].lower()))

    amounts = [_money(kg * dish["costPerKg"]) for dish, kg in lines]
    subtotal, gst_amount, total = _totals(amounts, gst_rate)
    invoice_id, now = new_id(), now_db()
    conn.execute(
        "INSERT INTO FranchiseInvoice (id, invoiceNumber, franchiseId, franchiseName, location, ownerName, companyName, "
        "phone, shipmentId, shipmentName, invoiceDate, gstRate, subtotal, gstAmount, total, status, createdById, "
        "createdAt, updatedAt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (invoice_id, _next_invoice_number(conn), outlet["id"], outlet["name"], outlet["location"], outlet["ownerName"],
         outlet["companyName"], outlet["phone"], shipment["id"], shipment["name"], date_key, gst_rate, subtotal,
         gst_amount, total, STATUS_SHIPPED, user_id, now, now),
    )
    for order, ((dish, kg), amount) in enumerate(zip(lines, amounts)):
        conn.execute(
            "INSERT INTO FranchiseInvoiceLine (id, invoiceId, dishId, dishName, qtyKg, ratePerKg, amount, sortOrder) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id(), invoice_id, dish["id"], dish["name"], kg, dish["costPerKg"], amount, order),
        )
    conn.commit()
    return invoice_id


def get_invoice(conn, invoice_id) -> dict | None:
    ensure_schema(conn)
    row = conn.execute("SELECT * FROM FranchiseInvoice WHERE id = ?", (invoice_id,)).fetchone()
    if row is None:
        return None
    invoice = dict(row)
    invoice["lines"] = [dict(r) for r in conn.execute(
        "SELECT * FROM FranchiseInvoiceLine WHERE invoiceId = ? ORDER BY sortOrder, dishName COLLATE NOCASE", (invoice_id,))]
    return invoice


def list_invoices(conn, limit: int = 50) -> list[dict]:
    ensure_schema(conn)
    return [dict(r) for r in conn.execute(
        "SELECT i.*, (SELECT COUNT(*) FROM FranchiseInvoiceLine l WHERE l.invoiceId = i.id) AS lineCount "
        "FROM FranchiseInvoice i ORDER BY i.invoiceDate DESC, i.invoiceNumber DESC LIMIT ?", (limit,))]


def update_invoice(conn, invoice_id, shipment_id, invoice_date, gst, line_kgs: dict[str, str],
                   removed_line_ids: set[str], added_kgs: dict[str, str]) -> None:
    """line_kgs: {lineId: kg-text} for existing lines; a line is dropped when
    ticked for removal or its kg is blank/0. added_kgs: {dishId: kg-text} for
    dishes newly added at today's catalogue rate. Applies nothing unless the
    whole edit is valid and leaves at least one item."""
    invoice = get_invoice(conn, invoice_id)
    if invoice is None:
        raise LookupError(invoice_id)
    shipment = conn.execute("SELECT * FROM FranchiseShipment WHERE id = ? AND active = 1", (shipment_id,)).fetchone()
    if shipment is None and shipment_id == invoice["shipmentId"]:
        shipment = conn.execute("SELECT * FROM FranchiseShipment WHERE id = ?", (shipment_id,)).fetchone()
    if shipment is None:
        raise ValueError("Choose a shipment.")
    gst_rate = parse_gst(gst)
    date_key = _date(invoice_date)

    kept: list[tuple[dict, float]] = []
    for line in invoice["lines"]:
        if line["id"] in removed_line_ids:
            continue
        kg = _number(line_kgs.get(line["id"], ""), f"Kg for {line['dishName']}", MAX_KG)
        if kg:
            kept.append((line, kg))
    added = _read_quantities(added_kgs)
    dishes = {d["id"]: d for d in list_dishes(conn)}
    new_lines = []
    for dish_id, kg in added.items():
        dish = dishes.get(dish_id)
        if dish is None:
            raise ValueError("One of the dishes is no longer in the list. Reload the page and try again.")
        new_lines.append((dish, kg))
    if not kept and not new_lines:
        raise ValueError("An invoice needs at least one item.")

    rows = [(line["dishId"], line["dishName"], kg, line["ratePerKg"]) for line, kg in kept]
    rows += [(dish["id"], dish["name"], kg, dish["costPerKg"]) for dish, kg in new_lines]
    amounts = [_money(kg * rate) for _, _, kg, rate in rows]
    subtotal, gst_amount, total = _totals(amounts, gst_rate)

    conn.execute("DELETE FROM FranchiseInvoiceLine WHERE invoiceId = ?", (invoice_id,))
    for order, ((dish_id, name, kg, rate), amount) in enumerate(zip(rows, amounts)):
        conn.execute(
            "INSERT INTO FranchiseInvoiceLine (id, invoiceId, dishId, dishName, qtyKg, ratePerKg, amount, sortOrder) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id(), invoice_id, dish_id, name, kg, rate, amount, order),
        )
    conn.execute(
        "UPDATE FranchiseInvoice SET shipmentId = ?, shipmentName = ?, invoiceDate = ?, gstRate = ?, subtotal = ?, "
        "gstAmount = ?, total = ?, updatedAt = ? WHERE id = ?",
        (shipment["id"], shipment["name"], date_key, gst_rate, subtotal, gst_amount, total, now_db(), invoice_id),
    )
    conn.commit()
