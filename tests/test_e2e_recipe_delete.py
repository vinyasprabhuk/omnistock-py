"""Recipe page: a recipe can be deleted so a corrected one can be uploaded."""
from __future__ import annotations

from tests.conftest import csrf_token, login, make_user
from tests.test_e2e_recipe_rematch_yield import _admin, _item, _recipe


class TestDeleteRecipe:
    def test_removes_the_recipe_and_its_lines(self, full_app, full_db_conn):
        item = _item(full_db_conn, "Delete Test Flour")
        recipe_id, _ = _recipe(full_db_conn, "Delete Test Recipe", [("Delete Test Flour", 1, "kg", item)], serves_qty=5)
        keep_id, _ = _recipe(full_db_conn, "Delete Test Keeper", [("Delete Test Flour", 2, "kg", item)], serves_qty=5)
        client = _admin(full_app, full_db_conn)
        html = client.post(f"/recipe/{recipe_id}/delete", data={"_csrf_token": csrf_token(client)},
                           follow_redirects=True).get_data(as_text=True)
        assert "Deleted Delete Test Recipe" in html
        q = full_db_conn.execute
        assert q("SELECT COUNT(*) c FROM Recipe WHERE id = ?", (recipe_id,)).fetchone()["c"] == 0
        assert q("SELECT COUNT(*) c FROM RecipeLine WHERE recipeId = ?", (recipe_id,)).fetchone()["c"] == 0
        assert q("SELECT COUNT(*) c FROM RecipeLine WHERE recipeId = ?", (keep_id,)).fetchone()["c"] == 1

    def test_a_line_pointing_at_it_as_a_sub_recipe_is_released(self, full_app, full_db_conn):
        sub_id, _ = _recipe(full_db_conn, "Delete Test Sub", [], serves_qty=5)
        parent_id, (line_id,) = _recipe(full_db_conn, "Delete Test Parent", [("Sub", 1, "kg", None)], serves_qty=5)
        full_db_conn.execute("UPDATE RecipeLine SET subRecipeId = ? WHERE id = ?", (sub_id, line_id))
        full_db_conn.commit()
        client = _admin(full_app, full_db_conn)
        client.post(f"/recipe/{sub_id}/delete", data={"_csrf_token": csrf_token(client)})
        row = full_db_conn.execute("SELECT subRecipeId FROM RecipeLine WHERE id = ?", (line_id,)).fetchone()
        assert row["subRecipeId"] is None

    def test_unknown_recipe_is_reported(self, full_app, full_db_conn):
        client = _admin(full_app, full_db_conn)
        html = client.post("/recipe/nope/delete", data={"_csrf_token": csrf_token(client)},
                           follow_redirects=True).get_data(as_text=True)
        assert "Recipe not found" in html

    def test_kitchen_user_cannot_delete(self, full_app, full_db_conn, branch_id):
        recipe_id, _ = _recipe(full_db_conn, "Delete Test Protected", [], serves_qty=5)
        client = full_app.test_client()
        _, username, password = make_user(full_db_conn, "KITCHEN", branch_id)
        login(client, username, password)
        resp = client.post(f"/recipe/{recipe_id}/delete", data={"_csrf_token": csrf_token(client)})
        assert resp.status_code in (302, 403)
        assert full_db_conn.execute("SELECT COUNT(*) c FROM Recipe WHERE id = ?", (recipe_id,)).fetchone()["c"] == 1
