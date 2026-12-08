"""Shipments dashboard: day-by-day items, price and spend per franchise outlet for
Admin and Manager, and a franchisee login that sees only its own outlet, read-only."""
from __future__ import annotations

import re
import uuid
from html import unescape

import pytest

from app.dates import shift_date_key, today_key
from app.services import admin as admin_service
from app.services import franchise as svc
from tests.conftest import csrf_token, login, make_user
from tests.test_e2e_franchise import _make_invoice, setup_data  # noqa: F401  (fixture)

PASSWORD = "franchise-pass-1"


def _franchisee(full_app, conn, outlet_id):
    username = f"fr_{uuid.uuid4().hex[:8]}"
    admin_service.create_user(conn, "Outlet Owner", username, PASSWORD, "FRANCHISEE", None, None, outlet_id)
    client = full_app.test_client()
    assert login(client, username, PASSWORD).status_code == 302
    return client


def _staff(full_app, conn, role, branch_id=None):
    client = full_app.test_client()
    _, username, password = make_user(conn, role, branch_id)
    login(client, username, password)
    return client


def _text(client, url):
    """The page as a reader sees it: tags dropped, entities decoded, whitespace collapsed."""
    html = client.get(url).get_data(as_text=True)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


@pytest.fixture()
def shipped(full_db_conn, setup_data):  # noqa: F811
    """Anna Nagar: 2 days of shipments. T Nagar: one shipment today."""
    d, today = setup_data, today_key()
    yesterday = shift_date_key(today, -1)
    a = _make_invoice(full_db_conn, d, date=yesterday, gst="5", idli="10", sambar="4")   # 2000+602 = 2602, +5% = 2732.10
    b = _make_invoice(full_db_conn, d, date=today, shipment="evening", idli="5")           # 1000
    c = svc.create_invoice(full_db_conn, None, d["tnagar"], d["morning"], today, "0", {d["t_kesari"]: "2"})  # 600
    return {**d, "inv_yesterday": a, "inv_today": b, "inv_tnagar": c, "today": today, "yesterday": yesterday}


class TestFranchiseeLogin:
    def test_admin_creates_a_franchisee_login_tied_to_an_outlet(self, full_app, full_db_conn, setup_data):  # noqa: F811
        admin = _staff(full_app, full_db_conn, "ADMIN")
        resp = admin.post("/admin/users/create", data={
            "_csrf_token": csrf_token(admin), "name": "Anna Nagar Owner", "email": "annanagar", "password": PASSWORD,
            "role": "FRANCHISEE", "franchiseId": setup_data["outlet"]}, follow_redirects=True)
        html = resp.get_data(as_text=True)
        assert "User created" in html and "Anna Nagar" in html
        assert svc.user_outlet_id(full_db_conn, full_db_conn.execute(
            "SELECT id FROM User WHERE email = 'annanagar'").fetchone()["id"]) == setup_data["outlet"]

    def test_a_franchisee_needs_an_outlet(self, full_app, full_db_conn, setup_data):  # noqa: F811
        admin = _staff(full_app, full_db_conn, "ADMIN")
        html = admin.post("/admin/users/create", data={
            "_csrf_token": csrf_token(admin), "name": "No Outlet", "email": "nooutlet", "password": PASSWORD,
            "role": "FRANCHISEE", "franchiseId": ""}, follow_redirects=True).get_data(as_text=True)
        assert "Choose the franchise outlet" in html
        assert full_db_conn.execute("SELECT COUNT(*) c FROM User WHERE email = 'nooutlet'").fetchone()["c"] == 0

    def test_logging_in_lands_on_the_shipments_dashboard(self, full_app, full_db_conn, setup_data):  # noqa: F811
        username = f"fr_{uuid.uuid4().hex[:8]}"
        admin_service.create_user(full_db_conn, "Owner", username, PASSWORD, "FRANCHISEE", None, None, setup_data["outlet"])
        resp = login(full_app.test_client(), username, PASSWORD)
        assert resp.status_code == 302 and resp.headers["Location"].endswith("/shipments")

    def test_an_unlinked_franchisee_is_told_so(self, full_app, full_db_conn):
        username = f"fr_{uuid.uuid4().hex[:8]}"
        full_db_conn.execute(
            "INSERT INTO User (id, name, email, passwordHash, role, active, createdAt, updatedAt) "
            "VALUES (?, 'Loose', ?, ?, 'FRANCHISEE', 1, datetime('now'), datetime('now'))",
            (uuid.uuid4().hex, username, __import__("app.security", fromlist=["x"]).hash_password(PASSWORD)))
        full_db_conn.commit()
        client = full_app.test_client()
        login(client, username, PASSWORD)
        assert "isn't linked to an outlet yet" in client.get("/shipments").get_data(as_text=True).replace("&#39;", "'")


class TestFranchiseeSeesOnlyTheirOutlet:
    def test_own_shipments_with_items_prices_and_spend(self, full_app, full_db_conn, shipped):
        page = _text(_franchisee(full_app, full_db_conn, shipped["outlet"]), "/shipments")
        for text in ("Anna Nagar", "Idli Batter", "Sambar", "₹200.00", "₹150.50", "Morning Shipment", "Evening Shipment",
                     "INV-0001", "INV-0002", "₹2,602.00", "₹2,732.10", "₹1,000.00", "₹3,732.10"):
            assert text in page, text

    def test_another_outlets_shipments_and_prices_are_not_visible(self, full_app, full_db_conn, shipped):
        page = _text(_franchisee(full_app, full_db_conn, shipped["outlet"]), "/shipments")
        assert "T Nagar" not in page and "Kesari" not in page and "INV-0003" not in page and "₹180.00" not in page

    def test_cannot_pick_another_outlet_through_the_url(self, full_app, full_db_conn, shipped):
        client = _franchisee(full_app, full_db_conn, shipped["outlet"])
        page = _text(client, f"/shipments?franchiseId={shipped['tnagar']}")
        assert "Kesari" not in page and "INV-0003" not in page and "Idli Batter" in page

    def test_own_invoice_opens_read_only_and_another_outlets_is_a_404(self, full_app, full_db_conn, shipped):
        client = _franchisee(full_app, full_db_conn, shipped["outlet"])
        resp = client.get(f"/shipments/invoices/{shipped['inv_yesterday']}")
        html = resp.get_data(as_text=True)
        assert resp.status_code == 200 and "INV-0001" in html
        assert "Mark as paid" not in html and "Edit invoice" not in html and "Mark unpaid" not in html
        assert client.get(f"/shipments/invoices/{shipped['inv_tnagar']}").status_code == 404
        assert client.get("/shipments/invoices/nope").status_code == 404

    def test_the_nav_offers_only_the_dashboard(self, full_app, full_db_conn, shipped):
        html = _franchisee(full_app, full_db_conn, shipped["outlet"]).get("/shipments").get_data(as_text=True)
        assert 'href="/shipments"' in html
        for href in ("/franchise", "/admin", "/dashboard", "/inventory", "/tracker", "/purchases", "/kitchen"):
            assert f'href="{href}"' not in html

    @pytest.mark.parametrize("path", [
        "/franchise", "/franchise/invoices/x", "/admin", "/admin/franchise", "/admin/users", "/dashboard", "/inventory",
        "/tracker", "/purchases", "/kitchen", "/recipe", "/intent", "/requirements", "/wastage", "/issue",
        "/export/inventory", "/export/tracker", "/api/wastage/photo/x", "/api/purchases/receipt/x", "/opening-stock"])
    def test_every_other_page_is_closed_to_a_franchisee(self, full_app, full_db_conn, shipped, path):
        resp = _franchisee(full_app, full_db_conn, shipped["outlet"]).get(path)
        assert resp.status_code == 302 and resp.headers["Location"].endswith("/shipments")

    def test_they_cannot_change_anything(self, full_app, full_db_conn, shipped):
        client = _franchisee(full_app, full_db_conn, shipped["outlet"])
        token = csrf_token(client)
        for url, data in (("/franchise/transfer", {}), (f"/franchise/invoices/{shipped['inv_yesterday']}/paid", {}),
                          (f"/franchise/invoices/{shipped['inv_yesterday']}/edit", {"gst": "0"}),
                          ("/admin/franchise/dishes/create", {"franchiseId": shipped["outlet"], "name": "X", "costPerKg": "1"})):
            assert client.post(url, data={"_csrf_token": token, **data}).status_code in (302, 403), url
        inv = svc.get_invoice(full_db_conn, shipped["inv_yesterday"])
        assert inv["paymentStatus"] == "UNPAID" and len(inv["lines"]) == 2
        assert "X" not in [d["name"] for d in svc.list_dishes(full_db_conn, shipped["outlet"])]

    def test_they_can_sign_out(self, full_app, full_db_conn, shipped):
        client = _franchisee(full_app, full_db_conn, shipped["outlet"])
        resp = client.post("/logout", data={"_csrf_token": csrf_token(client)})
        assert resp.status_code == 302 and resp.headers["Location"].endswith("/login")
        assert client.get("/shipments").status_code == 302


class TestStaffDashboard:
    def test_admin_sees_every_outlet_together_then_one_outlet(self, full_app, full_db_conn, shipped):
        admin = _staff(full_app, full_db_conn, "ADMIN")
        everyone = _text(admin, "/shipments")
        for text in ("Anna Nagar", "T Nagar", "Kesari", "Idli Batter", "₹4,332.10"):  # 2732.10 + 1000 + 600
            assert text in everyone, text
        one = _text(admin, f"/shipments?franchiseId={shipped['tnagar']}")
        assert "Kesari" in one and "Sambar" not in one and "₹600.00" in one
        assert "Price list for T Nagar (2 items)" in one and "Mala Foods" in one  # outlet details + its own price list

    def test_manager_can_view_it_too(self, full_app, full_db_conn, branch_id, shipped):
        assert "Anna Nagar" in _text(_staff(full_app, full_db_conn, "MANAGER", branch_id), "/shipments")

    @pytest.mark.parametrize("role", ["KITCHEN", "STORE", "VIEWER", "DEPARTMENT_LEAD"])
    def test_other_staff_roles_are_still_kept_out(self, full_app, full_db_conn, branch_id, role):
        assert _staff(full_app, full_db_conn, role, branch_id).get("/shipments").status_code == 302

    def test_date_range_limits_the_days(self, full_app, full_db_conn, shipped):
        admin = _staff(full_app, full_db_conn, "ADMIN")
        today_only = _text(admin, f"/shipments?from={shipped['today']}&to={shipped['today']}")
        assert "INV-0002" in today_only and "INV-0001" not in today_only
        both = _text(admin, f"/shipments?from={shipped['yesterday']}&to={shipped['today']}")
        assert "INV-0001" in both and "INV-0002" in both

    def test_summary_numbers(self, full_app, full_db_conn, shipped):
        data = svc.shipment_days(full_db_conn, shipped["outlet"], shipped["yesterday"], shipped["today"])
        assert (data["invoiceCount"], data["dayCount"], data["kg"]) == (2, 2, 19)
        assert (data["subtotal"], data["gstAmount"], data["total"]) == (3602, 130.1, 3732.1)
        assert (data["unpaidCount"], data["unpaidAmount"]) == (2, 3732.1)
        yesterday, today = data["days"][1], data["days"][0]  # newest first
        assert (yesterday["date"], yesterday["total"], yesterday["kg"]) == (shipped["yesterday"], 2732.1, 14)
        assert (today["date"], today["total"]) == (shipped["today"], 1000)
        assert [(l["dishName"], l["qtyKg"], l["ratePerKg"], l["amount"]) for l in yesterday["invoices"][0]["lines"]] == [
            ("Idli Batter", 10, 200, 2000), ("Sambar", 4, 150.5, 602)]

    def test_payment_status_shows_on_the_dashboard(self, full_app, full_db_conn, shipped):
        svc.mark_paid(full_db_conn, shipped["inv_today"], shipped["today"])
        page = _text(_franchisee(full_app, full_db_conn, shipped["outlet"]), "/shipments")
        assert f"Paid {shipped['today']}" in page and "Unpaid · 1d" in page
        assert "₹2,732.10 1 shipment" in page  # the "Not yet paid" tile

    def test_empty_period_says_so(self, full_app, full_db_conn, shipped):
        page = _text(_staff(full_app, full_db_conn, "ADMIN"), "/shipments?from=2020-01-01&to=2020-01-31")
        assert "No shipments between 2020-01-01 and 2020-01-31" in page and "₹0.00" in page

    def test_admin_invoice_view_links_to_the_editable_one(self, full_app, full_db_conn, shipped):
        html = _staff(full_app, full_db_conn, "ADMIN").get(f"/shipments/invoices/{shipped['inv_today']}").get_data(as_text=True)
        assert "Open to edit or mark paid" in html and "Mark as paid" not in html


class TestRanges:
    def test_defaults_to_the_last_seven_days(self):
        start, end = svc.parse_range(None, None)
        assert end == today_key() and start == shift_date_key(end, -6)

    def test_bad_and_reversed_dates_are_handled(self):
        assert svc.parse_range("garbage", "2026-12-10") == (shift_date_key("2026-12-10", -6), "2026-12-10")
        assert svc.parse_range("2026-12-10", "2026-12-01") == ("2026-12-01", "2026-12-10")

    def test_a_range_longer_than_a_year_is_cut(self):
        start, end = svc.parse_range("2020-01-01", "2026-12-01")
        assert end == "2026-12-01" and start == shift_date_key(end, -365)
