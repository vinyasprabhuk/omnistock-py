"""Recipe edit page (change item / quantity, remove, add, batch size) and the
Item Master 'remove alias' button -- the fix for a line matched to the wrong item."""
from __future__ import annotations

from app.services.admin import add_item_alias
from tests.conftest import csrf_token, login, make_user
from tests.test_e2e_recipe_rematch_yield import _admin, _item, _line, _recipe


def _post(client, url, **data):
    return client.post(url, data={"_csrf_token": csrf_token(client), **data}, follow_redirects=True)


class TestEditRecipe:
    def test_page_lists_the_lines(self, full_app, full_db_conn):
        item = _item(full_db_conn, "Edit Test Garlic")
        rid, _ = _recipe(full_db_conn, "Edit Test Paste", [("Garlic", 0.5, "kg", item)], serves_qty=1, litres=1.25)
        html = _admin(full_app, full_db_conn).get(f"/recipe/{rid}/edit").get_data(as_text=True)
        assert "Edit Edit Test Paste" in html and "Edit Test Garlic" in html

    def test_a_wrong_item_can_be_swapped_and_the_qty_changed(self, full_app, full_db_conn):
        wrong = _item(full_db_conn, "Edit Test Mustard")
        right = _item(full_db_conn, "Edit Test Garlic Right")
        rid, (lid,) = _recipe(full_db_conn, "Edit Test Swap", [("Garlic", 0.5, "kg", wrong)], serves_qty=1, litres=1)
        full_db_conn.commit()
        client = _admin(full_app, full_db_conn)
        html = _post(client, f"/recipe/{rid}/edit", **{f"item_{lid}": right, f"qty_{lid}": "0.75"}).get_data(as_text=True)
        assert "Recipe saved: 1 changed" in html
        line = _line(full_db_conn, lid)
        assert line["itemId"] == right and line["qty"] == 0.75 and line["matchStatus"] == "MANUAL"

    def test_an_unmatched_line_can_be_given_an_item(self, full_app, full_db_conn):
        item = _item(full_db_conn, "Edit Test Chilli")
        rid, (lid,) = _recipe(full_db_conn, "Edit Test Unmatched", [("Mystery Chilli", 300, "grams", None)], serves_qty=1)
        _post(_admin(full_app, full_db_conn), f"/recipe/{rid}/edit", **{f"item_{lid}": item, f"qty_{lid}": "0.3"})
        assert _line(full_db_conn, lid)["itemId"] == item

    def test_remove_and_add_lines(self, full_app, full_db_conn):
        a = _item(full_db_conn, "Edit Test A")
        b = _item(full_db_conn, "Edit Test B", "Litre")
        rid, (la, lb) = _recipe(full_db_conn, "Edit Test Lines", [("A", 1, "kg", a), ("B", 2, "litre", b)], serves_qty=1)
        client = _admin(full_app, full_db_conn)
        html = _post(client, f"/recipe/{rid}/edit", **{f"remove_{lb}": "1", "new_item_1": b, "new_qty_1": "0.2"}).get_data(as_text=True)
        assert "1 removed" in html and "1 added" in html
        rows = full_db_conn.execute("SELECT itemId, qty FROM RecipeLine WHERE recipeId = ?", (rid,)).fetchall()
        assert sorted((r["itemId"], r["qty"]) for r in rows) == sorted([(a, 1), (b, 0.2)])

    def test_tiny_quantities_are_not_rounded_by_a_save(self, full_app, full_db_conn):
        item = _item(full_db_conn, "Edit Test Hing")
        rid, (lid,) = _recipe(full_db_conn, "Edit Test Tiny", [("Hing", 0.0004, "kg", item)], serves_qty=1)
        client = _admin(full_app, full_db_conn)
        html = client.get(f"/recipe/{rid}/edit").get_data(as_text=True)
        assert 'value="0.0004"' in html
        _post(client, f"/recipe/{rid}/edit", **{f"item_{lid}": item, f"qty_{lid}": "0.0004"})
        assert _line(full_db_conn, lid)["qty"] == 0.0004

    def test_blank_quantity_keeps_it_when_only_the_item_changes(self, full_app, full_db_conn):
        wrong = _item(full_db_conn, "Edit Test Wrong Hing")
        right = _item(full_db_conn, "Edit Test Right Hing")
        rid, (lid,) = _recipe(full_db_conn, "Edit Test Keep Qty", [("Asafoetida", 0.0004, "kg", wrong)], serves_qty=1)
        _post(_admin(full_app, full_db_conn), f"/recipe/{rid}/edit", **{f"item_{lid}": right, f"qty_{lid}": ""})
        line = _line(full_db_conn, lid)
        assert line["itemId"] == right and line["qty"] == 0.0004

    def test_unmatched_line_needs_a_quantity(self, full_app, full_db_conn):
        item = _item(full_db_conn, "Edit Test Needs Qty")
        rid, (lid,) = _recipe(full_db_conn, "Edit Test Needs Qty Recipe", [("Mystery", 5, "grams", None)], serves_qty=1)
        html = _post(_admin(full_app, full_db_conn), f"/recipe/{rid}/edit", **{f"item_{lid}": item, f"qty_{lid}": ""}).get_data(as_text=True)
        assert "enter the quantity" in html
        assert _line(full_db_conn, lid)["itemId"] is None

    def test_batch_size_is_saved(self, full_app, full_db_conn):
        rid, _ = _recipe(full_db_conn, "Edit Test Batch", [], serves_qty=4)
        _post(_admin(full_app, full_db_conn), f"/recipe/{rid}/edit", kg="2.5")
        assert full_db_conn.execute("SELECT servesVolumeLitre FROM Recipe WHERE id = ?", (rid,)).fetchone()[0] == 2.5

    def test_bad_quantity_changes_nothing(self, full_app, full_db_conn):
        item = _item(full_db_conn, "Edit Test Safe")
        rid, (lid,) = _recipe(full_db_conn, "Edit Test Safe Recipe", [("Safe", 1, "kg", item)], serves_qty=1)
        html = _post(_admin(full_app, full_db_conn), f"/recipe/{rid}/edit", **{f"item_{lid}": item, f"qty_{lid}": "-3",
                     "new_item_1": item, "new_qty_1": "1"}).get_data(as_text=True)
        assert "more than 0" in html
        assert _line(full_db_conn, lid)["qty"] == 1
        assert full_db_conn.execute("SELECT COUNT(*) FROM RecipeLine WHERE recipeId = ?", (rid,)).fetchone()[0] == 1

    def test_unknown_recipe_is_reported(self, full_app, full_db_conn):
        html = _post(_admin(full_app, full_db_conn), "/recipe/nope/edit").get_data(as_text=True)
        assert "Recipe not found" in html

    def test_kitchen_user_cannot_edit(self, full_app, full_db_conn, branch_id):
        item = _item(full_db_conn, "Edit Test Blocked")
        rid, (lid,) = _recipe(full_db_conn, "Edit Test Blocked Recipe", [("X", 1, "kg", item)], serves_qty=1)
        client = full_app.test_client()
        _, username, password = make_user(full_db_conn, "KITCHEN", branch_id)
        login(client, username, password)
        resp = client.post(f"/recipe/{rid}/edit", data={"_csrf_token": csrf_token(client), f"qty_{lid}": "9", f"item_{lid}": item})
        assert resp.status_code in (302, 403)
        assert _line(full_db_conn, lid)["qty"] == 1


class TestRemoveAlias:
    def test_alias_is_removed_and_stops_matching(self, full_app, full_db_conn, branch_id):
        item = _item(full_db_conn, "Alias Test Mustard")
        add_item_alias(full_db_conn, item, "ALIASTESTGARLIC")
        alias_id = full_db_conn.execute("SELECT id FROM ItemAlias WHERE alias = 'ALIASTESTGARLIC'").fetchone()["id"]
        client = _admin(full_app, full_db_conn)
        html = _post(client, f"/admin/items/aliases/{alias_id}/delete", branchId=branch_id).get_data(as_text=True)
        assert "Alias ALIASTESTGARLIC removed" in html
        assert full_db_conn.execute("SELECT COUNT(*) FROM ItemAlias WHERE id = ?", (alias_id,)).fetchone()[0] == 0

    def test_unknown_alias_is_reported(self, full_app, full_db_conn, branch_id):
        html = _post(_admin(full_app, full_db_conn), "/admin/items/aliases/nope/delete", branchId=branch_id).get_data(as_text=True)
        assert "Alias not found" in html

    def test_non_admin_cannot_remove(self, full_app, full_db_conn, branch_id):
        item = _item(full_db_conn, "Alias Test Keep")
        add_item_alias(full_db_conn, item, "ALIASTESTKEEP")
        alias_id = full_db_conn.execute("SELECT id FROM ItemAlias WHERE alias = 'ALIASTESTKEEP'").fetchone()["id"]
        client = full_app.test_client()
        _, username, password = make_user(full_db_conn, "KITCHEN", branch_id)
        login(client, username, password)
        client.post(f"/admin/items/aliases/{alias_id}/delete", data={"_csrf_token": csrf_token(client)})
        assert full_db_conn.execute("SELECT COUNT(*) FROM ItemAlias WHERE id = ?", (alias_id,)).fetchone()[0] == 1
