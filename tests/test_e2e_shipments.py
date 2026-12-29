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


def _post(client, url, **data):
    return client.post(url, data={"_csrf_token": csrf_token(client), **data}, follow_redirects=True)


def _franchisee(full_app, conn, outlet_id):
    username = f"fr_{uuid.uuid4().hex[:8]}"
    admin_service.create_user(conn, "Outlet Owner", username, PASSWORD, "FRANCHISEE", None, None, outlet_id)
    client = full_app.test_client()
    assert login(client, username, PASSWORD).status_code == 302
    return client


ANNA = "annanagarchennai"          # slug of "Anna Nagar" + "Chennai" in the franchise test fixture
TNAGAR = "tnagarchennaisouth"      # slug of "T Nagar" + "Chennai South"


def _staff(full_app, conn, role, branch_id=None):
    client = full_app.test_client()
    _, username, password = make_user(conn, role, branch_id)
    login(client, username, password)
    return client


def _text(client, url):
    """The page as a reader sees it: tags dropped, entities decoded, whitespace collapsed."""
    html = client.get(url, follow_redirects=True).get_data(as_text=True)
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
        resp = client.get(f"/{ANNA}/invoices/{shipped['inv_yesterday']}")
        html = resp.get_data(as_text=True)
        assert resp.status_code == 200 and "INV-0001" in html
        assert "Mark as paid" not in html and "Edit invoice" not in html and "Mark unpaid" not in html
        assert client.get(f"/{ANNA}/invoices/{shipped['inv_tnagar']}").status_code == 404  # another outlet's invoice
        assert client.get(f"/{ANNA}/invoices/nope").status_code == 404
        assert client.get(f"/{TNAGAR}/invoices/{shipped['inv_tnagar']}").status_code == 302  # not their address at all

    def test_the_nav_offers_only_the_dashboard(self, full_app, full_db_conn, shipped):
        html = _franchisee(full_app, full_db_conn, shipped["outlet"]).get("/shipments").get_data(as_text=True)
        assert f'href="/{ANNA}"' in html and 'href="/shipments"' not in html
        assert "More" not in html
        for href in ("/franchise", "/admin", "/dashboard", "/inventory", "/tracker", "/purchases", "/kitchen"):
            assert f'href="{href}"' not in html

    @pytest.mark.parametrize("path", [
        "/franchise", "/franchise/invoices/x", "/admin", "/admin/franchise", "/admin/users", "/dashboard", "/inventory",
        "/tracker", "/purchases", "/kitchen", "/recipe", "/intent", "/requirements", "/wastage", "/issue",
        "/export/inventory", "/export/tracker", "/api/wastage/photo/x", "/api/purchases/receipt/x", "/opening-stock",
        "/tnagarchennaisouth", "/tnagarchennaisouth/invoices/x", "/nosuchoutlet"])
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
        html = _staff(full_app, full_db_conn, "ADMIN").get(f"/{ANNA}/invoices/{shipped['inv_today']}").get_data(as_text=True)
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


class TestOutletAddresses:
    """Each outlet's dashboard is at its own address made from its name and location."""

    def test_a_new_outlet_gets_an_address_from_its_name_and_location(self, full_db_conn):
        a = svc.create_outlet(full_db_conn, "Tiffin Moksha", "Anna Nagar", "", "", "")
        assert svc.get_outlet(full_db_conn, a)["slug"] == "tiffinmokshaannanagar"
        b = svc.create_outlet(full_db_conn, "Tiffin Moksha - Velachery!", "5th Avenue, Chennai", "", "", "")
        assert svc.get_outlet(full_db_conn, b)["slug"] == "tiffinmokshavelachery5thavenuechennai"

    def test_two_outlets_never_share_an_address(self, full_db_conn):
        a = svc.create_outlet(full_db_conn, "Same Place", "Here", "", "", "")
        b = svc.create_outlet(full_db_conn, "Same  Place", "HERE", "", "", "")
        assert svc.get_outlet(full_db_conn, a)["slug"] == "sameplacehere"
        assert svc.get_outlet(full_db_conn, b)["slug"] == "sameplacehere2"

    def test_an_address_can_be_typed_in_and_is_tidied(self, full_db_conn):
        a = svc.create_outlet(full_db_conn, "Tiffin Moksha", "5th Avenue, Anna Nagar", "", "", "", slug="Tiffin Moksha-Anna Nagar")
        assert svc.get_outlet(full_db_conn, a)["slug"] == "tiffinmokshaannanagar"

    @pytest.mark.parametrize("bad,message", [("ab", "3 to 60"), ("x" * 61, "3 to 60"), ("!!", "3 to 60"),
                                             ("admin", "used by the app"), ("Shipments", "used by the app"),
                                             ("login", "used by the app")])
    def test_bad_addresses_are_refused(self, full_db_conn, bad, message):
        with pytest.raises(ValueError, match=message):
            svc.create_outlet(full_db_conn, "Some Outlet", "Place", "", "", "", slug=bad)
        assert svc.list_outlets(full_db_conn) == []

    def test_an_address_in_use_cannot_be_taken(self, full_db_conn):
        svc.create_outlet(full_db_conn, "First", "Place", "", "", "", slug="mainstreet")
        with pytest.raises(ValueError, match="already belongs to First"):
            svc.create_outlet(full_db_conn, "Second", "Place", "", "", "", slug="Main Street")

    def test_an_automatic_address_that_is_reserved_gets_a_number(self, full_db_conn):
        a = svc.create_outlet(full_db_conn, "Admin", "", "", "", "")
        assert svc.get_outlet(full_db_conn, a)["slug"] == "admin2"

    def test_renaming_an_outlet_keeps_its_address_but_it_can_be_changed_on_purpose(self, full_db_conn):
        a = svc.create_outlet(full_db_conn, "Tiffin Moksha", "Anna Nagar", "", "", "")
        svc.update_outlet(full_db_conn, a, "Tiffin Moksha Renamed", "Elsewhere", "", "", "", "", "")
        assert svc.get_outlet(full_db_conn, a)["slug"] == "tiffinmokshaannanagar"
        svc.update_outlet(full_db_conn, a, "Tiffin Moksha Renamed", "Elsewhere", "", "", "", "", "annanagar")
        assert svc.get_outlet(full_db_conn, a)["slug"] == "annanagar"
        with pytest.raises(ValueError, match="3 to 60"):
            svc.update_outlet(full_db_conn, a, "X", "", "", "", "", "", "a")
        assert svc.get_outlet(full_db_conn, a)["slug"] == "annanagar"

    def test_an_outlet_can_keep_its_own_address_when_saved_again(self, full_db_conn):
        a = svc.create_outlet(full_db_conn, "Tiffin Moksha", "Anna Nagar", "", "", "")
        svc.update_outlet(full_db_conn, a, "Tiffin Moksha", "Anna Nagar", "", "", "", "", "tiffinmokshaannanagar")
        assert svc.get_outlet(full_db_conn, a)["slug"] == "tiffinmokshaannanagar"

    def test_outlets_made_before_addresses_existed_get_one(self, full_db_conn):
        a = svc.create_outlet(full_db_conn, "Old Outlet", "Adyar", "", "", "")
        full_db_conn.execute("UPDATE Franchise SET slug = NULL WHERE id = ?", (a,))
        full_db_conn.commit()
        svc.ensure_schema(full_db_conn)
        assert svc.get_outlet(full_db_conn, a)["slug"] == "oldoutletadyar"

    def test_every_page_the_app_serves_is_reserved(self, full_app):
        first_segments = {rule.rule.strip("/").split("/")[0] for rule in full_app.url_map.iter_rules()
                          if not rule.rule.startswith("/<")}
        first_segments = {svc.slugify(seg) for seg in first_segments if seg}
        missing = {seg for seg in first_segments if seg not in svc.RESERVED_SLUGS}
        assert not missing, f"add to RESERVED_SLUGS in app/services/franchise.py: {missing}"

    def test_admin_sets_and_changes_addresses_from_setup(self, full_app, full_db_conn):
        client = _staff(full_app, full_db_conn, "ADMIN")
        html = _post(client, "/admin/franchise/outlets/create", name="Tiffin Moksha", location="5th Avenue, Anna Nagar",
                     slug="").get_data(as_text=True)
        assert "tiffinmoksha5thavenueannanagar" in html
        outlet = svc.list_outlets(full_db_conn)[0]
        html = _post(client, f"/admin/franchise/outlets/{outlet['id']}/update", name="Tiffin Moksha",
                     location="5th Avenue, Anna Nagar", slug="tiffinmokshaannanagar").get_data(as_text=True)
        assert "tiffinmokshaannanagar" in html
        assert svc.get_outlet(full_db_conn, outlet["id"])["slug"] == "tiffinmokshaannanagar"
        html = _post(client, f"/admin/franchise/outlets/{outlet['id']}/update", name="Tiffin Moksha", slug="admin").get_data(as_text=True)
        assert "used by the app" in html
        assert svc.get_outlet(full_db_conn, outlet["id"])["slug"] == "tiffinmokshaannanagar"

    def test_the_outlet_dashboard_opens_at_its_address_for_admin_and_manager(self, full_app, full_db_conn, branch_id, shipped):
        for client in (_staff(full_app, full_db_conn, "ADMIN"), _staff(full_app, full_db_conn, "MANAGER", branch_id)):
            resp = client.get(f"/{ANNA}")
            page = _text(client, f"/{ANNA}")
            assert resp.status_code == 200 and "Idli Batter" in page and "INV-0001" in page
            assert "Kesari" not in page and "T Nagar" not in page.split("Franchise outlet")[0]

    def test_admin_can_open_any_outlets_address(self, full_app, full_db_conn, shipped):
        page = _text(_staff(full_app, full_db_conn, "ADMIN"), f"/{TNAGAR}")
        assert "Kesari" in page and "Sambar" not in page and "Mala Foods" in page

    def test_picking_an_outlet_in_the_overview_goes_to_its_address(self, full_app, full_db_conn, shipped):
        admin = _staff(full_app, full_db_conn, "ADMIN")
        resp = admin.get(f"/shipments?franchiseId={shipped['tnagar']}&from=2026-12-01&to=2026-12-31")
        assert resp.status_code == 302 and resp.headers["Location"].endswith(f"/{TNAGAR}?from=2026-12-01&to=2026-12-31")
        assert admin.get("/shipments?franchiseId=").status_code == 200  # "All outlets"

    def test_a_franchisee_visiting_shipments_lands_on_their_own_address(self, full_app, full_db_conn, shipped):
        resp = _franchisee(full_app, full_db_conn, shipped["outlet"]).get("/shipments")
        assert resp.status_code == 302 and resp.headers["Location"].endswith(f"/{ANNA}")

    def test_a_franchisee_cannot_open_another_outlets_address(self, full_app, full_db_conn, shipped):
        resp = _franchisee(full_app, full_db_conn, shipped["outlet"]).get(f"/{TNAGAR}")
        assert resp.status_code == 302 and resp.headers["Location"].endswith("/shipments")

    def test_unknown_and_removed_addresses_are_a_404_for_staff(self, full_app, full_db_conn, shipped):
        admin = _staff(full_app, full_db_conn, "ADMIN")
        assert admin.get("/nosuchoutlet").status_code == 404
        svc.remove_outlet(full_db_conn, shipped["tnagar"])
        assert admin.get(f"/{TNAGAR}").status_code == 404

    def test_signed_out_visitors_are_sent_to_log_in(self, full_app, full_db_conn, shipped):
        resp = full_app.test_client().get(f"/{ANNA}")
        assert resp.status_code == 302 and "/login" in resp.headers["Location"]

    @pytest.mark.parametrize("role", ["KITCHEN", "STORE", "VIEWER", "DEPARTMENT_LEAD"])
    def test_other_staff_cannot_open_an_outlet_address(self, full_app, full_db_conn, branch_id, shipped, role):
        assert _staff(full_app, full_db_conn, role, branch_id).get(f"/{ANNA}").status_code == 302

    def test_an_address_that_starts_with_a_page_name_still_works(self, full_app, full_db_conn):
        """Prefix matching used to treat /adminfoods like /admin."""
        outlet = svc.create_outlet(full_db_conn, "Admin Foods", "", "", "", "")  # "adminfoods"
        dish = svc.create_dish(full_db_conn, outlet, "Rice", "10")
        franchisee = _franchisee(full_app, full_db_conn, outlet)
        resp = franchisee.get("/adminfoods")
        assert svc.get_outlet(full_db_conn, outlet)["slug"] == "adminfoods" and resp.status_code == 200
        assert "Rice" in _text(franchisee, "/adminfoods")
        assert _staff(full_app, full_db_conn, "STORE").get("/adminfoods").status_code == 302  # staff rules unchanged
        assert dish

    def test_existing_pages_are_not_shadowed_by_the_address_route(self, full_app, full_db_conn, shipped):
        admin = _staff(full_app, full_db_conn, "ADMIN")
        for path, marker in (("/dashboard", "Period"), ("/admin", "Franchise Setup"), ("/franchise", "Franchise Transfer"),
                             ("/tracker", "Tracker")):
            assert marker in admin.get(path).get_data(as_text=True), path


def test_day_by_day_splits_food_from_utility_and_groceries(full_app, full_db_conn, setup_data, shipped):  # noqa: F811
    outlet = setup_data["tnagar"]
    cylinder = svc.create_dish(full_db_conn, outlet, "Cylinder", "1000", kind=svc.KIND_GROCERY)
    user = make_user(full_db_conn, "ADMIN", None)[0]
    shipment = svc.list_shipments(full_db_conn)[0]["id"]
    svc.create_invoice(full_db_conn, user, outlet, shipment, today_key(), "5", {cylinder: "2"})
    client = _staff(full_app, full_db_conn, "ADMIN")
    page = _text(client, f"/{svc.get_outlet(full_db_conn, outlet)['slug']}")
    day = page.split("Day by day", 1)[1]
    assert "Split of total" in day and "Food subtotal" in day and "Utility and groceries subtotal" in day
    assert "Utility and groceries: \u20b92,100.00" in day  # 2 x 1000 + 5% GST


def test_filtering_by_items_changes_the_cards_and_invoices_themselves(full_app, full_db_conn, setup_data, shipped):  # noqa: F811
    outlet = setup_data["tnagar"]
    cylinder = svc.create_dish(full_db_conn, outlet, "Cylinder", "1000", kind=svc.KIND_GROCERY)
    user = make_user(full_db_conn, "ADMIN", None)[0]
    shipment = svc.list_shipments(full_db_conn)[0]["id"]
    svc.create_invoice(full_db_conn, user, outlet, shipment, today_key(), "5", {cylinder: "2"})
    client = _staff(full_app, full_db_conn, "ADMIN")
    slug = svc.get_outlet(full_db_conn, outlet)["slug"]
    today = today_key()
    url = f"/{slug}?from={today}&to={today}"

    everything = _text(client, url)
    assert "Total spend (with GST) \u20b92,700.00" in everything and "Shipments / Invoices 2 " in everything
    assert "Showing only" not in everything and "Selected items" not in everything
    assert re.search(r'<details class="card day-card" id="day-[0-9-]+">', client.get(url).get_data(as_text=True))  # closed

    one = _text(client, url + "&item=cylinder")                       # capitals don't matter
    assert "Total spend (with GST) \u20b92,100.00" in one and "Shipments / Invoices 1 " in one
    assert "Food cost (with GST) \u20b90.00" in one and "Before GST \u20b92,000.00" in one
    assert "Total of ticked items \u20b92,100.00" in one and "Showing: cylinder" in one
    assert "View full invoice" in one and "View full invoice" not in everything
    assert "Kg / Qty sent 2 " in one                                  # a grocery item's quantity shows too
    html = client.get(url + "&item=Cylinder").get_data(as_text=True)
    assert '<tr class="is-picked"><td>Cylinder</td>' in html and 'aria-label="Remove Cylinder"' in html

    two = _text(client, url + "&item=Cylinder&item=Kesari")
    assert "Cylinder 2 Item-wise" not in two and "Item-wise (2) Kesari 2 kg Cylinder 2 " in two
    assert "2 kg + 2" in two                                          # day by day: dish kg and the other quantity
    mixed = client.get(url + "&item=Cylinder&item=Kesari").get_data(as_text=True)
    remove = re.search(r'href="([^"]+)" aria-label="Remove Cylinder"', mixed).group(1)
    assert "item=Kesari" in remove and "item=Cylinder" not in remove
    assert re.search(r'id="day-[0-9-]+" open>', client.get(url + "&item=Cylinder").get_data(as_text=True))

    none = _text(client, url + "&item=Nothing")
    assert "None of the ticked items were sent" in none and "Shipments / Invoices 0 " in none

    # picking the outlet in the filter keeps the ticked items on the outlet's own address
    moved = client.get(f"/shipments?franchiseId={outlet}&from={today}&to={today}&item=Cylinder&item=Kesari")
    assert moved.status_code == 302
    assert "item=Cylinder" in moved.headers["Location"] and "item=Kesari" in moved.headers["Location"]
    assert svc.shipment_days(full_db_conn, outlet, today, today)["total"] == 2700.0   # nothing saved changed


def test_a_franchisee_can_only_filter_their_own_items(full_app, full_db_conn, setup_data, shipped):  # noqa: F811
    client = _franchisee(full_app, full_db_conn, setup_data["tnagar"])
    page = _text(client, f"/shipments?item=Kesari&item=Sambar")
    assert "Total spend (with GST) \u20b9600.00" in page and "Shipments / Invoices 1 " in page


def test_view_full_invoice_shows_every_item_on_the_same_page(full_app, full_db_conn, setup_data):  # noqa: F811
    d, today = setup_data, today_key()
    _make_invoice(full_db_conn, d, date=today, gst="5", idli="10", sambar="4")      # 2000 + 602
    client = _staff(full_app, full_db_conn, "ADMIN")
    slug = svc.get_outlet(full_db_conn, d["outlet"])["slug"]
    sambar = next(x["name"] for x in svc.list_dishes(full_db_conn, d["outlet"]) if "ambar" in x["name"])
    html = client.get(f"/{slug}?from={today}&to={today}&item={sambar}").get_data(as_text=True)
    day = html.split("Day by day", 1)[1]
    ticked, full = day.split('<details class="full-invoice">', 1)
    ticked = ticked.split('class="card day-card"', 1)[1]
    full = full.split("</details>", 1)[0]
    assert sambar in ticked and "Idl" not in ticked and "632.10" in ticked      # 602 + 5%
    assert sambar in full and "Idl" in full and "2,732.10" in full
    assert "target=" not in full                                                 # no new tab or window
