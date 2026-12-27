"""Creating a user must never end in a server error: bad input is explained on the page."""
from __future__ import annotations

from tests.conftest import csrf_token, login, make_user


def _admin(full_app, conn):
    client = full_app.test_client()
    _, username, password = make_user(conn, "ADMIN", None)
    login(client, username, password)
    return client


def _create(client, **fields):
    data = {"_csrf_token": csrf_token(client), "name": "New Person", "email": "new.person", "password": "secret123",
            "role": "KITCHEN", **fields}
    return client.post("/admin/users/create", data=data, follow_redirects=True)


def test_duplicate_username_is_explained_not_a_server_error(full_app, full_db_conn, branch_id):
    client = _admin(full_app, full_db_conn)
    assert _create(client, branchId=branch_id).status_code == 200
    resp = _create(client, branchId=branch_id)
    assert resp.status_code == 200
    assert "already" in resp.get_data(as_text=True).lower()


def test_username_that_differs_only_by_case_or_spaces_is_the_same_user(full_app, full_db_conn, branch_id):
    client = _admin(full_app, full_db_conn)
    _create(client, branchId=branch_id)
    resp = _create(client, branchId=branch_id, email="  NEW.Person ")
    assert resp.status_code == 200 and "already" in resp.get_data(as_text=True).lower()


def test_blank_fields_and_short_passwords_are_explained(full_app, full_db_conn, branch_id):
    client = _admin(full_app, full_db_conn)
    for fields in ({"name": ""}, {"email": ""}, {"password": ""}, {"password": "abc"}):
        resp = _create(client, branchId=branch_id, **fields)
        assert resp.status_code == 200, fields


def test_missing_branch_is_explained(full_app, full_db_conn):
    client = _admin(full_app, full_db_conn)
    assert _create(client).status_code == 200
    assert _create(client, role="MANAGER").status_code == 200
    assert _create(client, role="DEPARTMENT_LEAD").status_code == 200
    assert _create(client, role="NOT_A_ROLE").status_code == 200
