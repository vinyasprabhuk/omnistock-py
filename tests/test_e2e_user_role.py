"""Admin > Users: an existing login can be switched to another role (e.g. Kitchen -> Manager)."""
from __future__ import annotations

import uuid

import pytest

from app.services import admin as admin_service
from app.services import franchise as franchise_service
from tests.conftest import csrf_token, login, make_user


def _admin(full_app, conn):
    client = full_app.test_client()
    user_id, username, password = make_user(conn, "ADMIN", None)
    login(client, username, password)
    return client, user_id


def _role(conn, user_id):
    row = conn.execute("SELECT role, branchId, departmentId FROM User WHERE id = ?", (user_id,)).fetchone()
    return row["role"], row["branchId"], row["departmentId"]


def _change(client, user_id, role, branch_id=""):
    return client.post(f"/admin/users/{user_id}/role", data={
        "_csrf_token": csrf_token(client), "role": role, "branchId": branch_id}, follow_redirects=True)


class TestChangeRole:
    def test_kitchen_user_becomes_manager_and_gains_the_manager_pages(self, full_app, full_db_conn, branch_id):
        client, _ = _admin(full_app, full_db_conn)
        kitchen_id, username, password = make_user(full_db_conn, "KITCHEN", branch_id)
        html = _change(client, kitchen_id, "MANAGER", branch_id).get_data(as_text=True)
        assert "is now MANAGER" in html
        assert _role(full_db_conn, kitchen_id) == ("MANAGER", branch_id, None)
        user = full_app.test_client()
        login(user, username, password)
        assert user.get("/franchise").status_code == 200       # a Manager page
        assert user.get("/admin").status_code == 302           # still not Admin

    def test_a_kitchen_user_could_not_open_franchise_transfer_before(self, full_app, full_db_conn, branch_id):
        _, username, password = make_user(full_db_conn, "KITCHEN", branch_id)
        user = full_app.test_client()
        login(user, username, password)
        assert user.get("/franchise").status_code == 302

    def test_a_branch_is_needed_for_every_role_but_admin(self, full_app, full_db_conn, branch_id):
        client, _ = _admin(full_app, full_db_conn)
        kitchen_id, _, _ = make_user(full_db_conn, "KITCHEN", branch_id)
        assert "Choose a branch" in _change(client, kitchen_id, "MANAGER", "").get_data(as_text=True)
        assert "Choose a branch" in _change(client, kitchen_id, "MANAGER", "no-such-branch").get_data(as_text=True)
        assert _role(full_db_conn, kitchen_id)[0] == "KITCHEN"
        _change(client, kitchen_id, "ADMIN", "")
        assert _role(full_db_conn, kitchen_id) == ("ADMIN", None, None)

    def test_only_the_simple_roles_can_be_chosen_here(self, full_app, full_db_conn, branch_id):
        client, _ = _admin(full_app, full_db_conn)
        kitchen_id, _, _ = make_user(full_db_conn, "KITCHEN", branch_id)
        for bad in ("DEPARTMENT_LEAD", "FRANCHISEE", "ROOT", ""):
            assert "Choose Admin, Manager" in _change(client, kitchen_id, bad, branch_id).get_data(as_text=True)
        assert _role(full_db_conn, kitchen_id)[0] == "KITCHEN"

    def test_you_cannot_change_your_own_role(self, full_app, full_db_conn, branch_id):
        client, me = _admin(full_app, full_db_conn)
        assert "change your own role" in _change(client, me, "MANAGER", branch_id).get_data(as_text=True)
        assert _role(full_db_conn, me)[0] == "ADMIN"

    def test_the_last_admin_cannot_be_demoted(self, full_app, full_db_conn, branch_id):
        client, me = _admin(full_app, full_db_conn)
        full_db_conn.execute("UPDATE User SET active = 0 WHERE role = 'ADMIN' AND id != ?", (me,))
        full_db_conn.commit()
        with pytest.raises(ValueError, match="last admin"):
            admin_service.update_user_role(full_db_conn, me, "MANAGER", branch_id, acting_user_id="someone-else")
        assert _role(full_db_conn, me)[0] == "ADMIN"

    def test_another_admin_can_be_demoted_when_one_remains(self, full_app, full_db_conn, branch_id):
        client, me = _admin(full_app, full_db_conn)
        other, _, _ = make_user(full_db_conn, "ADMIN", None)
        assert "is now MANAGER" in _change(client, other, "MANAGER", branch_id).get_data(as_text=True)
        assert _role(full_db_conn, other)[0] == "MANAGER"

    def test_a_franchisee_switched_to_another_role_loses_the_outlet_link(self, full_app, full_db_conn, branch_id):
        client, _ = _admin(full_app, full_db_conn)
        outlet = franchise_service.create_outlet(full_db_conn, "Some Outlet", "Place", "", "", "")
        name = f"fr_{uuid.uuid4().hex[:6]}"
        admin_service.create_user(full_db_conn, "Owner", name, "franchise-pass-1", "FRANCHISEE", None, None, outlet)
        user_id = full_db_conn.execute("SELECT id FROM User WHERE email = ?", (name,)).fetchone()["id"]
        assert franchise_service.user_outlet_id(full_db_conn, user_id) == outlet
        _change(client, user_id, "VIEWER", branch_id)
        assert _role(full_db_conn, user_id)[0] == "VIEWER" and franchise_service.user_outlet_id(full_db_conn, user_id) is None

    def test_a_department_lead_switched_away_loses_the_department(self, full_app, full_db_conn, branch_id):
        client, _ = _admin(full_app, full_db_conn)
        dept = full_db_conn.execute("SELECT id FROM Department LIMIT 1").fetchone()["id"]
        lead, _, _ = make_user(full_db_conn, "DEPARTMENT_LEAD", branch_id, dept)
        _change(client, lead, "STORE", branch_id)
        assert _role(full_db_conn, lead) == ("STORE", branch_id, None)

    def test_unknown_and_deactivated_users_are_refused(self, full_app, full_db_conn, branch_id):
        client, _ = _admin(full_app, full_db_conn)
        assert "no longer exists" in _change(client, "nope", "MANAGER", branch_id).get_data(as_text=True)
        gone, _, _ = make_user(full_db_conn, "KITCHEN", branch_id)
        full_db_conn.execute("UPDATE User SET active = 0 WHERE id = ?", (gone,))
        full_db_conn.commit()
        assert "no longer exists" in _change(client, gone, "MANAGER", branch_id).get_data(as_text=True)

    def test_only_admin_can_change_roles(self, full_app, full_db_conn, branch_id):
        kitchen_id, _, _ = make_user(full_db_conn, "KITCHEN", branch_id)
        manager = full_app.test_client()
        _, username, password = make_user(full_db_conn, "MANAGER", branch_id)
        login(manager, username, password)
        resp = manager.post(f"/admin/users/{kitchen_id}/role", data={"_csrf_token": csrf_token(manager), "role": "ADMIN"})
        assert resp.status_code == 302
        assert _role(full_db_conn, kitchen_id)[0] == "KITCHEN"

    def test_the_users_page_shows_the_control_but_not_on_your_own_row(self, full_app, full_db_conn, branch_id):
        client, me = _admin(full_app, full_db_conn)
        make_user(full_db_conn, "KITCHEN", branch_id)
        html = client.get("/admin/users").get_data(as_text=True)
        assert "Change role" in html and f"/admin/users/{me}/role" not in html and "(you)" in html
        assert html.count("/role") >= 1
