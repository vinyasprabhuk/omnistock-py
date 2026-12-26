"""What a recipe costs to make: the ingredients' prices (Item Master) times the
quantities in the recipe, per kg of finished food. Used to price franchise dishes
(food cost + the admin's margin %). Gas and labour are not ingredients, so they are
not in it -- the margin is what covers them."""
from __future__ import annotations

import sqlite3
from collections import defaultdict

from app.services.wastage_ingredients import batch_ml_for_recipe

MAX_DEPTH = 5  # a recipe line can stand for another recipe; guards against loops


def recipe_costs(conn: sqlite3.Connection) -> dict[str, dict]:
    """{recipe id: {name, yieldKg, batchCost, costPerKg, missing}} for every recipe.

    costPerKg is None when the recipe has no batch size (yieldKg). missing lists the
    ingredients with no price or no matched item, which make the cost too low."""
    recipes = {r["id"]: dict(r) for r in conn.execute(
        "SELECT id, name, servesVolumeLitre, servesQty, portionSizeMl FROM Recipe")}
    lines: dict[str, list[dict]] = defaultdict(list)
    for row in conn.execute(
        "SELECT rl.recipeId, rl.itemId, rl.subRecipeId, rl.qty, rl.rawIngredientName, "
        "i.name AS itemName, i.purchasePrice AS price FROM RecipeLine rl LEFT JOIN Item i ON i.id = rl.itemId"
    ):
        lines[row["recipeId"]].append(dict(row))

    cache: dict[str, dict] = {}

    def work(recipe_id: str, depth: int) -> dict:
        if recipe_id in cache:
            return cache[recipe_id]
        recipe = recipes[recipe_id]
        # The same batch size the Recipe page shows: the saved kg, else servings x portion size.
        batch_ml = batch_ml_for_recipe(recipe)
        yield_kg = batch_ml / 1000.0 if batch_ml and batch_ml > 0 else None
        cost, missing = 0.0, []
        for line in lines[recipe_id]:
            if line["subRecipeId"]:
                sub = work(line["subRecipeId"], depth + 1) if depth < MAX_DEPTH and line["subRecipeId"] in recipes else None
                if sub is None or sub["costPerKg"] is None:
                    missing.append(line["rawIngredientName"])
                else:
                    cost += line["qty"] * sub["costPerKg"]
                    missing += sub["missing"]
            elif line["itemId"]:
                if not (line["price"] or 0) > 0:
                    missing.append(line["itemName"])
                else:
                    cost += line["qty"] * line["price"]
            else:
                missing.append(line["rawIngredientName"])
        result = {"name": recipe["name"], "yieldKg": yield_kg, "batchCost": round(cost, 2),
                  "costPerKg": round(cost / yield_kg, 2) if yield_kg else None,
                  "missing": sorted(set(missing), key=str.lower)}
        cache[recipe_id] = result
        return result

    return {rid: work(rid, 0) for rid in recipes}


def list_recipes(conn: sqlite3.Connection) -> list[dict]:
    """Every recipe with its cost, by name, for the franchise setup pickers."""
    costs = recipe_costs(conn)
    return sorted(({"id": rid, **c} for rid, c in costs.items()), key=lambda r: r["name"].lower())
