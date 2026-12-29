"""
Franchise transfer: the central kitchen supplies dishes (by the kg) to
franchise outlets in named shipments (e.g. Morning / Evening) and bills
them.

Admin configures the outlets (name, location, owner, company, phone, GST
number), the dishes each outlet is supplied with -- every outlet has its own
list and its own food cost per kg -- and the shipments, plus the supplier's
own GST number. The Franchise Transfer page then takes a kg per dish, prices
it from that outlet's list, adds GST (No GST / 5% / 18%) and generates an
invoice with status SHIPPED and payment UNPAID, which is marked paid once the
money is received. Afterwards an invoice can only have items removed or added
(at today's cost) -- the rate of a line already on it never changes.

Transfers need an Admin's approval. Admin can transfer directly; a Manager submits a
request (outlet, shipment, kg per dish, priced at that moment) that sits PENDING until an
Admin approves it -- which generates the invoice from exactly what was requested -- or
rejects it with a reason. Only an approved/generated invoice can be shared on WhatsApp.

A franchisee login (role FRANCHISEE) is tied to one outlet and sees only that
outlet's shipments on the Shipments dashboard.

An invoice snapshots the outlet's details, both GST numbers and each line's
dish name and rate when it is made, so later edits to the setup never rewrite
a bill that has already gone out.

The tables are created on first use (CREATE TABLE IF NOT EXISTS), so a
deploy needs no manual migration -- tools/migrate_add_franchise.py runs the
same SQL for anyone who prefers to do it by hand.
"""
from __future__ import annotations

import math
import re
import sqlite3

from urllib.parse import quote

from app.dates import format_date_key, now_db, parse_date_key, shift_date_key, today_key
from app.db import new_id
from app.services.recipe_cost import recipe_costs

GST_RATES = (0, 5, 18)
GST_LABELS = {0: "No GST", 5: "5%", 18: "18%"}
STATUS_SHIPPED = "SHIPPED"
STATUS_DELETED = "DELETED"
STATUS_HISTORY = "HISTORY"  # a saved copy of an invoice as it was before re-pricing: editable, never counted
_LIVE = "status NOT IN ('DELETED', 'HISTORY')"
REQ_PENDING, REQ_APPROVED, REQ_REJECTED, REQ_CANCELLED = "PENDING", "APPROVED", "REJECTED", "CANCELLED"
UNPAID = "UNPAID"
PAID = "PAID"
SUMMARY_DAYS = (7, 15, 30, 60, 90)
DEFAULT_SUMMARY_DAYS = 30
MAX_KG = 100_000
MAX_COST_PER_KG = 1_000_000
MAX_MARGIN = 1_000
DEFAULT_MARGIN = 23.0  # % added to a dish's recipe cost unless the admin sets another
KIND_DISH, KIND_GROCERY = "DISH", "GROCERY"
KINDS = (KIND_DISH, KIND_GROCERY)
KIND_LABELS = {KIND_DISH: "Dishes", KIND_GROCERY: "Grocery and utility items"}
_KEEP = object()  # "leave this field as it is" for update_dish

SCHEMA = """
CREATE TABLE IF NOT EXISTS Franchise (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    ownerName TEXT NOT NULL DEFAULT '',
    companyName TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    gstNumber TEXT NOT NULL DEFAULT '',
    slug TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    createdAt TEXT NOT NULL,
    updatedAt TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS FranchiseDish (
    id TEXT PRIMARY KEY,
    franchiseId TEXT REFERENCES Franchise(id),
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

CREATE TABLE IF NOT EXISTS FranchiseSetting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS FranchiseUser (
    userId TEXT PRIMARY KEY REFERENCES User(id) ON DELETE CASCADE,
    franchiseId TEXT NOT NULL REFERENCES Franchise(id)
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
    franchiseGstNumber TEXT NOT NULL DEFAULT '',
    supplierGstNumber TEXT NOT NULL DEFAULT '',
    shipmentId TEXT REFERENCES FranchiseShipment(id),
    shipmentName TEXT NOT NULL,
    invoiceDate TEXT NOT NULL,
    gstRate REAL NOT NULL DEFAULT 0,
    subtotal REAL NOT NULL DEFAULT 0,
    gstAmount REAL NOT NULL DEFAULT 0,
    total REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'SHIPPED',
    paymentStatus TEXT NOT NULL DEFAULT 'UNPAID',
    paidOn TEXT,
    createdById TEXT REFERENCES User(id),
    createdAt TEXT NOT NULL,
    updatedAt TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS FranchiseInvoice_date_idx ON FranchiseInvoice(invoiceDate);

CREATE TABLE IF NOT EXISTS FranchiseRequest (
    id TEXT PRIMARY KEY,
    requestNumber TEXT NOT NULL UNIQUE,
    franchiseId TEXT NOT NULL REFERENCES Franchise(id),
    franchiseName TEXT NOT NULL,
    shipmentId TEXT NOT NULL REFERENCES FranchiseShipment(id),
    shipmentName TEXT NOT NULL,
    requestDate TEXT NOT NULL,
    gstRate REAL NOT NULL DEFAULT 0,
    subtotal REAL NOT NULL DEFAULT 0,
    gstAmount REAL NOT NULL DEFAULT 0,
    total REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'PENDING',
    requestedById TEXT REFERENCES User(id),
    requestedAt TEXT NOT NULL,
    decidedById TEXT REFERENCES User(id),
    decidedAt TEXT,
    rejectReason TEXT,
    invoiceId TEXT REFERENCES FranchiseInvoice(id)
);
CREATE INDEX IF NOT EXISTS FranchiseRequest_status_idx ON FranchiseRequest(status);

CREATE TABLE IF NOT EXISTS FranchiseRequestLine (
    id TEXT PRIMARY KEY,
    requestId TEXT NOT NULL REFERENCES FranchiseRequest(id) ON DELETE CASCADE,
    dishId TEXT REFERENCES FranchiseDish(id),
    dishName TEXT NOT NULL,
    qtyKg REAL NOT NULL,
    ratePerKg REAL NOT NULL,
    amount REAL NOT NULL,
    sortOrder INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS FranchiseRequestLine_request_idx ON FranchiseRequestLine(requestId);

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

# Columns added after the first release: tables made by an earlier version of
# this file get them added in place.
_ADDED_COLUMNS = (
    ("Franchise", "gstNumber", "TEXT NOT NULL DEFAULT ''"),
    ("Franchise", "slug", "TEXT"),
    ("FranchiseDish", "franchiseId", "TEXT REFERENCES Franchise(id)"),
    ("FranchiseInvoice", "franchiseGstNumber", "TEXT NOT NULL DEFAULT ''"),
    ("FranchiseInvoice", "supplierGstNumber", "TEXT NOT NULL DEFAULT ''"),
    ("FranchiseInvoice", "paymentStatus", "TEXT NOT NULL DEFAULT 'UNPAID'"),
    ("FranchiseInvoice", "paidOn", "TEXT"),
    ("FranchiseInvoice", "deletedAt", "TEXT"),
    ("FranchiseInvoice", "deletedById", "TEXT"),
    ("FranchiseInvoice", "historyOfId", "TEXT"),
    ("FranchiseDish", "kind", "TEXT NOT NULL DEFAULT 'DISH'"),
    ("FranchiseDish", "recipeId", "TEXT"),
    ("FranchiseDish", "marginPct", "REAL NOT NULL DEFAULT 23"),
    ("FranchiseInvoiceLine", "kind", "TEXT NOT NULL DEFAULT 'DISH'"),
    ("FranchiseRequestLine", "kind", "TEXT NOT NULL DEFAULT 'DISH'"),
)


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    for table, column, ddl in _ADDED_COLUMNS:
        if column not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS FranchiseDish_franchise_idx ON FranchiseDish(franchiseId)")
    _backfill_slugs(conn)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS Franchise_slug_idx ON Franchise(slug) WHERE slug IS NOT NULL AND slug != ''")
    _spread_shared_dishes(conn)
    conn.commit()


def _spread_shared_dishes(conn: sqlite3.Connection) -> None:
    """The first release had one dish list for every outlet. Give each outlet
    its own copy of any such shared dish (so nothing it could be sent changes)
    and retire the shared one."""
    shared = conn.execute("SELECT * FROM FranchiseDish WHERE franchiseId IS NULL AND active = 1").fetchall()
    outlets = conn.execute("SELECT id FROM Franchise WHERE active = 1").fetchall()
    if not shared or not outlets:
        return
    now = now_db()
    for dish in shared:
        for outlet in outlets:
            conn.execute(
                "INSERT INTO FranchiseDish (id, franchiseId, name, costPerKg, sortOrder, active, createdAt, updatedAt) "
                "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                (new_id(), outlet["id"], dish["name"], dish["costPerKg"], dish["sortOrder"], now, now),
            )
        conn.execute("UPDATE FranchiseDish SET active = 0, updatedAt = ? WHERE id = ?", (now, dish["id"]))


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


_GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d]$")


def _gstin(value: str | None, label: str) -> str:
    """Blank is fine; otherwise a 15-character GST number (upper-cased)."""
    text = "".join((value or "").split()).upper()
    if text and not _GSTIN_RE.match(text):
        raise ValueError(f"{label} should be 15 characters, like 33ABCDE1234F1Z5.")
    return text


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


def _date(raw: str | None) -> str:
    value = (raw or "").strip() or today_key()
    parts = value.split("-")
    if len(parts) != 3 or not all(p.isdigit() for p in parts) or len(parts[0]) != 4:
        raise ValueError("Enter the date as a valid date.")
    try:
        from datetime import date
        date(int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        raise ValueError("Enter the date as a valid date.") from None
    return value


# --- Business details ---

def get_supplier_gstin(conn: sqlite3.Connection) -> str:
    ensure_schema(conn)
    row = conn.execute("SELECT value FROM FranchiseSetting WHERE key = 'supplierGstNumber'").fetchone()
    return row["value"] if row else ""


def set_supplier_gstin(conn: sqlite3.Connection, value: str | None) -> str:
    ensure_schema(conn)
    gstin = _gstin(value, "Your GST number")
    conn.execute(
        "INSERT INTO FranchiseSetting (key, value) VALUES ('supplierGstNumber', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (gstin,))
    conn.commit()
    return gstin


def get_kitchen_whatsapp(conn: sqlite3.Connection) -> str:
    ensure_schema(conn)
    row = conn.execute("SELECT value FROM FranchiseSetting WHERE key = 'kitchenWhatsapp'").fetchone()
    return row["value"] if row else ""


def set_kitchen_whatsapp(conn: sqlite3.Connection, value: str | None) -> str:
    """The kitchen team's WhatsApp number, digits with country code (a bare 10-digit
    Indian number gets 91 in front). Blank clears it."""
    ensure_schema(conn)
    digits = re.sub(r"[\s+\-()]", "", value or "")
    if digits and not digits.isdigit():
        raise ValueError("Enter the WhatsApp number with digits only, like 919876543210.")
    if len(digits) == 10:
        digits = "91" + digits
    if digits and not 11 <= len(digits) <= 15:
        raise ValueError("Enter the WhatsApp number with its country code, like 919876543210.")
    conn.execute(
        "INSERT INTO FranchiseSetting (key, value) VALUES ('kitchenWhatsapp', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (digits,))
    conn.commit()
    return digits


def _kg_text(kg: float) -> str:
    return f"{kg:.3f}".rstrip("0").rstrip(".")


def indent_message(outlet_name: str, location: str, shipment_name: str, date_key: str,
                   lines: list[tuple], invoice_number: str | None = None) -> str:
    """The indent for the kitchen team: what to prepare and pack -- dishes by the kg, grocery
    and utility items by quantity. No prices -- the kitchen doesn't need them. Each line is
    (name, qty) or (name, qty, kind). (static/js/franchise-transfer.js builds the same text
    from the form before an invoice exists; keep the two in step.)"""
    where = f"{outlet_name} - {location}" if location else outlet_name
    out = [f"*Indent - {shipment_name}*", f"Outlet: {where}", f"Date: {format_date_key(date_key)}"]
    if invoice_number:
        out.append(f"Invoice: {invoice_number}")
    out.append("")
    dishes = [l for l in lines if (l[2] if len(l) > 2 else KIND_DISH) == KIND_DISH]
    grocery = [l for l in lines if len(l) > 2 and l[2] == KIND_GROCERY]
    food = [l for l in dishes if not _is_lunch(l[0])]
    lunch = [l for l in dishes if _is_lunch(l[0])]
    out += [f"{n}. {l[0]} - {_kg_text(l[1])} kg" for n, l in enumerate(food, 1)]
    if lunch:
        out += ([""] if food else []) + ["*Lunch*"]
        out += [f"{n}. {l[0]} - {_kg_text(l[1])} kg" for n, l in enumerate(lunch, len(food) + 1)]
    if dishes:
        out += ["", f"Total: {_kg_text(sum(l[1] for l in dishes))} kg"]
    if grocery:
        out += ["", "*Grocery and utility items*"]
        out += [f"{n}. {l[0]} - {_kg_text(l[1])}" for n, l in enumerate(grocery, 1)]
    return "\n".join(out)


def invoice_indent_message(invoice: dict) -> str:
    return indent_message(invoice["franchiseName"], invoice["location"], invoice["shipmentName"], invoice["invoiceDate"],
                          [(l["dishName"], l["qtyKg"], l.get("kind") or KIND_DISH) for l in invoice["lines"]],
                          invoice["invoiceNumber"])


def whatsapp_url(text: str, number: str | None = None) -> str:
    """A wa.me link that opens WhatsApp with the text ready to send: straight to the
    kitchen team's number when one is set, otherwise WhatsApp asks who to send it to
    (so a group works too)."""
    return f"https://wa.me/{number or ''}?text={quote(text, safe='')}"


# --- Dashboard addresses ---
# Every outlet's dashboard lives at its own address on the site, like
# inventory.mokshamveg.com/tiffinmokshaannanagar: the outlet's name and location with
# only lowercase letters and digits kept. New outlets get one automatically; Admin can
# change it. It must not collide with a page the app already has.

MIN_SLUG, MAX_SLUG = 3, 60

# The first path segment of every page the app serves, so an outlet can never take over
# one of them. (A test walks the app's real routes and fails if one is missing here.)
RESERVED_SLUGS = frozenset({
    "login", "logout", "api", "branding", "static", "webhooks", "manifest", "manifestjson", "sw", "swjs", "wellknown",
    "admin", "dashboard", "tracker", "wastage", "kitchen", "intent", "recipe", "requirements", "inventory",
    "opening", "openingstock", "purchases", "issue", "reports", "export", "franchise", "shipments", "production",
    "favicon", "robots", "files", "uploads",
})


def slugify(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def make_slug(name: str | None, location: str | None) -> str:
    """What a new outlet's address is by default: its name and location run together."""
    return slugify(f"{name or ''} {location or ''}")


def is_reserved_slug(slug: str) -> bool:
    return slug in RESERVED_SLUGS


def _slug_owner(conn, slug: str, exclude_id: str | None = None):
    return conn.execute("SELECT id, name, active FROM Franchise WHERE slug = ? AND id != ?",
                        (slug, exclude_id or "")).fetchone()


def _free_slug(conn, base: str, exclude_id: str | None = None) -> str:
    """The first of base, base2, base3 ... that is long enough, not reserved and unused."""
    base = base or "outlet"
    if len(base) < MIN_SLUG:
        base += "outlet"
    base = base[:MAX_SLUG - 3]
    candidate, n = base, 1
    while is_reserved_slug(candidate) or _slug_owner(conn, candidate, exclude_id):
        n += 1
        candidate = f"{base}{n}"
    return candidate


def _explicit_slug(conn, raw: str, exclude_id: str | None = None) -> str:
    """An address typed in by Admin: tidied up (spaces and dashes dropped) and checked."""
    slug = slugify(raw)
    if not MIN_SLUG <= len(slug) <= MAX_SLUG:
        raise ValueError(f"The dashboard address needs {MIN_SLUG} to {MAX_SLUG} letters or numbers.")
    if is_reserved_slug(slug):
        raise ValueError(f"\"{slug}\" is used by the app itself. Choose another dashboard address.")
    owner = _slug_owner(conn, slug, exclude_id)
    if owner:
        raise ValueError(f"The address \"{slug}\" already belongs to {owner['name']}. Choose another.")
    return slug


def _backfill_slugs(conn: sqlite3.Connection) -> None:
    """Outlets made before addresses existed get theirs from name and location."""
    for row in conn.execute("SELECT id, name, location FROM Franchise WHERE slug IS NULL OR slug = '' ORDER BY createdAt").fetchall():
        conn.execute("UPDATE Franchise SET slug = ? WHERE id = ?",
                     (_free_slug(conn, make_slug(row["name"], row["location"]), row["id"]), row["id"]))


# --- Outlets ---

def list_outlets(conn: sqlite3.Connection) -> list[dict]:
    ensure_schema(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM Franchise WHERE active = 1 ORDER BY name COLLATE NOCASE")]


def get_outlet(conn: sqlite3.Connection, outlet_id: str) -> dict | None:
    ensure_schema(conn)
    row = conn.execute("SELECT * FROM Franchise WHERE id = ? AND active = 1", (outlet_id or "",)).fetchone()
    return dict(row) if row else None


def get_outlet_by_slug(conn: sqlite3.Connection, slug: str) -> dict | None:
    ensure_schema(conn)
    row = conn.execute("SELECT * FROM Franchise WHERE slug = ? AND active = 1", (slug or "",)).fetchone()
    return dict(row) if row else None


def _outlet_fields(name, location, owner_name, company_name, phone, gst_number) -> dict:
    return {
        "name": _text(name, "Outlet name", required=True),
        "location": _text(location, "Location"),
        "ownerName": _text(owner_name, "Owner name"),
        "companyName": _text(company_name, "Company name"),
        "phone": _text(phone, "Phone number", limit=30),
        "gstNumber": _gstin(gst_number, "GST number"),
    }


def create_outlet(conn, name, location, owner_name, company_name, phone, gst_number="", copy_dishes_from=None,
                  slug="") -> str:
    """copy_dishes_from: another outlet whose dishes and costs the new one starts with.
    slug: its dashboard address; left blank it is made from the name and location."""
    ensure_schema(conn)
    f = _outlet_fields(name, location, owner_name, company_name, phone, gst_number)
    address = _explicit_slug(conn, slug) if (slug or "").strip() else _free_slug(conn, make_slug(f["name"], f["location"]))
    if copy_dishes_from and get_outlet(conn, copy_dishes_from) is None:
        raise ValueError("The outlet to copy dishes from no longer exists.")
    outlet_id, now = new_id(), now_db()
    conn.execute(
        "INSERT INTO Franchise (id, name, location, ownerName, companyName, phone, gstNumber, slug, active, createdAt, updatedAt) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (outlet_id, f["name"], f["location"], f["ownerName"], f["companyName"], f["phone"], f["gstNumber"], address, now, now),
    )
    conn.commit()
    if copy_dishes_from:
        copy_dishes(conn, copy_dishes_from, outlet_id)
    return outlet_id


def update_outlet(conn, outlet_id, name, location, owner_name, company_name, phone, gst_number="", slug=None) -> None:
    """slug: a new dashboard address; blank or None keeps the current one (renaming an
    outlet never moves its address, so bookmarks keep working)."""
    ensure_schema(conn)
    outlet = get_outlet(conn, outlet_id)
    if outlet is None:
        raise LookupError(outlet_id)
    f = _outlet_fields(name, location, owner_name, company_name, phone, gst_number)
    address = _explicit_slug(conn, slug, outlet_id) if (slug or "").strip() else outlet["slug"]
    conn.execute(
        "UPDATE Franchise SET name = ?, location = ?, ownerName = ?, companyName = ?, phone = ?, gstNumber = ?, "
        "slug = ?, updatedAt = ? WHERE id = ?",
        (f["name"], f["location"], f["ownerName"], f["companyName"], f["phone"], f["gstNumber"], address, now_db(), outlet_id),
    )
    conn.commit()


def remove_outlet(conn, outlet_id) -> str:
    """Soft-removes (existing invoices keep their snapshot). Returns the name."""
    ensure_schema(conn)
    outlet = get_outlet(conn, outlet_id)
    if outlet is None:
        raise LookupError(outlet_id)
    conn.execute("UPDATE Franchise SET active = 0, updatedAt = ? WHERE id = ?", (now_db(), outlet_id))
    conn.commit()
    return outlet["name"]


# --- Dishes (each outlet has its own list and its own cost) ---

def _kind(value: str | None) -> str:
    kind = (value or KIND_DISH).strip().upper()
    if kind not in KINDS:
        raise ValueError("Choose Dishes or Grocery and utility items.")
    return kind


def _price_dish(dish: dict, costs: dict) -> dict:
    """Adds what a dish costs now. A dish tied to a recipe is priced from the recipe's
    ingredient cost per kg plus its margin %; anything else uses its fixed price.
    rate is None (with a reason in priceProblem) when it can't be priced."""
    dish["recipeName"] = dish["recipeCostPerKg"] = dish["priceProblem"] = None
    dish["recipeMissing"] = []
    if dish.get("kind") == KIND_GROCERY or not dish.get("recipeId"):
        dish["rate"] = dish["costPerKg"]
        return dish
    recipe = costs.get(dish["recipeId"])
    if recipe is None:
        dish["rate"], dish["priceProblem"] = None, "its recipe was deleted"
        return dish
    dish["recipeName"], dish["recipeMissing"] = recipe["name"], recipe["missing"]
    if recipe["costPerKg"] is None:
        dish["rate"], dish["priceProblem"] = None, f"the {recipe['name']} recipe has no batch size"
        return dish
    dish["recipeCostPerKg"] = recipe["costPerKg"]
    margin = dish.get("marginPct")
    dish["rate"] = _money(recipe["costPerKg"] * (1 + (DEFAULT_MARGIN if margin is None else margin) / 100))
    return dish


def list_dishes(conn: sqlite3.Connection, franchise_id: str, kind: str | None = None) -> list[dict]:
    """An outlet's dishes and grocery/utility items (kind limits it to one of them), each with
    its current rate."""
    ensure_schema(conn)
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM FranchiseDish WHERE active = 1 AND franchiseId = ? ORDER BY sortOrder, name COLLATE NOCASE",
        (franchise_id or "",))]
    costs = recipe_costs(conn) if any(r["recipeId"] for r in rows) else {}
    dishes = [_price_dish(r, costs) for r in rows if kind is None or r["kind"] == kind]
    for dish in dishes:
        dish["section"] = section_of(dish)
    return dishes


def _dish_fields(conn, franchise_id, name, cost, exclude_id=None, kind=KIND_DISH, recipe_id=None, margin=None,
                 keep_cost: float | None = None, keep_margin: float = DEFAULT_MARGIN) -> tuple[str, float, str, str | None, float]:
    kind = _kind(kind)
    recipe_id = (recipe_id or "").strip() or None
    if kind == KIND_GROCERY:
        recipe_id, margin = None, None
    recipe = None
    if recipe_id:
        recipe = conn.execute("SELECT id, name FROM Recipe WHERE id = ?", (recipe_id,)).fetchone()
        if recipe is None:
            raise ValueError("Choose a recipe from the list.")
    name = _text(name or (recipe["name"] if recipe else ""), "Dish name", required=True)
    cost_value = _number(cost, "Food cost per kg" if kind == KIND_DISH else "Price", MAX_COST_PER_KG)
    if cost_value is None:
        if recipe is not None:
            cost_value = keep_cost or 0.0  # priced from the recipe; the fixed price is only a reference
        else:
            raise ValueError("Food cost per kg is required." if kind == KIND_DISH else "Price is required.")
    margin_value = _number(margin, "Margin %", MAX_MARGIN)
    if margin_value is None:
        margin_value = keep_margin  # blank: the default for a new dish, the current margin when editing
    clash = conn.execute(
        "SELECT id FROM FranchiseDish WHERE active = 1 AND franchiseId = ? AND lower(name) = lower(?) AND id != ?",
        (franchise_id, name, exclude_id or ""),
    ).fetchone()
    if clash:
        raise ValueError(f"{name} is already in this outlet's list.")
    return name, cost_value, kind, recipe_id, margin_value


def _insert_dish(conn, franchise_id, name, cost_value, kind=KIND_DISH, recipe_id=None, margin=DEFAULT_MARGIN) -> str:
    max_sort = conn.execute("SELECT MAX(sortOrder) FROM FranchiseDish WHERE franchiseId = ?", (franchise_id,)).fetchone()[0]
    dish_id, now = new_id(), now_db()
    conn.execute(
        "INSERT INTO FranchiseDish (id, franchiseId, name, costPerKg, kind, recipeId, marginPct, sortOrder, active, "
        "createdAt, updatedAt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (dish_id, franchise_id, name, cost_value, kind, recipe_id, margin,
         (max_sort if max_sort is not None else -1) + 1, now, now),
    )
    return dish_id


def create_dish(conn, franchise_id, name, cost, kind=KIND_DISH, recipe_id=None, margin=None) -> str:
    ensure_schema(conn)
    if get_outlet(conn, franchise_id) is None:
        raise ValueError("Choose a franchise outlet first.")
    fields = _dish_fields(conn, franchise_id, name, cost, kind=kind, recipe_id=recipe_id, margin=margin)
    dish_id = _insert_dish(conn, franchise_id, *fields)
    conn.commit()
    return dish_id


def _get_dish(conn, dish_id) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM FranchiseDish WHERE id = ? AND active = 1", (dish_id,)).fetchone()
    if row is None:
        raise LookupError(dish_id)
    return row


def update_dish(conn, dish_id, name, cost, kind=_KEEP, recipe_id=_KEEP, margin=_KEEP) -> str:
    """Returns the id of the outlet the dish belongs to. kind, recipe_id and margin left out
    stay as they are."""
    ensure_schema(conn)
    dish = _get_dish(conn, dish_id)
    kind = dish["kind"] if kind is _KEEP else kind
    recipe_id = dish["recipeId"] if recipe_id is _KEEP else recipe_id
    margin = dish["marginPct"] if margin is _KEEP else margin
    name, cost_value, kind, recipe_id, margin_value = _dish_fields(
        conn, dish["franchiseId"], name, cost, exclude_id=dish_id, kind=kind, recipe_id=recipe_id, margin=margin,
        keep_cost=dish["costPerKg"], keep_margin=dish["marginPct"] if dish["marginPct"] is not None else DEFAULT_MARGIN)
    conn.execute(
        "UPDATE FranchiseDish SET name = ?, costPerKg = ?, kind = ?, recipeId = ?, marginPct = ?, updatedAt = ? WHERE id = ?",
        (name, cost_value, kind, recipe_id, margin_value, now_db(), dish_id))
    # Lines already on invoices and requests follow the item's group, so a grocery item is counted
    # by quantity (not as kg) everywhere, including invoices made before it was moved.
    for table in ("FranchiseInvoiceLine", "FranchiseRequestLine"):
        conn.execute(f"UPDATE {table} SET kind = ? WHERE dishId = ? AND kind != ?", (kind, dish_id, kind))
    conn.commit()
    return dish["franchiseId"]


def remove_dish(conn, dish_id) -> tuple[str, str]:
    """Returns (dish name, outlet id)."""
    ensure_schema(conn)
    dish = _get_dish(conn, dish_id)
    conn.execute("UPDATE FranchiseDish SET active = 0, updatedAt = ? WHERE id = ?", (now_db(), dish_id))
    conn.commit()
    return dish["name"], dish["franchiseId"]


def copy_dishes(conn, source_id, target_id) -> int:
    """Adds every dish and grocery item (with its recipe, margin and price) of one outlet to another, skipping names the
    target already has. Returns how many were added."""
    ensure_schema(conn)
    if get_outlet(conn, source_id) is None or get_outlet(conn, target_id) is None:
        raise LookupError(source_id)
    if source_id == target_id:
        raise ValueError("Choose a different outlet to copy from.")
    have = {d["name"].lower() for d in list_dishes(conn, target_id)}
    added = 0
    for dish in list_dishes(conn, source_id):
        if dish["name"].lower() not in have:
            _insert_dish(conn, target_id, dish["name"], dish["costPerKg"], dish["kind"], dish["recipeId"],
                         dish["marginPct"] if dish["marginPct"] is not None else DEFAULT_MARGIN)
            added += 1
    conn.commit()
    return added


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


def _read_quantities(raw: dict[str, str]) -> dict[str, float]:
    """{id: kg-text} -> {id: kg}, dropping blank/zero boxes."""
    out: dict[str, float] = {}
    for key, text in raw.items():
        kg = _number(text, "Quantity", MAX_KG)
        if kg:
            out[key] = kg
    return out


def _days_since(date_key: str) -> int:
    return (parse_date_key(today_key()) - parse_date_key(date_key)).days


def _need_rate(dish: dict) -> None:
    if dish["rate"] is None:
        raise ValueError(f"{dish['name']} has no cost yet ({dish['priceProblem']}). Ask an admin to fix it in Franchise Setup.")


def _price_transfer(conn, franchise_id, shipment_id, invoice_date, gst, quantities: dict[str, str]) -> dict:
    """Checks a transfer (outlet, shipment, date, GST, kg per dish from that outlet's own
    list) and prices it at today's costs. Raises ValueError, fit to show, if anything is wrong."""
    ensure_schema(conn)
    outlet = get_outlet(conn, franchise_id)
    if outlet is None:
        raise ValueError("Choose a franchise outlet.")
    shipment = conn.execute("SELECT * FROM FranchiseShipment WHERE id = ? AND active = 1", (shipment_id,)).fetchone()
    if shipment is None:
        raise ValueError("Choose a shipment.")
    gst_rate = parse_gst(gst)
    date_key = _date(invoice_date)
    kgs = _read_quantities(quantities)
    if not kgs:
        raise ValueError("Enter a quantity for at least one item.")

    dishes = {d["id"]: d for d in list_dishes(conn, outlet["id"])}
    picked = []
    for dish_id, kg in kgs.items():
        dish = dishes.get(dish_id)
        if dish is None:
            raise ValueError("One of the items is not in this outlet's list. Reload the page and try again.")
        _need_rate(dish)
        picked.append((dish, kg))
    picked.sort(key=lambda pair: (pair[0]["kind"] != KIND_DISH, pair[0]["sortOrder"], pair[0]["name"].lower()))

    lines = [{"dishId": dish["id"], "dishName": dish["name"], "kind": dish["kind"], "qtyKg": kg, "ratePerKg": dish["rate"],
              "amount": _money(kg * dish["rate"]), "sortOrder": order} for order, (dish, kg) in enumerate(picked)]
    subtotal, gst_amount, total = _totals([l["amount"] for l in lines], gst_rate)
    return {"outlet": outlet, "shipment": dict(shipment), "gstRate": gst_rate, "date": date_key, "lines": lines,
            "subtotal": subtotal, "gstAmount": gst_amount, "total": total}


def _insert_invoice(conn, user_id, priced: dict) -> str:
    """Writes an invoice (SHIPPED, UNPAID) from a priced transfer; the caller commits."""
    outlet, shipment = priced["outlet"], priced["shipment"]
    invoice_id, now = new_id(), now_db()
    conn.execute(
        "INSERT INTO FranchiseInvoice (id, invoiceNumber, franchiseId, franchiseName, location, ownerName, companyName, "
        "phone, franchiseGstNumber, supplierGstNumber, shipmentId, shipmentName, invoiceDate, gstRate, subtotal, "
        "gstAmount, total, status, paymentStatus, createdById, createdAt, updatedAt) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (invoice_id, _next_invoice_number(conn), outlet["id"], outlet["name"], outlet["location"], outlet["ownerName"],
         outlet["companyName"], outlet["phone"], outlet["gstNumber"], get_supplier_gstin(conn), shipment["id"],
         shipment["name"], priced["date"], priced["gstRate"], priced["subtotal"], priced["gstAmount"], priced["total"],
         STATUS_SHIPPED, UNPAID, user_id, now, now),
    )
    for line in priced["lines"]:
        conn.execute(
            "INSERT INTO FranchiseInvoiceLine (id, invoiceId, dishId, dishName, kind, qtyKg, ratePerKg, amount, sortOrder) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id(), invoice_id, line["dishId"], line["dishName"], line.get("kind") or KIND_DISH, line["qtyKg"],
             line["ratePerKg"], line["amount"], line["sortOrder"]),
        )
    return invoice_id


def create_invoice(conn, user_id, franchise_id, shipment_id, invoice_date, gst, quantities: dict[str, str]) -> str:
    """Admin's direct transfer: prices it and generates the invoice (status SHIPPED, payment
    UNPAID) at once. Returns the new invoice id."""
    priced = _price_transfer(conn, franchise_id, shipment_id, invoice_date, gst, quantities)
    invoice_id = _insert_invoice(conn, user_id, priced)
    conn.commit()
    return invoice_id


# --- Transfer requests (a Manager asks, an Admin approves) ---

def _next_request_number(conn) -> str:
    highest = 0
    for row in conn.execute("SELECT requestNumber FROM FranchiseRequest WHERE requestNumber LIKE 'REQ-%'"):
        tail = row["requestNumber"][4:]
        if tail.isdigit():
            highest = max(highest, int(tail))
    return f"REQ-{highest + 1:04d}"


def create_request(conn, user_id, franchise_id, shipment_id, request_date, gst, quantities: dict[str, str]) -> str:
    """Saves a transfer for approval, priced as it is now; no invoice exists until an Admin
    approves it. Returns the request id."""
    priced = _price_transfer(conn, franchise_id, shipment_id, request_date, gst, quantities)
    request_id = new_id()
    conn.execute(
        "INSERT INTO FranchiseRequest (id, requestNumber, franchiseId, franchiseName, shipmentId, shipmentName, requestDate, "
        "gstRate, subtotal, gstAmount, total, status, requestedById, requestedAt) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (request_id, _next_request_number(conn), priced["outlet"]["id"], priced["outlet"]["name"],
         priced["shipment"]["id"], priced["shipment"]["name"], priced["date"], priced["gstRate"], priced["subtotal"],
         priced["gstAmount"], priced["total"], REQ_PENDING, user_id, now_db()),
    )
    for line in priced["lines"]:
        conn.execute(
            "INSERT INTO FranchiseRequestLine (id, requestId, dishId, dishName, kind, qtyKg, ratePerKg, amount, sortOrder) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id(), request_id, line["dishId"], line["dishName"], line.get("kind") or KIND_DISH, line["qtyKg"],
             line["ratePerKg"], line["amount"], line["sortOrder"]),
        )
    conn.commit()
    return request_id


_REQUEST_SELECT = ("SELECT r.*, u.name AS requestedByName, d.name AS decidedByName, i.invoiceNumber AS invoiceNumber "
                   "FROM FranchiseRequest r LEFT JOIN User u ON u.id = r.requestedById "
                   "LEFT JOIN User d ON d.id = r.decidedById LEFT JOIN FranchiseInvoice i ON i.id = r.invoiceId ")


def _with_lines(conn, requests: list[dict]) -> list[dict]:
    for r in requests:
        r["lines"] = [dict(l) for l in conn.execute(
            "SELECT * FROM FranchiseRequestLine WHERE requestId = ? ORDER BY sortOrder", (r["id"],))]
        r["kg"] = round(sum(l["qtyKg"] for l in r["lines"] if l.get("kind", KIND_DISH) == KIND_DISH), 3)
        r["sections"] = invoice_sections(r["lines"])
    return requests


def get_request(conn, request_id) -> dict | None:
    ensure_schema(conn)
    row = conn.execute(_REQUEST_SELECT + "WHERE r.id = ?", (request_id,)).fetchone()
    return _with_lines(conn, [dict(row)])[0] if row else None


def list_requests(conn, status: str | None = None, user_id: str | None = None, exclude_pending: bool = False,
                  limit: int = 50) -> list[dict]:
    """Newest first. status filters to one status; user_id to the requests one person made;
    exclude_pending gives only the ones already decided or cancelled."""
    ensure_schema(conn)
    where, params = [], []
    if status:
        where.append("r.status = ?")
        params.append(status)
    if exclude_pending:
        where.append("r.status != 'PENDING'")
    if user_id:
        where.append("r.requestedById = ?")
        params.append(user_id)
    rows = conn.execute(_REQUEST_SELECT + ("WHERE " + " AND ".join(where) + " " if where else "")
                        + "ORDER BY r.requestedAt DESC, r.requestNumber DESC LIMIT ?", (*params, limit)).fetchall()
    return _with_lines(conn, [dict(r) for r in rows])


def pending_request_count(conn) -> int:
    ensure_schema(conn)
    return conn.execute("SELECT COUNT(*) c FROM FranchiseRequest WHERE status = 'PENDING'").fetchone()["c"]


def _pending(conn, request_id) -> dict:
    request = get_request(conn, request_id)
    if request is None:
        raise LookupError(request_id)
    if request["status"] != REQ_PENDING:
        raise ValueError(f"{request['requestNumber']} has already been {request['status'].lower()}.")
    return request


def approve_request(conn, request_id, admin_id) -> str:
    """Generates the invoice from exactly what was requested (same kg, same rates and GST),
    marks the request approved and returns the new invoice id."""
    request = _pending(conn, request_id)
    outlet = get_outlet(conn, request["franchiseId"])
    if outlet is None:
        raise ValueError(f"{request['franchiseName']} has been removed, so this can't be approved. Reject it instead.")
    shipment = conn.execute("SELECT * FROM FranchiseShipment WHERE id = ?", (request["shipmentId"],)).fetchone()
    priced = {"outlet": outlet, "shipment": dict(shipment), "gstRate": parse_gst(request["gstRate"]),
              "date": request["requestDate"], "lines": request["lines"], "subtotal": request["subtotal"],
              "gstAmount": request["gstAmount"], "total": request["total"]}
    invoice_id = _insert_invoice(conn, admin_id, priced)
    conn.execute("UPDATE FranchiseRequest SET status = ?, decidedById = ?, decidedAt = ?, invoiceId = ? WHERE id = ?",
                 (REQ_APPROVED, admin_id, now_db(), invoice_id, request_id))
    conn.commit()
    return invoice_id


def reject_request(conn, request_id, admin_id, reason: str | None) -> dict:
    request = _pending(conn, request_id)
    reason = _text(reason, "The reason", required=True, limit=300)
    conn.execute("UPDATE FranchiseRequest SET status = ?, decidedById = ?, decidedAt = ?, rejectReason = ? WHERE id = ?",
                 (REQ_REJECTED, admin_id, now_db(), reason, request_id))
    conn.commit()
    return request


def cancel_request(conn, request_id, user_id, is_admin: bool = False) -> dict:
    """Withdraws a pending request: its own maker may, and Admin may any."""
    request = _pending(conn, request_id)
    if not is_admin and request["requestedById"] != user_id:
        raise PermissionError(request_id)
    conn.execute("UPDATE FranchiseRequest SET status = ?, decidedById = ?, decidedAt = ? WHERE id = ?",
                 (REQ_CANCELLED, user_id, now_db(), request_id))
    conn.commit()
    return request


def _with_age(invoice: dict) -> dict:
    invoice["daysUnpaid"] = _days_since(invoice["invoiceDate"]) if invoice["paymentStatus"] == UNPAID else None
    return invoice


def _apply_dish_kinds(conn, lines: list[dict]) -> list[dict]:
    """A line saved before its item was moved to "Grocery and utility items" still says DISH;
    the item's own type decides, so old invoices list it with the groceries too."""
    grocery = {r["id"] for r in conn.execute("SELECT id FROM FranchiseDish WHERE kind = ?", (KIND_GROCERY,))}
    for line in lines:
        if line["dishId"] in grocery:
            line["kind"] = KIND_GROCERY
        line["section"] = section_of(line)
    return lines


# Dishes billed under their own "Lunch" heading, matched by name whatever the capitals or spacing.
LUNCH_DISHES = {"bisi bele bath", "veg biriyani", "curd rice", "variety rice of the day", "poriyal", "kurma"}
FOOD_SECTIONS = ("Food", "Lunch")
GROCERY_SECTION = "Utility and groceries"


SECTION_TITLES = (*FOOD_SECTIONS, GROCERY_SECTION)


def _is_lunch(name) -> bool:
    return " ".join((name or "").split()).lower() in LUNCH_DISHES


def section_of(line: dict) -> str:
    """Which part an invoice line or an outlet's dish belongs to: Food, Lunch, or utility and groceries."""
    if (line.get("kind") or KIND_DISH) == KIND_GROCERY:
        return GROCERY_SECTION
    return "Lunch" if _is_lunch(line.get("dishName") or line.get("name")) else "Food"


def invoice_sections(lines: list[dict]) -> list[dict]:
    """An invoice's lines in the parts it is printed with: food, then lunch, then utility and
    groceries, each with its own subtotal. A part with no lines is left out."""
    sections = []
    for title in SECTION_TITLES:
        part = [l for l in lines if section_of(l) == title]
        if part:
            sections.append({"title": title, "lines": part, "subtotal": _money(sum(l["amount"] for l in part))})
    return sections


def get_invoice(conn, invoice_id) -> dict | None:
    ensure_schema(conn)
    row = conn.execute("SELECT * FROM FranchiseInvoice WHERE id = ?", (invoice_id,)).fetchone()
    if row is None:
        return None
    invoice = _with_age(dict(row))
    invoice["lines"] = _apply_dish_kinds(conn, [dict(r) for r in conn.execute(
        "SELECT * FROM FranchiseInvoiceLine WHERE invoiceId = ? ORDER BY sortOrder, dishName COLLATE NOCASE", (invoice_id,))])
    invoice["sections"] = invoice_sections(invoice["lines"])
    return invoice


def _window_start(days: int | None) -> str | None:
    return shift_date_key(today_key(), -days) if days else None


def list_invoices(conn, limit: int = 50, days: int | None = None, payment: str | None = None,
                  date_from: str | None = None, date_to: str | None = None, franchise_id: str | None = None) -> list[dict]:
    """Newest first. days limits to invoices dated within that many days (or date_from/date_to,
    inclusive, which take its place); franchise_id to one outlet; payment is 'UNPAID' or 'PAID'
    to filter by payment status."""
    ensure_schema(conn)
    where, params = ["i." + _LIVE], []
    if date_from or date_to:
        if date_from:
            where.append("i.invoiceDate >= ?")
            params.append(_date(date_from))
        if date_to:
            where.append("i.invoiceDate <= ?")
            params.append(_date(date_to))
    else:
        start = _window_start(days)
        if start:
            where.append("i.invoiceDate >= ?")
            params.append(start)
    if franchise_id:
        where.append("i.franchiseId = ?")
        params.append(franchise_id)
    if payment in (UNPAID, PAID):
        where.append("i.paymentStatus = ?")
        params.append(payment)
    sql = ("SELECT i.*, (SELECT COUNT(*) FROM FranchiseInvoiceLine l WHERE l.invoiceId = i.id) AS lineCount "
           "FROM FranchiseInvoice i WHERE " + " AND ".join(where) +
           " ORDER BY i.invoiceDate DESC, i.invoiceNumber DESC LIMIT ?")
    return [_with_age(dict(r)) for r in conn.execute(sql, (*params, limit))]


def _history_number(conn, number: str) -> str:
    base = f"{number}_history"
    candidate, n = base, 1
    while conn.execute("SELECT 1 FROM FranchiseInvoice WHERE invoiceNumber = ?", (candidate,)).fetchone():
        n += 1
        candidate = f"{base}{n}"
    return candidate


def _snapshot_history(conn, invoice: dict) -> str | None:
    """Saves a copy of an invoice exactly as it is (same items, rates, totals, payment) named
    <number>_history, status HISTORY. One copy per invoice; returns its id, or None if it
    already has one. The caller commits."""
    if conn.execute("SELECT 1 FROM FranchiseInvoice WHERE historyOfId = ?", (invoice["id"],)).fetchone():
        return None
    columns = [r[1] for r in conn.execute("PRAGMA table_info(FranchiseInvoice)")]
    row = {c: invoice.get(c) for c in columns}
    new_id_, now = new_id(), now_db()
    row.update(id=new_id_, invoiceNumber=_history_number(conn, invoice["invoiceNumber"]), status=STATUS_HISTORY,
               historyOfId=invoice["id"], deletedAt=None, deletedById=None, updatedAt=now)
    conn.execute(f"INSERT INTO FranchiseInvoice ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                 [row[c] for c in columns])
    for line in invoice["lines"]:
        conn.execute(
            "INSERT INTO FranchiseInvoiceLine (id, invoiceId, dishId, dishName, kind, qtyKg, ratePerKg, amount, sortOrder) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id(), new_id_, line["dishId"], line["dishName"], line.get("kind") or KIND_DISH, line["qtyKg"],
             line["ratePerKg"], line["amount"], line["sortOrder"]))
    return new_id_


def list_history_invoices(conn, limit: int = 200) -> list[dict]:
    """The saved pre-re-pricing copies (INV-0001_history ...), oldest invoice first."""
    ensure_schema(conn)
    return [dict(r) for r in conn.execute(
        "SELECT i.*, o.invoiceNumber AS originalNumber, "
        "(SELECT COUNT(*) FROM FranchiseInvoiceLine l WHERE l.invoiceId = i.id) AS lineCount "
        "FROM FranchiseInvoice i LEFT JOIN FranchiseInvoice o ON o.id = i.historyOfId "
        "WHERE i.status = 'HISTORY' ORDER BY i.invoiceDate, i.invoiceNumber LIMIT ?", (limit,))]


def _reprice_plan(conn, date_from: str | None = None, date_to: str | None = None,
                  shipment_id: str | None = None, invoice_ids: list[str] | None = None,
                  margin: float | None = None) -> list[dict]:
    """For every invoice that is not deleted: what each line would cost at today's price (recipe
    cost + margin for dishes, the set price for grocery and utility items), and the new totals.
    A line whose item has been removed or can't be priced keeps its old rate. The invoices can be
    narrowed to a date range (inclusive), one shipment, or an explicit list of ids. margin (a %) prices
    every recipe-based dish at that margin instead of the dish's own margin."""
    ensure_schema(conn)
    rates: dict[str, dict] = {}
    plan = []
    where, params = [_LIVE], []
    if date_from:
        where.append("invoiceDate >= ?")
        params.append(_date(date_from))
    if date_to:
        where.append("invoiceDate <= ?")
        params.append(_date(date_to))
    if shipment_id:
        where.append("shipmentId = ?")
        params.append(shipment_id)
    if invoice_ids is not None:
        where.append("id IN (" + ",".join("?" * len(invoice_ids)) + ")" if invoice_ids else "0")
        params += list(invoice_ids)
    for inv_row in conn.execute("SELECT id FROM FranchiseInvoice WHERE " + " AND ".join(where) + " "
                                "ORDER BY invoiceDate, invoiceNumber", params):
        inv = get_invoice(conn, inv_row["id"])
        if inv["franchiseId"] not in rates:
            rates[inv["franchiseId"]] = {d["id"]: d for d in list_dishes(conn, inv["franchiseId"] or "")}
        outlet_rates = rates[inv["franchiseId"]]
        lines, kept_old = [], []
        for line in inv["lines"]:
            dish = outlet_rates.get(line["dishId"])
            rate = dish["rate"] if dish and dish["rate"] is not None else None
            if margin is not None and dish and dish["kind"] == KIND_DISH and dish.get("recipeCostPerKg") is not None:
                rate = _money(dish["recipeCostPerKg"] * (1 + margin / 100))
            if rate is None:
                rate = line["ratePerKg"]
                kept_old.append(line["dishName"])
            lines.append({**line, "newRate": rate, "newAmount": _money(line["qtyKg"] * rate)})
        subtotal, gst_amount, total = _totals([l["newAmount"] for l in lines], parse_gst(inv["gstRate"]))
        plan.append({"invoice": inv, "lines": lines, "keptOldRate": kept_old, "newSubtotal": subtotal,
                     "newGstAmount": gst_amount, "newTotal": total, "oldTotal": inv["total"],
                     "difference": _money(total - inv["total"]),
                     "changed": any(l["newRate"] != l["ratePerKg"] for l in lines)})
    return plan


def reprice_preview(conn, date_from: str | None = None, date_to: str | None = None,
                    shipment_id: str | None = None, margin: float | None = None) -> dict:
    """What re-pricing the invoices in scope (all, or a date range / one shipment) at today's prices
    would do, without doing it."""
    plan = _reprice_plan(conn, date_from, date_to, shipment_id, margin=margin)
    changed = [p for p in plan if p["changed"]]
    saved = {r[0] for r in conn.execute("SELECT historyOfId FROM FranchiseInvoice WHERE historyOfId IS NOT NULL")}
    return {"invoices": changed, "unchangedCount": len(plan) - len(changed),
            "historyToSave": sum(1 for p in plan if p["invoice"]["id"] not in saved),
            "oldTotal": _money(sum(p["oldTotal"] for p in changed)),
            "newTotal": _money(sum(p["newTotal"] for p in changed))}


def parse_margin(raw: str | float | None) -> float | None:
    """The 'margin % to use' box: None when blank, else a number from 0 up to MAX_MARGIN."""
    return _number(raw, "Margin %", MAX_MARGIN)


def reprice_invoices(conn, invoice_ids: list[str] | None = None, margin: float | None = None) -> dict:
    """Re-prices invoices (paid ones too) at today's prices: every one, or only invoice_ids.
    Quantities, dates, GST rate and payment status stay as they are. Returns how many invoices
    changed and the total before and after."""
    everything = _reprice_plan(conn, invoice_ids=invoice_ids, margin=margin)
    plan = [p for p in everything if p["changed"]]
    now = now_db()
    try:
        history = 0
        for p in everything:  # every invoice is saved as <number>_history before anything changes
            history += 1 if _snapshot_history(conn, p["invoice"]) else 0
        for p in plan:
            for line in p["lines"]:
                conn.execute("UPDATE FranchiseInvoiceLine SET ratePerKg = ?, amount = ? WHERE id = ?",
                             (line["newRate"], line["newAmount"], line["id"]))
            conn.execute("UPDATE FranchiseInvoice SET subtotal = ?, gstAmount = ?, total = ?, updatedAt = ? WHERE id = ?",
                         (p["newSubtotal"], p["newGstAmount"], p["newTotal"], now, p["invoice"]["id"]))
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    return {"count": len(plan), "history": history, "oldTotal": _money(sum(p["oldTotal"] for p in plan)),
            "newTotal": _money(sum(p["newTotal"] for p in plan))}


MAX_EXPORT = 500


def invoices_for_export(conn, ids: list[str] | None = None, **filters) -> list[dict]:
    """Full invoices (with their items), oldest first, for a download: the ids picked on the
    page, or every invoice matching the list filters (days / date_from / date_to / franchise_id /
    payment). Deleted invoices are never included."""
    ensure_schema(conn)
    if ids:
        found = [get_invoice(conn, i) for i in dict.fromkeys(ids)]
        invoices = [inv for inv in found if inv and inv["status"] != STATUS_DELETED]
    else:
        invoices = [get_invoice(conn, row["id"]) for row in list_invoices(conn, limit=MAX_EXPORT, **filters)]
    if len(invoices) > MAX_EXPORT:
        raise ValueError(f"Choose at most {MAX_EXPORT} invoices at a time.")
    invoices.sort(key=lambda inv: (inv["invoiceDate"], inv["invoiceNumber"]))
    return invoices


def payment_summary(conn, days: int | None = DEFAULT_SUMMARY_DAYS) -> dict:
    """How many of the invoices dated in the last `days` days are still unpaid
    (days=None: all time), what is owed, and how long the oldest has waited."""
    ensure_schema(conn)
    start = _window_start(days)
    rows = conn.execute(
        "SELECT paymentStatus, total, invoiceDate FROM FranchiseInvoice WHERE " + _LIVE
        + (" AND invoiceDate >= ?" if start else ""),
        (start,) if start else (),
    ).fetchall()
    unpaid = [r for r in rows if r["paymentStatus"] == UNPAID]
    return {
        "days": days, "total": len(rows), "unpaid": len(unpaid), "paid": len(rows) - len(unpaid),
        "unpaidAmount": _money(sum(r["total"] for r in unpaid)),
        "oldestUnpaidDays": max((_days_since(r["invoiceDate"]) for r in unpaid), default=None),
    }


def _refuse_if_history(invoice: dict) -> None:
    if invoice["status"] == STATUS_HISTORY:
        raise ValueError(f"{invoice['invoiceNumber']} is a history copy, so it has no payment status. "
                         f"Mark the live invoice paid or unpaid instead.")


def _refuse_if_deleted(invoice: dict) -> None:
    if invoice["status"] == STATUS_DELETED:
        raise ValueError(f"Invoice {invoice['invoiceNumber']} was deleted. Restore it first.")


def delete_invoice(conn, invoice_id, user_id: str | None = None) -> dict:
    """Takes an invoice out of every list, total and dashboard. The record is kept (and
    its number stays used, so numbers are never reused) and can be restored. A paid
    invoice must be marked unpaid first."""
    ensure_schema(conn)
    invoice = get_invoice(conn, invoice_id)
    if invoice is None:
        raise LookupError(invoice_id)
    _refuse_if_deleted(invoice)
    if invoice["paymentStatus"] == PAID:
        raise ValueError("This invoice is marked paid. Mark it unpaid first if it really has to be deleted.")
    conn.execute("UPDATE FranchiseInvoice SET status = ?, deletedAt = ?, deletedById = ?, updatedAt = ? WHERE id = ?",
                 (STATUS_DELETED, now_db(), user_id, now_db(), invoice_id))
    conn.commit()
    return invoice


def restore_invoice(conn, invoice_id) -> dict:
    ensure_schema(conn)
    invoice = get_invoice(conn, invoice_id)
    if invoice is None:
        raise LookupError(invoice_id)
    if invoice["status"] != STATUS_DELETED:
        raise ValueError(f"Invoice {invoice['invoiceNumber']} is not deleted.")
    conn.execute("UPDATE FranchiseInvoice SET status = ?, deletedAt = NULL, deletedById = NULL, updatedAt = ? WHERE id = ?",
                 (STATUS_HISTORY if invoice.get("historyOfId") else STATUS_SHIPPED, now_db(), invoice_id))
    conn.commit()
    return invoice


def list_deleted_invoices(conn, limit: int = 50) -> list[dict]:
    ensure_schema(conn)
    return [_with_age(dict(r)) for r in conn.execute(
        "SELECT i.*, (SELECT COUNT(*) FROM FranchiseInvoiceLine l WHERE l.invoiceId = i.id) AS lineCount "
        "FROM FranchiseInvoice i WHERE i.status = 'DELETED' ORDER BY i.deletedAt DESC LIMIT ?", (limit,))]


def mark_paid(conn, invoice_id, paid_on: str | None = None) -> dict:
    ensure_schema(conn)
    invoice = get_invoice(conn, invoice_id)
    if invoice is None:
        raise LookupError(invoice_id)
    _refuse_if_deleted(invoice)
    _refuse_if_history(invoice)
    conn.execute("UPDATE FranchiseInvoice SET paymentStatus = ?, paidOn = ?, updatedAt = ? WHERE id = ?",
                 (PAID, _date(paid_on), now_db(), invoice_id))
    conn.commit()
    return invoice


def mark_unpaid(conn, invoice_id) -> dict:
    ensure_schema(conn)
    invoice = get_invoice(conn, invoice_id)
    if invoice is None:
        raise LookupError(invoice_id)
    _refuse_if_deleted(invoice)
    _refuse_if_history(invoice)
    conn.execute("UPDATE FranchiseInvoice SET paymentStatus = ?, paidOn = NULL, updatedAt = ? WHERE id = ?",
                 (UNPAID, now_db(), invoice_id))
    conn.commit()
    return invoice


def update_invoice(conn, invoice_id, gst, removed_line_ids: set[str], added_kgs: dict[str, str],
                   invoice_date: str | None = None, changed_kgs: dict[str, str] | None = None) -> None:
    """Changes quantities of lines already on the invoice (changed_kgs: {lineId: kg-text},
    a blank box keeps the current one), takes items off (removed_line_ids), adds dishes from the outlet's list at
    today's cost (added_kgs: {dishId: kg-text}), sets GST and, if given, the invoice
    date (blank keeps the current one). Lines already on the invoice keep their
    rate. Applies nothing unless the whole edit is valid and leaves at least one item;
    a paid invoice must be marked unpaid first."""
    invoice = get_invoice(conn, invoice_id)
    if invoice is None:
        raise LookupError(invoice_id)
    _refuse_if_deleted(invoice)
    if invoice["paymentStatus"] == PAID and invoice["status"] != STATUS_HISTORY:
        raise ValueError("This invoice is marked paid. Mark it unpaid first if it needs changing.")
    gst_rate = parse_gst(gst)
    date_key = _date(invoice_date) if (invoice_date or "").strip() else invoice["invoiceDate"]

    kept = [line for line in invoice["lines"] if line["id"] not in removed_line_ids]
    for line in kept:
        text = str((changed_kgs or {}).get(line["id"], "")).strip()
        if not text:
            continue
        kg = _number(text, f"Quantity of {line['dishName']}", MAX_KG)
        if not kg:
            raise ValueError(f"Quantity of {line['dishName']} must be more than 0. To take it off, tick Remove.")
        line["qtyKg"] = kg
    added = _read_quantities(added_kgs)
    dishes = {d["id"]: d for d in list_dishes(conn, invoice["franchiseId"])}
    on_invoice = {line["dishId"] for line in kept}
    new_lines = []
    for dish_id, kg in added.items():
        dish = dishes.get(dish_id)
        if dish is None:
            raise ValueError("One of the items is not in this outlet's list. Reload the page and try again.")
        _need_rate(dish)
        if dish_id in on_invoice:
            raise ValueError(f"{dish['name']} is already on this invoice.")
        new_lines.append((dish, kg))
    if not kept and not new_lines:
        raise ValueError("An invoice needs at least one item.")

    rows = [(line["dishId"], line["dishName"], line.get("kind") or KIND_DISH, line["qtyKg"], line["ratePerKg"]) for line in kept]
    rows += [(dish["id"], dish["name"], dish["kind"], kg, dish["rate"]) for dish, kg in new_lines]
    rows.sort(key=lambda r: r[2] != KIND_DISH)  # dishes first, then grocery and utility items (order otherwise kept)
    amounts = [_money(kg * rate) for _, _, _, kg, rate in rows]
    subtotal, gst_amount, total = _totals(amounts, gst_rate)

    conn.execute("DELETE FROM FranchiseInvoiceLine WHERE invoiceId = ?", (invoice_id,))
    for order, ((dish_id, name, kind, kg, rate), amount) in enumerate(zip(rows, amounts)):
        conn.execute(
            "INSERT INTO FranchiseInvoiceLine (id, invoiceId, dishId, dishName, kind, qtyKg, ratePerKg, amount, sortOrder) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id(), invoice_id, dish_id, name, kind, kg, rate, amount, order),
        )
    conn.execute(
        "UPDATE FranchiseInvoice SET invoiceDate = ?, gstRate = ?, subtotal = ?, gstAmount = ?, total = ?, updatedAt = ? "
        "WHERE id = ?",
        (date_key, gst_rate, subtotal, gst_amount, total, now_db(), invoice_id),
    )
    conn.commit()


# --- Franchisee logins ---

def link_user_to_outlet(conn, user_id: str, franchise_id: str) -> None:
    ensure_schema(conn)
    conn.execute(
        "INSERT INTO FranchiseUser (userId, franchiseId) VALUES (?, ?) "
        "ON CONFLICT(userId) DO UPDATE SET franchiseId = excluded.franchiseId", (user_id, franchise_id))
    conn.commit()


def user_outlet_id(conn, user_id: str) -> str | None:
    ensure_schema(conn)
    row = conn.execute("SELECT franchiseId FROM FranchiseUser WHERE userId = ?", (user_id,)).fetchone()
    return row["franchiseId"] if row else None


def user_outlet(conn, user_id: str) -> dict | None:
    """The (active) outlet a franchisee login belongs to."""
    outlet_id = user_outlet_id(conn, user_id)
    return get_outlet(conn, outlet_id) if outlet_id else None


# --- Shipments dashboard ---

MAX_RANGE_DAYS = 366


def parse_range(date_from: str | None, date_to: str | None, default_days: int = 7) -> tuple[str, str]:
    """(from, to) as 'YYYY-MM-DD'. Blank or invalid dates fall back to the last
    `default_days` days ending today; a reversed pair is put the right way round and
    a range longer than a year is cut to its most recent year."""
    today = today_key()

    def valid(raw):
        try:
            return _date(raw) if (raw or "").strip() else None
        except ValueError:
            return None

    end = valid(date_to) or today
    start = valid(date_from) or shift_date_key(end, -(default_days - 1))
    if start > end:
        start, end = end, start
    if (parse_date_key(end) - parse_date_key(start)).days >= MAX_RANGE_DAYS:
        start = shift_date_key(end, -(MAX_RANGE_DAYS - 1))
    return start, end


def item_key(name) -> str:
    """Item names compared without caring about capitals or extra spaces."""
    return " ".join((name or "").split()).lower()


def item_choices(conn, franchise_id: str | None) -> list[tuple[str, list[str]]]:
    """The item names one outlet (None: every outlet) can be filtered by, under Food, Lunch and
    Utility and groceries: what it is supplied with now, plus anything on its past invoices."""
    ensure_schema(conn)
    outlet_ids = [franchise_id] if franchise_id else [o["id"] for o in list_outlets(conn)]
    found: dict[str, tuple[str, str]] = {}
    for outlet_id in outlet_ids:
        for dish in list_dishes(conn, outlet_id):
            found.setdefault(item_key(dish["name"]), (dish["section"], dish["name"]))
    sql = ("SELECT DISTINCT l.dishId, l.dishName, l.kind FROM FranchiseInvoiceLine l "
           "JOIN FranchiseInvoice i ON i.id = l.invoiceId WHERE i." + _LIVE)
    params = []
    if franchise_id:
        sql += " AND i.franchiseId = ?"
        params.append(franchise_id)
    for line in _apply_dish_kinds(conn, [dict(r) for r in conn.execute(sql, params)]):
        found.setdefault(item_key(line["dishName"]), (line["section"], line["dishName"]))
    grouped = [(title, sorted((name for section, name in found.values() if section == title), key=str.lower))
               for title in SECTION_TITLES]
    return [(title, names) for title, names in grouped if names]


def shipment_days(conn, franchise_id: str | None, date_from: str, date_to: str, only_items: set[str] | None = None) -> dict:
    """What was sent, day by day, between two dates (inclusive): for each day its
    shipments (invoices) with their items, rate and amount, and what the day cost.
    franchise_id limits it to one outlet; None means every outlet. Spend is the
    invoice total, GST included.

    only_items (item_key names) limits the amounts to those items: each invoice's "lines",
    subtotal, GST and total cover just them, and an invoice with none is left out. The
    invoice as saved stays available as allLines and fullSubtotal, fullGstAmount and
    fullTotal. otherQty is the quantity of grocery and utility items among them, which
    kg (dishes only) doesn't count. Nothing saved is changed."""
    ensure_schema(conn)
    where, params = ["invoiceDate >= ?", "invoiceDate <= ?", _LIVE], [date_from, date_to]
    if franchise_id:
        where.append("franchiseId = ?")
        params.append(franchise_id)
    invoices = [_with_age(dict(r)) for r in conn.execute(
        "SELECT i.*, f.slug AS franchiseSlug FROM FranchiseInvoice i LEFT JOIN Franchise f ON f.id = i.franchiseId WHERE "
        + " AND ".join("i." + w for w in where) + " ORDER BY i.invoiceDate DESC, i.createdAt, i.invoiceNumber", params)]
    lines: dict[str, list[dict]] = {}
    if invoices:
        marks = ",".join("?" * len(invoices))
        for row in conn.execute(
                f"SELECT * FROM FranchiseInvoiceLine WHERE invoiceId IN ({marks}) ORDER BY sortOrder, dishName COLLATE NOCASE",
                [i["id"] for i in invoices]):
            lines.setdefault(row["invoiceId"], []).append(dict(row))
        for invoice_lines in lines.values():
            _apply_dish_kinds(conn, invoice_lines)

    if only_items:
        for inv in invoices:
            inv["allLines"] = lines.get(inv["id"], [])
            inv["fullSubtotal"], inv["fullGstAmount"], inv["fullTotal"] = inv["subtotal"], inv["gstAmount"], inv["total"]
            lines[inv["id"]] = [l for l in inv["allLines"] if item_key(l["dishName"]) in only_items]
            inv["otherQty"] = round(sum(l["qtyKg"] for l in lines[inv["id"]] if l.get("kind", KIND_DISH) != KIND_DISH), 3)
            inv["subtotal"] = _money(sum(l["amount"] for l in lines[inv["id"]]))
            inv["gstAmount"] = _money(inv["subtotal"] * inv["gstRate"] / 100)
            inv["total"] = _money(inv["subtotal"] + inv["gstAmount"])
        invoices = [inv for inv in invoices if lines[inv["id"]]]

    days: dict[str, dict] = {}
    for inv in invoices:
        inv["lines"] = lines.get(inv["id"], [])
        inv["kg"] = round(sum(l["qtyKg"] for l in inv["lines"] if l.get("kind", KIND_DISH) == KIND_DISH), 3)
        day = days.setdefault(inv["invoiceDate"], {"date": inv["invoiceDate"], "invoices": [], "kg": 0.0,
                                                    "subtotal": 0.0, "gstAmount": 0.0, "total": 0.0, "otherQty": 0.0})
        day["invoices"].append(inv)
        day["kg"] += inv["kg"]
        day["subtotal"] += inv["subtotal"]
        day["gstAmount"] += inv["gstAmount"]
        day["total"] += inv["total"]
        day["otherQty"] = round(day["otherQty"] + inv.get("otherQty", 0.0), 3)
    for day in days.values():
        for key in ("kg", "subtotal", "gstAmount", "total"):
            day[key] = _money(day[key]) if key != "kg" else round(day[key], 3)

    unpaid = [i for i in invoices if i["paymentStatus"] == UNPAID]
    return {
        "from": date_from, "to": date_to, "days": list(days.values()),
        "invoiceCount": len(invoices), "dayCount": len(days),
        "kg": round(sum(i["kg"] for i in invoices), 3),
        "otherQty": round(sum(i.get("otherQty", 0.0) for i in invoices), 3),
        "subtotal": _money(sum(i["subtotal"] for i in invoices)),
        "gstAmount": _money(sum(i["gstAmount"] for i in invoices)),
        "total": _money(sum(i["total"] for i in invoices)),
        "unpaidCount": len(unpaid), "unpaidAmount": _money(sum(i["total"] for i in unpaid)),
    }
