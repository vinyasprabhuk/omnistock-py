"""Port of src/lib/actions/admin.ts."""
from __future__ import annotations

import sqlite3

from app.dates import now_db
from app.db import new_id
from app.security import hash_password


def create_item(conn: sqlite3.Connection, name: str, unit: str, purchase_price: float,
                 opening_stock: float, branch_id: str, category: str | None) -> str:
    item_id = new_id()
    conn.execute(
        "INSERT INTO Item (id, name, unit, purchasePrice, category, active, createdAt, updatedAt) "
        "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
        (item_id, name.strip(), unit.strip(), purchase_price, category or None, now_db(), now_db()),
    )
    if opening_stock:
        conn.execute(
            "INSERT INTO ItemOpeningStock (id, itemId, branchId, qty, updatedAt) VALUES (?, ?, ?, ?, ?)",
            (new_id(), item_id, branch_id, opening_stock, now_db()),
        )
    conn.commit()
    return item_id


def set_item_price(conn: sqlite3.Connection, item_id: str, price: str | float) -> float:
    """Sets an item's purchase price (per its own unit). Raises LookupError for
    an unknown item and ValueError, with a message fit to show, for a bad number."""
    import math

    if conn.execute("SELECT 1 FROM Item WHERE id = ?", (item_id,)).fetchone() is None:
        raise LookupError(item_id)
    try:
        value = float(price)
    except (TypeError, ValueError):
        raise ValueError("Enter the price as a number.") from None
    if not math.isfinite(value) or value < 0 or value > 10_000_000:
        raise ValueError("Price must be a number from 0 up to 10,000,000.")
    conn.execute("UPDATE Item SET purchasePrice = ?, updatedAt = ? WHERE id = ?", (value, now_db(), item_id))
    conn.commit()
    return value


def set_opening_stock(conn: sqlite3.Connection, item_id: str, branch_id: str, qty: float) -> None:
    existing = conn.execute(
        "SELECT id FROM ItemOpeningStock WHERE itemId = ? AND branchId = ?", (item_id, branch_id)
    ).fetchone()
    if existing:
        conn.execute("UPDATE ItemOpeningStock SET qty = ?, updatedAt = ? WHERE id = ?", (qty, now_db(), existing["id"]))
    else:
        conn.execute(
            "INSERT INTO ItemOpeningStock (id, itemId, branchId, qty, updatedAt) VALUES (?, ?, ?, ?, ?)",
            (new_id(), item_id, branch_id, qty, now_db()),
        )
    conn.commit()


def deactivate_item(conn: sqlite3.Connection, item_id: str) -> None:
    conn.execute("UPDATE Item SET active = 0, updatedAt = ? WHERE id = ?", (now_db(), item_id))
    conn.commit()


def add_item_alias(conn: sqlite3.Connection, item_id: str, alias: str) -> None:
    alias = alias.strip().upper()
    existing = conn.execute("SELECT id FROM ItemAlias WHERE alias = ?", (alias,)).fetchone()
    if existing:
        conn.execute("UPDATE ItemAlias SET itemId = ? WHERE alias = ?", (item_id, alias))
    else:
        conn.execute(
            "INSERT INTO ItemAlias (id, itemId, alias, createdAt) VALUES (?, ?, ?, ?)",
            (new_id(), item_id, alias, now_db()),
        )
    conn.commit()


def remove_item_alias(conn: sqlite3.Connection, alias_id: str) -> str:
    """Deletes one alias (a wrong one sends recipe lines to the wrong item).
    Returns the alias text; raises LookupError if it does not exist."""
    row = conn.execute("SELECT alias FROM ItemAlias WHERE id = ?", (alias_id,)).fetchone()
    if row is None:
        raise LookupError(alias_id)
    conn.execute("DELETE FROM ItemAlias WHERE id = ?", (alias_id,))
    conn.commit()
    return row["alias"]


def create_branch(conn: sqlite3.Connection, name: str) -> None:
    conn.execute(
        "INSERT INTO Branch (id, name, active, createdAt, updatedAt) VALUES (?, ?, 1, ?, ?)",
        (new_id(), name.strip(), now_db(), now_db()),
    )
    conn.commit()


def rename_branch(conn: sqlite3.Connection, branch_id: str, name: str) -> None:
    trimmed = name.strip()
    if not trimmed:
        raise ValueError("Branch name cannot be empty")
    conn.execute("UPDATE Branch SET name = ?, updatedAt = ? WHERE id = ?", (trimmed, now_db(), branch_id))
    conn.commit()


def create_department(conn: sqlite3.Connection, name: str) -> None:
    conn.execute("INSERT INTO Department (id, name, active) VALUES (?, ?, 1)", (new_id(), name.strip()))
    conn.commit()


def delete_department(conn: sqlite3.Connection, department_id: str) -> None:
    item_count = conn.execute(
        "SELECT COUNT(*) FROM KitchenRequirementItem WHERE departmentId = ?", (department_id,)
    ).fetchone()[0]
    if item_count > 0:
        raise ValueError(f"Can't delete -- {item_count} kitchen requirement item(s) still reference this department")
    issue_count = conn.execute(
        "SELECT COUNT(*) FROM StockIssue WHERE departmentId = ?", (department_id,)
    ).fetchone()[0]
    if issue_count > 0:
        raise ValueError(f"Can't delete -- {issue_count} stock issue(s) still reference this department")
    conn.execute("DELETE FROM Department WHERE id = ?", (department_id,))
    conn.commit()


USER_ROLES = ("ADMIN", "MANAGER", "STORE", "KITCHEN", "DEPARTMENT_LEAD", "VIEWER", "FRANCHISEE")
MIN_PASSWORD_LENGTH = 6


def create_user(conn: sqlite3.Connection, name: str, email: str, password: str,
                 role: str, branch_id: str | None, department_id: str | None = None,
                 franchise_id: str | None = None) -> None:
    """A FRANCHISEE login belongs to one franchise outlet (franchise_id) rather than
    a branch; raises ValueError, fit to show, if it has none."""
    from app.services import franchise as franchise_service
    name, username = (name or "").strip(), (email or "").strip().lower()
    if role not in USER_ROLES:
        raise ValueError("Choose a role for this user.")
    if not name:
        raise ValueError("Enter the user's name.")
    if not username:
        raise ValueError("Enter a username for the login.")
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise ValueError(f"The password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if conn.execute("SELECT 1 FROM User WHERE lower(email) = ?", (username,)).fetchone():
        raise ValueError(f"The username {username} is already taken (it may belong to a deactivated user). "
                         f"Choose a different one.")
    if role == "FRANCHISEE" and franchise_service.get_outlet(conn, franchise_id or "") is None:
        raise ValueError("Choose the franchise outlet this login belongs to.")
    if role not in ("ADMIN", "FRANCHISEE") and not branch_id:
        raise ValueError("Choose a branch for this user.")
    if role == "DEPARTMENT_LEAD" and not department_id:
        raise ValueError("Choose the department this Department Lead leads.")
    password_hash = hash_password(password)
    user_id = new_id()
    try:
        conn.execute(
            "INSERT INTO User (id, name, email, passwordHash, role, branchId, departmentId, active, createdAt, updatedAt) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (user_id, name, username, password_hash, role,
             None if role in ("ADMIN", "FRANCHISEE") else branch_id,
             department_id if role == "DEPARTMENT_LEAD" else None, now_db(), now_db()),
        )
        if role == "FRANCHISEE":
            franchise_service.link_user_to_outlet(conn, user_id, franchise_id)
    except sqlite3.IntegrityError as e:
        conn.rollback()
        raise ValueError("That user could not be created: the username, branch or department is not valid or is already "
                         "in use.") from e
    conn.commit()


# Roles an existing login can be switched to. Department Lead and Franchisee need more than a
# branch (a department / an outlet), so those are set up with Add User instead.
SWITCHABLE_ROLES = ("ADMIN", "MANAGER", "STORE", "KITCHEN", "VIEWER")


def update_user_role(conn: sqlite3.Connection, user_id: str, role: str, branch_id: str | None,
                     acting_user_id: str | None = None) -> sqlite3.Row:
    """Changes an active user's role (and branch; an ADMIN has none). Returns the user's row as
    it was. Raises LookupError for an unknown or deactivated user, ValueError (fit to show) when
    the change isn't allowed: your own role, the last admin, a role that needs more set-up, or
    no branch. Takes effect on the user's next page load."""
    user = conn.execute("SELECT * FROM User WHERE id = ? AND active = 1", (user_id,)).fetchone()
    if user is None:
        raise LookupError(user_id)
    if role not in SWITCHABLE_ROLES:
        raise ValueError("Choose Admin, Manager, Store, Kitchen or Viewer. Department Lead and Franchisee "
                         "logins are made with Add User.")
    if user_id == acting_user_id:
        raise ValueError("You can't change your own role. Ask another admin.")
    if user["role"] == "ADMIN" and role != "ADMIN":
        others = conn.execute("SELECT COUNT(*) c FROM User WHERE role = 'ADMIN' AND active = 1 AND id != ?",
                              (user_id,)).fetchone()["c"]
        if others == 0:
            raise ValueError("This is the last admin, so it can't be changed. Make another admin first.")
    if role != "ADMIN":
        if not branch_id or conn.execute("SELECT 1 FROM Branch WHERE id = ? AND active = 1", (branch_id,)).fetchone() is None:
            raise ValueError("Choose a branch for this role.")
    conn.execute(
        "UPDATE User SET role = ?, branchId = ?, departmentId = NULL, updatedAt = ? WHERE id = ?",
        (role, None if role == "ADMIN" else branch_id, now_db(), user_id),
    )
    from app.services import franchise as franchise_service
    franchise_service.ensure_schema(conn)
    conn.execute("DELETE FROM FranchiseUser WHERE userId = ?", (user_id,))  # no longer a franchisee
    conn.commit()
    return user


def deactivate_user(conn: sqlite3.Connection, user_id: str) -> None:
    conn.execute("UPDATE User SET active = 0, updatedAt = ? WHERE id = ?", (now_db(), user_id))
    conn.commit()


def reset_user_password(conn: sqlite3.Connection, user_id: str, new_password: str) -> None:
    if len(new_password) < 8:
        raise ValueError("Password must be at least 8 characters")
    conn.execute(
        "UPDATE User SET passwordHash = ?, updatedAt = ? WHERE id = ?",
        (hash_password(new_password), now_db(), user_id),
    )
    conn.commit()
