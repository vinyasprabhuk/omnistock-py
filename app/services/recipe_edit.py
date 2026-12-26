"""Editing a recipe that is already loaded: change which item a line uses, its
quantity, remove a line, add a line, and set the batch size -- so a wrong
match (or a wrong quantity) can be fixed without deleting the recipe."""
from __future__ import annotations

import math
import sqlite3

from app.dates import now_db
from app.db import new_id
from app.services.recipe_scaling import set_batch_kg

MAX_QTY = 100000
NEW_LINE_SLOTS = 5


def recipe_for_edit(conn: sqlite3.Connection, recipe_id: str) -> dict | None:
    recipe = conn.execute(
        "SELECT id, name, servesQty, servesVolumeLitre FROM Recipe WHERE id = ?", (recipe_id,)
    ).fetchone()
    if recipe is None:
        return None
    rows = conn.execute(
        "SELECT rl.id, rl.itemId, rl.subRecipeId, rl.qty, rl.rawIngredientName, rl.rawQtyValue, rl.rawQtyUnit, "
        "i.name AS itemName, i.unit AS itemUnit FROM RecipeLine rl LEFT JOIN Item i ON i.id = rl.itemId "
        "WHERE rl.recipeId = ? ORDER BY rl.rowid", (recipe_id,),
    ).fetchall()
    return {"recipe": dict(recipe), "lines": [dict(r) for r in rows]}


def active_items(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT id, name, unit FROM Item WHERE active = 1 ORDER BY name COLLATE NOCASE")]


def _qty(raw: str, what: str) -> float:
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{what}: enter a number.") from None
    if not math.isfinite(value) or value <= 0 or value > MAX_QTY:
        raise ValueError(f"{what}: the quantity must be more than 0.")
    return value


def apply_recipe_edit(conn: sqlite3.Connection, recipe_id: str, form) -> dict:
    """Applies the edit form in one go (all or nothing). Raises LookupError for an
    unknown recipe and ValueError (fit to show the user) for bad input."""
    if conn.execute("SELECT 1 FROM Recipe WHERE id = ?", (recipe_id,)).fetchone() is None:
        raise LookupError(recipe_id)
    items = {i["id"]: i for i in active_items(conn)}
    lines = conn.execute(
        "SELECT id, itemId, subRecipeId, qty FROM RecipeLine WHERE recipeId = ?", (recipe_id,)
    ).fetchall()

    changed = removed = added = 0
    try:
        for line in lines:
            lid = line["id"]
            if form.get(f"remove_{lid}"):
                conn.execute("DELETE FROM RecipeLine WHERE id = ?", (lid,))
                removed += 1
                continue
            if line["subRecipeId"]:
                continue  # a line that stands for another recipe is only removable
            item_id = form.get(f"item_{lid}") or ""
            qty_text = form.get(f"qty_{lid}")
            if not item_id:
                continue  # still unmatched, left as it is
            item = items.get(item_id)
            if item is None:
                raise ValueError("Pick an item from the list.")
            if not str(qty_text or "").strip():
                if line["itemId"] is None:
                    raise ValueError(f"{item['name']}: enter the quantity.")
                qty = line["qty"]  # blank keeps the current quantity (e.g. only the item is changing)
            else:
                qty = _qty(qty_text, item["name"])
            if item_id == line["itemId"] and math.isclose(qty, line["qty"], rel_tol=1e-6, abs_tol=1e-6):
                continue
            conn.execute(
                "UPDATE RecipeLine SET itemId = ?, qty = ?, rawIngredientName = ?, rawQtyValue = ?, rawQtyUnit = ?, "
                "matchStatus = 'MANUAL' WHERE id = ?",
                (item_id, qty, item["name"], qty, item["unit"].lower(), lid),
            )
            changed += 1

        for n in range(1, NEW_LINE_SLOTS + 1):
            item_id = form.get(f"new_item_{n}") or ""
            qty_text = (form.get(f"new_qty_{n}") or "").strip()
            if not item_id and not qty_text:
                continue
            item = items.get(item_id)
            if item is None:
                raise ValueError("Pick an item for each new line.")
            qty = _qty(qty_text, item["name"])
            conn.execute(
                "INSERT INTO RecipeLine (id, recipeId, itemId, qty, rawIngredientName, rawQtyValue, rawQtyUnit, "
                "matchStatus, createdAt) VALUES (?, ?, ?, ?, ?, ?, ?, 'MANUAL', ?)",
                (new_id(), recipe_id, item_id, qty, item["name"], qty, item["unit"].lower(), now_db()),
            )
            added += 1

        kg = (form.get("kg") or "").strip()
        if kg:
            set_batch_kg(conn, recipe_id, kg)
        conn.execute("UPDATE Recipe SET updatedAt = ? WHERE id = ?", (now_db(), recipe_id))
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    return {"changed": changed, "removed": removed, "added": added}
