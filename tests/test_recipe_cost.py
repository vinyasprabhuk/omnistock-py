"""Recipe cost per kg = sum(qty x item price) / batch kg."""
from __future__ import annotations

from app.services.recipe_cost import recipe_costs
from tests.test_e2e_recipe_rematch_yield import _item, _recipe


def test_cost_per_kg_from_ingredient_prices(full_db_conn):
    rice = _item(full_db_conn, "Cost Test Rice", "Kg", price=100)
    oil = _item(full_db_conn, "Cost Test Oil", "Litre", price=200)
    rid, _ = _recipe(full_db_conn, "Cost Test Dish", [("Rice", 2, "kg", rice), ("Oil", 0.5, "litre", oil)], litres=5)
    c = recipe_costs(full_db_conn)[rid]
    assert c["batchCost"] == 300 and c["yieldKg"] == 5 and c["costPerKg"] == 60 and c["missing"] == []


def test_no_batch_size_means_no_cost_per_kg(full_db_conn):
    item = _item(full_db_conn, "Cost Test Flour", "Kg", price=50)
    rid, _ = _recipe(full_db_conn, "Cost Test No Yield", [("Flour", 1, "kg", item)], serves_qty=4)
    c = recipe_costs(full_db_conn)[rid]
    assert c["costPerKg"] is None and c["batchCost"] == 50


def test_unpriced_and_unmatched_ingredients_are_reported(full_db_conn):
    free = _item(full_db_conn, "Cost Test Free Spice", "Kg", price=0)
    paid = _item(full_db_conn, "Cost Test Paid", "Kg", price=10)
    rid, _ = _recipe(full_db_conn, "Cost Test Missing", [("Paid", 1, "kg", paid), ("Spice", 1, "kg", free),
                                                         ("Mystery", 1, "kg", None)], litres=1)
    c = recipe_costs(full_db_conn)[rid]
    assert c["costPerKg"] == 10 and c["missing"] == ["Cost Test Free Spice", "Mystery"]


def test_a_line_that_is_another_recipe_costs_that_recipe(full_db_conn):
    item = _item(full_db_conn, "Cost Test Batter Item", "Kg", price=40)
    sub_id, _ = _recipe(full_db_conn, "Cost Test Sub", [("B", 2, "kg", item)], litres=4)   # 80 / 4 = 20 per kg
    parent_id, (line_id,) = _recipe(full_db_conn, "Cost Test Parent", [("Sub", 3, "kg", None)], litres=3)
    full_db_conn.execute("UPDATE RecipeLine SET subRecipeId = ? WHERE id = ?", (sub_id, line_id))
    full_db_conn.commit()
    assert recipe_costs(full_db_conn)[parent_id]["batchCost"] == 60


def test_batch_size_falls_back_to_servings_times_portion_like_the_recipe_page(full_db_conn):
    item = _item(full_db_conn, "Cost Test Pongal Rice", "Kg", price=40)
    rid, _ = _recipe(full_db_conn, "Cost Test Servings Only", [("Rice", 2, "kg", item)], serves_qty=16)
    full_db_conn.execute("UPDATE Recipe SET portionSizeMl = 250, servesVolumeLitre = NULL WHERE id = ?", (rid,))
    full_db_conn.commit()
    c = recipe_costs(full_db_conn)[rid]
    assert c["yieldKg"] == 4 and c["costPerKg"] == 20
