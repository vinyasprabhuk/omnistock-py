"""Franchise Transfer: admin setup (outlets with GST numbers, each outlet's own
dishes and food cost, shipments), the transfer page that prices kg entries and
generates a SHIPPED invoice, the payment status and unpaid summary, and editing
an invoice by removing or adding items."""
from __future__ import annotations

import uuid

import pytest

from app.dates import shift_date_key, today_key
from app.services import franchise as svc
from tests.conftest import csrf_token, login, make_user

GSTIN = "33ABCDE1234F1Z5"
OTHER_GSTIN = "29AAAAA0000A1Z5"


def _client(full_app, conn, role="ADMIN", branch_id=None):
    client = full_app.test_client()
    _, username, password = make_user(conn, role, branch_id)
    login(client, username, password)
    return client


def _post(client, url, **data):
    return client.post(url, data={"_csrf_token": csrf_token(client), **data}, follow_redirects=True)


@pytest.fixture()
def setup_data(full_db_conn):
    """Two outlets with their own dish lists: Anna Nagar pays 200/kg for Idli Batter
    and 150.5 for Sambar; T Nagar pays 180/kg for Idli Batter and has Kesari too."""
    conn = full_db_conn
    anna = svc.create_outlet(conn, "Anna Nagar", "Chennai", "Ravi", "Moksha Foods LLP", "9840012345", GSTIN)
    tnag = svc.create_outlet(conn, "T Nagar", "Chennai South", "Mala", "Mala Foods", "9000000001")
    d = {
        "outlet": anna, "tnagar": tnag,
        "idli": svc.create_dish(conn, anna, "Idli Batter", "200"),
        "sambar": svc.create_dish(conn, anna, "Sambar", "150.5"),
        "t_idli": svc.create_dish(conn, tnag, "Idli Batter", "180"),
        "t_kesari": svc.create_dish(conn, tnag, "Kesari", "300"),
        "morning": svc.create_shipment(conn, "Morning Shipment"),
        "evening": svc.create_shipment(conn, "Evening Shipment"),
    }
    return d


def _transfer(client, d, gst="0", shipment="morning", outlet="outlet", date="2026-12-08", **kgs):
    data = {"franchiseId": d[outlet], "shipmentId": d[shipment], "invoiceDate": date, "gst": gst}
    data.update({f"kg_{d[k]}": v for k, v in kgs.items()})
    return _post(client, "/franchise/transfer", **data)


def _invoices(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM FranchiseInvoice ORDER BY invoiceNumber")]


def _make_invoice(conn, d, **kw):
    """Straight through the service, for tests that are about something after the transfer."""
    kw.setdefault("shipment", "morning")
    return svc.create_invoice(conn, None, d["outlet"], d[kw.pop("shipment")], kw.pop("date", today_key()),
                              kw.pop("gst", "0"), {d[k]: v for k, v in kw.items()})


class TestAdminSetup:
    def test_admin_adds_edits_and_removes_an_outlet_with_a_gst_number(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        html = _post(client, "/admin/franchise/outlets/create", name="T Nagar", location="Chennai", ownerName="Mala",
                     companyName="Mala Foods", phone="9000000001", gstNumber=GSTIN.lower()).get_data(as_text=True)
        assert "Franchise outlet added" in html and "Mala Foods" in html and GSTIN in html
        outlet = dict(full_db_conn.execute("SELECT * FROM Franchise WHERE name = 'T Nagar'").fetchone())
        assert (outlet["location"], outlet["ownerName"], outlet["companyName"], outlet["phone"], outlet["gstNumber"]) == (
            "Chennai", "Mala", "Mala Foods", "9000000001", GSTIN)

        _post(client, f"/admin/franchise/outlets/{outlet['id']}/update", name="T Nagar 2", location="Chennai South",
              ownerName="Mala K", companyName="Mala Foods", phone="9000000002", gstNumber=OTHER_GSTIN)
        row = full_db_conn.execute("SELECT name, location, ownerName, phone, gstNumber FROM Franchise WHERE id = ?", (outlet["id"],)).fetchone()
        assert tuple(row) == ("T Nagar 2", "Chennai South", "Mala K", "9000000002", OTHER_GSTIN)

        html = _post(client, f"/admin/franchise/outlets/{outlet['id']}/delete").get_data(as_text=True)
        assert "T Nagar 2 removed" in html
        assert all(o["id"] != outlet["id"] for o in svc.list_outlets(full_db_conn))

    def test_outlet_name_is_required(self, full_app, full_db_conn):
        html = _post(_client(full_app, full_db_conn), "/admin/franchise/outlets/create", name="  ").get_data(as_text=True)
        assert "Outlet name is required" in html
        assert svc.list_outlets(full_db_conn) == []

    @pytest.mark.parametrize("bad", ["12345", "33ABCDE1234F1Z", "33ABCDE1234F1Z55", "XXABCDE1234F1Z5", "33ABCDE1234F1X5"])
    def test_a_malformed_gst_number_is_refused(self, full_app, full_db_conn, bad):
        html = _post(_client(full_app, full_db_conn), "/admin/franchise/outlets/create", name="Bad GST",
                     gstNumber=bad).get_data(as_text=True)
        assert "15 characters" in html
        assert svc.list_outlets(full_db_conn) == []

    def test_gst_number_is_optional_for_an_outlet(self, full_app, full_db_conn):
        _post(_client(full_app, full_db_conn), "/admin/franchise/outlets/create", name="No GST Outlet")
        assert svc.list_outlets(full_db_conn)[0]["gstNumber"] == ""

    def test_your_own_gst_number_is_saved_validated_and_cleared(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        assert "saved" in _post(client, "/admin/franchise/business", gstNumber=GSTIN).get_data(as_text=True)
        assert svc.get_supplier_gstin(full_db_conn) == GSTIN
        assert "15 characters" in _post(client, "/admin/franchise/business", gstNumber="nope").get_data(as_text=True)
        assert svc.get_supplier_gstin(full_db_conn) == GSTIN
        assert "cleared" in _post(client, "/admin/franchise/business", gstNumber="").get_data(as_text=True)
        assert svc.get_supplier_gstin(full_db_conn) == ""

    def test_each_outlet_has_its_own_dishes_and_costs(self, full_app, full_db_conn, setup_data):
        d = setup_data
        assert [(x["name"], x["costPerKg"]) for x in svc.list_dishes(full_db_conn, d["outlet"])] == [
            ("Idli Batter", 200), ("Sambar", 150.5)]
        assert [(x["name"], x["costPerKg"]) for x in svc.list_dishes(full_db_conn, d["tnagar"])] == [
            ("Idli Batter", 180), ("Kesari", 300)]

    def test_dish_cost_is_editable_per_outlet_and_validated(self, full_app, full_db_conn, setup_data):
        d = setup_data
        client = _client(full_app, full_db_conn)
        _post(client, f"/admin/franchise/dishes/{d['t_idli']}/update", franchiseId=d["tnagar"], name="Idli Batter", costPerKg="195.75")
        assert svc.list_dishes(full_db_conn, d["tnagar"])[0]["costPerKg"] == 195.75
        assert svc.list_dishes(full_db_conn, d["outlet"])[0]["costPerKg"] == 200  # the other outlet is untouched

        for bad in ("", "abc", "-5", "nan"):
            html = _post(client, f"/admin/franchise/dishes/{d['t_idli']}/update", franchiseId=d["tnagar"],
                         name="Idli Batter", costPerKg=bad).get_data(as_text=True)
            assert "Food cost per kg" in html
        assert svc.list_dishes(full_db_conn, d["tnagar"])[0]["costPerKg"] == 195.75

    def test_dish_is_added_to_the_chosen_outlet_only(self, full_app, full_db_conn, setup_data):
        d = setup_data
        _post(_client(full_app, full_db_conn), "/admin/franchise/dishes/create", franchiseId=d["outlet"], name="Pongal", costPerKg="120")
        assert "Pongal" in [x["name"] for x in svc.list_dishes(full_db_conn, d["outlet"])]
        assert "Pongal" not in [x["name"] for x in svc.list_dishes(full_db_conn, d["tnagar"])]

    def test_dish_needs_an_outlet(self, full_app, full_db_conn):
        html = _post(_client(full_app, full_db_conn), "/admin/franchise/dishes/create", franchiseId="", name="Pongal",
                     costPerKg="1").get_data(as_text=True)
        assert "Choose a franchise outlet" in html

    def test_the_same_dish_name_can_exist_for_two_outlets_but_not_twice_for_one(self, full_app, full_db_conn, setup_data):
        d = setup_data
        html = _post(_client(full_app, full_db_conn), "/admin/franchise/dishes/create", franchiseId=d["outlet"],
                     name="idli batter", costPerKg="90").get_data(as_text=True)
        assert "already in this outlet" in html
        assert len(svc.list_dishes(full_db_conn, d["outlet"])) == 2

    def test_a_new_outlet_can_start_with_another_outlets_dishes_and_costs(self, full_app, full_db_conn, setup_data):
        d = setup_data
        _post(_client(full_app, full_db_conn), "/admin/franchise/outlets/create", name="Adyar", copyDishesFrom=d["outlet"])
        adyar = [o for o in svc.list_outlets(full_db_conn) if o["name"] == "Adyar"][0]
        assert [(x["name"], x["costPerKg"]) for x in svc.list_dishes(full_db_conn, adyar["id"])] == [
            ("Idli Batter", 200), ("Sambar", 150.5)]
        # copies, not links: changing one outlet's cost leaves the other alone
        svc.update_dish(full_db_conn, svc.list_dishes(full_db_conn, adyar["id"])[0]["id"], "Idli Batter", "210")
        assert svc.list_dishes(full_db_conn, d["outlet"])[0]["costPerKg"] == 200

    def test_copy_dishes_into_an_existing_outlet_skips_names_it_has(self, full_app, full_db_conn, setup_data):
        d = setup_data
        html = _post(_client(full_app, full_db_conn), f"/admin/franchise/outlets/{d['tnagar']}/copy-dishes",
                     sourceId=d["outlet"]).get_data(as_text=True)
        assert "Copied 1 dish" in html  # Sambar; T Nagar already has Idli Batter at its own cost
        costs = {x["name"]: x["costPerKg"] for x in svc.list_dishes(full_db_conn, d["tnagar"])}
        assert costs == {"Idli Batter": 180, "Kesari": 300, "Sambar": 150.5}

    def test_shipments_can_be_added_renamed_and_removed(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        _post(client, "/admin/franchise/shipments/create", name="Morning Shipment")
        _post(client, "/admin/franchise/shipments/create", name="Evening Shipment")
        assert [s["name"] for s in svc.list_shipments(full_db_conn)] == ["Morning Shipment", "Evening Shipment"]
        assert "already exists" in _post(client, "/admin/franchise/shipments/create", name="MORNING shipment").get_data(as_text=True)
        first = svc.list_shipments(full_db_conn)[0]
        _post(client, f"/admin/franchise/shipments/{first['id']}/update", name="Early Morning")
        _post(client, f"/admin/franchise/shipments/{first['id']}/delete")
        assert [s["name"] for s in svc.list_shipments(full_db_conn)] == ["Evening Shipment"]

    def test_setup_page_lists_what_was_configured(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        html = client.get(f"/admin/franchise?outletId={setup_data['outlet']}").get_data(as_text=True)
        for text in ("Anna Nagar", "Moksha Foods LLP", GSTIN, "Idli Batter", "150.50", "Morning Shipment", "Evening Shipment"):
            assert text in html
        assert "Kesari" not in html  # that dish belongs to the other outlet
        assert "Kesari" in client.get(f"/admin/franchise?outletId={setup_data['tnagar']}").get_data(as_text=True)

    def test_hub_links_to_franchise_setup(self, full_app, full_db_conn):
        assert "/admin/franchise" in _client(full_app, full_db_conn).get("/admin").get_data(as_text=True)

    def test_only_admin_reaches_setup(self, full_app, full_db_conn, branch_id, setup_data):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        assert manager.get("/admin/franchise").status_code == 302
        _post(manager, "/admin/franchise/dishes/create", franchiseId=setup_data["outlet"], name="Sneaky", costPerKg="1")
        assert "Sneaky" not in [x["name"] for x in svc.list_dishes(full_db_conn, setup_data["outlet"])]


class TestTransferPage:
    def test_choosing_an_outlet_shows_that_outlets_dishes_and_costs(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        html = client.get(f"/franchise?franchiseId={setup_data['outlet']}").get_data(as_text=True)
        for text in ("Idli Batter", "Sambar", "Morning Shipment", "Evening Shipment", "Anna Nagar",
                     "No GST", "5%", "18%", "Transfer &amp; Generate Invoice", "200.00", "150.50"):
            assert text in html
        assert "Kesari" not in html and "180.00" not in html
        html = client.get(f"/franchise?franchiseId={setup_data['tnagar']}").get_data(as_text=True)
        assert "Kesari" in html and "180.00" in html and "Sambar" not in html

    def test_no_dishes_are_shown_until_an_outlet_is_chosen(self, full_app, full_db_conn, setup_data):
        html = _client(full_app, full_db_conn).get("/franchise").get_data(as_text=True)
        assert "Choose an outlet" in html and "Transfer &amp; Generate Invoice" not in html and "Idli Batter" not in html

    def test_an_outlet_without_dishes_points_to_setup(self, full_app, full_db_conn, setup_data):
        empty = svc.create_outlet(full_db_conn, "Empty Outlet", "", "", "", "")
        html = _client(full_app, full_db_conn).get(f"/franchise?franchiseId={empty}").get_data(as_text=True)
        assert "has no dishes or items set up yet" in html and "Transfer &amp; Generate Invoice" not in html

    def test_asks_for_setup_when_nothing_is_configured(self, full_app, full_db_conn):
        html = _client(full_app, full_db_conn).get("/franchise").get_data(as_text=True)
        assert "Finish the setup first" in html and "Transfer &amp; Generate Invoice" not in html

    def test_manager_can_use_it_but_kitchen_and_store_cannot(self, full_app, full_db_conn, branch_id):
        assert _client(full_app, full_db_conn, "MANAGER", branch_id).get("/franchise").status_code == 200
        for role in ("KITCHEN", "STORE", "VIEWER"):
            assert _client(full_app, full_db_conn, role, branch_id).get("/franchise").status_code == 302

    def test_nav_has_the_tab_for_admin(self, full_app, full_db_conn):
        html = _client(full_app, full_db_conn).get("/tracker").get_data(as_text=True)
        assert 'href="/franchise"' in html and "Franchise Transfer" in html


class TestGenerateInvoice:
    def test_prices_the_kg_from_the_outlets_own_cost_and_marks_it_shipped_unpaid(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        html = _transfer(client, setup_data, idli="2.5", sambar="4").get_data(as_text=True)
        assert "Invoice INV-0001 generated: Shipped, Unpaid" in html
        (inv,) = _invoices(full_db_conn)
        assert (inv["status"], inv["paymentStatus"], inv["paidOn"]) == ("SHIPPED", "UNPAID", None)
        assert inv["invoiceNumber"] == "INV-0001" and inv["franchiseName"] == "Anna Nagar"
        assert inv["shipmentName"] == "Morning Shipment"
        assert (inv["subtotal"], inv["gstAmount"], inv["total"]) == (1102, 0, 1102)
        lines = svc.get_invoice(full_db_conn, inv["id"])["lines"]
        assert [(l["dishName"], l["qtyKg"], l["ratePerKg"], l["amount"]) for l in lines] == [
            ("Idli Batter", 2.5, 200, 500), ("Sambar", 4, 150.5, 602)]

    def test_another_outlet_is_charged_its_own_rate_for_the_same_dish(self, full_app, full_db_conn, setup_data):
        _transfer(_client(full_app, full_db_conn), setup_data, outlet="tnagar", t_idli="10")
        (inv,) = _invoices(full_db_conn)
        assert inv["franchiseName"] == "T Nagar" and inv["total"] == 1800

    def test_a_dish_from_another_outlets_list_is_refused(self, full_app, full_db_conn, setup_data):
        html = _transfer(_client(full_app, full_db_conn), setup_data, t_kesari="1").get_data(as_text=True)  # sent to Anna Nagar
        assert "not in this outlet" in html and _invoices(full_db_conn) == []

    @pytest.mark.parametrize("gst,expected_gst", [("0", 0), ("5", 55.1), ("18", 198.36)])
    def test_gst_choices(self, full_app, full_db_conn, setup_data, gst, expected_gst):
        _transfer(_client(full_app, full_db_conn), setup_data, gst=gst, idli="2.5", sambar="4")
        (inv,) = _invoices(full_db_conn)
        assert inv["gstRate"] == int(gst) and inv["gstAmount"] == expected_gst
        assert inv["total"] == round(1102 + expected_gst, 2)

    def test_evening_shipment_is_recorded_and_numbers_count_up(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        _transfer(client, setup_data, shipment="morning", idli="1")
        _transfer(client, setup_data, shipment="evening", sambar="2")
        first, second = _invoices(full_db_conn)
        assert (first["invoiceNumber"], first["shipmentName"]) == ("INV-0001", "Morning Shipment")
        assert (second["invoiceNumber"], second["shipmentName"]) == ("INV-0002", "Evening Shipment")

    def test_blank_and_zero_dishes_are_left_off(self, full_app, full_db_conn, setup_data):
        _transfer(_client(full_app, full_db_conn), setup_data, idli="3", sambar="0")
        (inv,) = _invoices(full_db_conn)
        assert [l["dishName"] for l in svc.get_invoice(full_db_conn, inv["id"])["lines"]] == ["Idli Batter"]

    @pytest.mark.parametrize("bad", ["abc", "-2", "nan", "1000000"])
    def test_bad_kg_is_refused_and_nothing_is_created(self, full_app, full_db_conn, setup_data, bad):
        html = _transfer(_client(full_app, full_db_conn), setup_data, idli=bad).get_data(as_text=True)
        assert "Quantity must be a number" in html
        assert _invoices(full_db_conn) == []

    def test_needs_at_least_one_kg(self, full_app, full_db_conn, setup_data):
        html = _transfer(_client(full_app, full_db_conn), setup_data).get_data(as_text=True)
        assert "Enter a quantity for at least one item" in html and _invoices(full_db_conn) == []

    def test_needs_a_real_outlet_shipment_gst_and_date(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        base = {"franchiseId": setup_data["outlet"], "shipmentId": setup_data["morning"], "invoiceDate": "2026-12-08",
                "gst": "0", f"kg_{setup_data['idli']}": "1"}
        for field, bad, message in (("franchiseId", "nope", "Choose a franchise outlet"),
                                    ("shipmentId", "nope", "Choose a shipment"),
                                    ("gst", "12", "Choose No GST, 5% or 18%"),
                                    ("invoiceDate", "2026-13-45", "valid date")):
            html = _post(client, "/franchise/transfer", **{**base, field: bad}).get_data(as_text=True)
            assert message in html
        assert _invoices(full_db_conn) == []

    def test_invoice_page_shows_both_gst_numbers_outlet_details_lines_and_total(self, full_app, full_db_conn, setup_data):
        svc.set_supplier_gstin(full_db_conn, OTHER_GSTIN)
        client = _client(full_app, full_db_conn)
        html = _transfer(client, setup_data, gst="5", idli="2.5", sambar="4").get_data(as_text=True)
        for text in ("INV-0001", "Shipped", "Unpaid", "Anna Nagar", "Moksha Foods LLP", "Chennai", "Ravi", "9840012345",
                     f"GST No: {GSTIN}", f"GST No: {OTHER_GSTIN}", "Idli Batter", "Sambar", "500.00", "602.00",
                     "1,102.00", "55.10", "1,157.10", "Morning Shipment"):
            assert text in html

    def test_later_setup_changes_do_not_rewrite_an_existing_invoice(self, full_app, full_db_conn, setup_data):
        d = setup_data
        svc.set_supplier_gstin(full_db_conn, GSTIN)
        _transfer(_client(full_app, full_db_conn), d, idli="2")
        svc.update_dish(full_db_conn, d["idli"], "Idli Batter", "999")
        svc.update_outlet(full_db_conn, d["outlet"], "Renamed", "", "", "", "", OTHER_GSTIN)
        svc.set_supplier_gstin(full_db_conn, OTHER_GSTIN)
        (inv,) = _invoices(full_db_conn)
        assert inv["total"] == 400 and inv["franchiseName"] == "Anna Nagar"
        assert (inv["franchiseGstNumber"], inv["supplierGstNumber"]) == (GSTIN, GSTIN)
        assert svc.get_invoice(full_db_conn, inv["id"])["lines"][0]["ratePerKg"] == 200


class TestPayment:
    def test_mark_paid_records_the_date_and_unpaid_undoes_it(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        inv_id = _make_invoice(full_db_conn, setup_data, idli="2")
        html = _post(client, f"/franchise/invoices/{inv_id}/paid", paidOn="2026-12-10").get_data(as_text=True)
        assert "marked paid" in html and "Payment received on 2026-12-10" in html
        row = full_db_conn.execute("SELECT paymentStatus, paidOn FROM FranchiseInvoice WHERE id = ?", (inv_id,)).fetchone()
        assert tuple(row) == ("PAID", "2026-12-10")

        html = _post(client, f"/franchise/invoices/{inv_id}/unpaid").get_data(as_text=True)
        assert "marked unpaid" in html and "Waiting for payment" in html
        row = full_db_conn.execute("SELECT paymentStatus, paidOn FROM FranchiseInvoice WHERE id = ?", (inv_id,)).fetchone()
        assert tuple(row) == ("UNPAID", None)

    def test_paid_on_defaults_to_today_and_a_bad_date_is_refused(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        inv_id = _make_invoice(full_db_conn, setup_data, idli="2")
        assert "valid date" in _post(client, f"/franchise/invoices/{inv_id}/paid", paidOn="31-02-2026").get_data(as_text=True)
        assert svc.get_invoice(full_db_conn, inv_id)["paymentStatus"] == "UNPAID"
        _post(client, f"/franchise/invoices/{inv_id}/paid", paidOn="")
        assert svc.get_invoice(full_db_conn, inv_id)["paidOn"] == today_key()

    def test_unknown_invoice_is_a_404(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        assert client.post("/franchise/invoices/nope/paid", data={"_csrf_token": csrf_token(client)}).status_code == 404
        assert client.post("/franchise/invoices/nope/unpaid", data={"_csrf_token": csrf_token(client)}).status_code == 404

    def test_the_invoice_shows_how_many_days_it_has_been_unpaid(self, full_app, full_db_conn, setup_data):
        inv_id = _make_invoice(full_db_conn, setup_data, idli="2", date=shift_date_key(today_key(), -5))
        html = _client(full_app, full_db_conn).get(f"/franchise/invoices/{inv_id}").get_data(as_text=True)
        assert "5 days since the invoice date" in html and "Mark as paid" in html

    def test_summary_counts_unpaid_of_total_within_the_window(self, full_app, full_db_conn, setup_data):
        d = setup_data
        today = today_key()
        _make_invoice(full_db_conn, d, idli="1", date=shift_date_key(today, -2))              # 200, unpaid
        paid = _make_invoice(full_db_conn, d, idli="2", date=shift_date_key(today, -3))       # 400, paid
        _make_invoice(full_db_conn, d, idli="3", date=shift_date_key(today, -10))             # 600, unpaid, oldest in 30d
        _make_invoice(full_db_conn, d, idli="4", date=shift_date_key(today, -45))             # 800, unpaid, outside 30d
        svc.mark_paid(full_db_conn, paid, today)

        s30 = svc.payment_summary(full_db_conn, 30)
        assert (s30["total"], s30["unpaid"], s30["paid"], s30["unpaidAmount"], s30["oldestUnpaidDays"]) == (3, 2, 1, 800, 10)
        s7 = svc.payment_summary(full_db_conn, 7)
        assert (s7["total"], s7["unpaid"], s7["unpaidAmount"], s7["oldestUnpaidDays"]) == (2, 1, 200, 2)
        sall = svc.payment_summary(full_db_conn, None)
        assert (sall["total"], sall["unpaid"], sall["unpaidAmount"], sall["oldestUnpaidDays"]) == (4, 3, 1600, 45)

    def test_summary_with_nothing_unpaid_or_no_invoices(self, full_db_conn, setup_data):
        empty = svc.payment_summary(full_db_conn, 30)
        assert (empty["total"], empty["unpaid"], empty["oldestUnpaidDays"]) == (0, 0, None)
        inv = _make_invoice(full_db_conn, setup_data, idli="1")
        svc.mark_paid(full_db_conn, inv)
        done = svc.payment_summary(full_db_conn, 30)
        assert (done["total"], done["unpaid"], done["oldestUnpaidDays"]) == (1, 0, None)

    def test_page_shows_the_summary_and_the_look_back_choice(self, full_app, full_db_conn, setup_data):
        d = setup_data
        today = today_key()
        _make_invoice(full_db_conn, d, idli="1", date=shift_date_key(today, -2))
        _make_invoice(full_db_conn, d, idli="3", date=shift_date_key(today, -10))
        client = _client(full_app, full_db_conn)

        def page(url):
            return " ".join(client.get(url).get_data(as_text=True).split())  # the browser collapses whitespace too

        html = page("/franchise")
        assert "2 unpaid</strong> of 2 invoices in the last 30 days" in html
        assert "800.00 waiting to be received" in html and "oldest unpaid for 10 days" in html
        assert "of 1 invoice in the last 7 days" in page("/franchise?days=7")
        assert "of 2 invoices in total" in page("/franchise?days=all")
        assert "in the last 30 days" in page("/franchise?days=bogus")

    def test_list_shows_payment_status_and_filters(self, full_app, full_db_conn, setup_data):
        d = setup_data
        a = _make_invoice(full_db_conn, d, idli="1", date=shift_date_key(today_key(), -4))
        b = _make_invoice(full_db_conn, d, idli="2")
        svc.mark_paid(full_db_conn, b, today_key())
        client = _client(full_app, full_db_conn)
        html = client.get("/franchise").get_data(as_text=True)
        assert "Unpaid &middot; 4d" in html and f"Paid {today_key()}" in html
        only_unpaid = client.get("/franchise?payment=UNPAID").get_data(as_text=True)
        assert f"/franchise/invoices/{a}" in only_unpaid and f"/franchise/invoices/{b}" not in only_unpaid
        only_paid = client.get("/franchise?payment=PAID").get_data(as_text=True)
        assert f"/franchise/invoices/{b}" in only_paid and f"/franchise/invoices/{a}" not in only_paid


class TestEditInvoice:
    def _line(self, conn, inv_id, name):
        return [l for l in svc.get_invoice(conn, inv_id)["lines"] if l["dishName"] == name][0]

    def test_edit_page_shows_lines_to_remove_and_other_dishes_of_the_same_outlet_to_add(self, full_app, full_db_conn, setup_data):
        inv_id = _make_invoice(full_db_conn, setup_data, idli="2")
        html = _client(full_app, full_db_conn).get(f"/franchise/invoices/{inv_id}/edit").get_data(as_text=True)
        assert "Idli Batter" in html and "Remove" in html and "Sambar" in html and "add" in html
        assert "Kesari" not in html  # belongs to the other outlet

    def test_quantity_and_rate_of_existing_lines_cannot_be_edited(self, full_app, full_db_conn, setup_data):
        inv_id = _make_invoice(full_db_conn, setup_data, idli="2")
        html = _client(full_app, full_db_conn).get(f"/franchise/invoices/{inv_id}/edit").get_data(as_text=True)
        line = self._line(full_db_conn, inv_id, "Idli Batter")
        assert f'name="kg_{line["id"]}"' not in html

    def test_remove_an_item_and_totals_follow(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        inv_id = _make_invoice(full_db_conn, setup_data, gst="5", idli="2.5", sambar="4")
        sambar = self._line(full_db_conn, inv_id, "Sambar")
        html = _post(client, f"/franchise/invoices/{inv_id}/edit", gst="5", **{f"remove_{sambar['id']}": "on"}).get_data(as_text=True)
        assert "updated" in html
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert [l["dishName"] for l in inv["lines"]] == ["Idli Batter"]
        assert (inv["subtotal"], inv["gstAmount"], inv["total"]) == (500, 25, 525)
        assert (inv["status"], inv["paymentStatus"]) == ("SHIPPED", "UNPAID")

    def test_add_a_dish_at_todays_cost_and_old_lines_keep_their_rate(self, full_app, full_db_conn, setup_data):
        d = setup_data
        client = _client(full_app, full_db_conn)
        inv_id = _make_invoice(full_db_conn, d, idli="2")
        svc.update_dish(full_db_conn, d["idli"], "Idli Batter", "999")
        svc.update_dish(full_db_conn, d["sambar"], "Sambar", "160")
        _post(client, f"/franchise/invoices/{inv_id}/edit", gst="0", **{f"add_{d['sambar']}": "2"})
        inv = svc.get_invoice(full_db_conn, inv_id)
        rates = {l["dishName"]: (l["qtyKg"], l["ratePerKg"]) for l in inv["lines"]}
        assert rates == {"Idli Batter": (2, 200), "Sambar": (2, 160)}
        assert inv["total"] == 400 + 320

    def test_gst_can_be_changed_while_editing(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        inv_id = _make_invoice(full_db_conn, setup_data, idli="5")
        _post(client, f"/franchise/invoices/{inv_id}/edit", gst="18")
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert (inv["gstRate"], inv["gstAmount"], inv["total"]) == (18, 180, 1180)

    def test_the_date_can_be_changed_but_not_the_shipment(self, full_app, full_db_conn, setup_data):
        d = setup_data
        client = _client(full_app, full_db_conn)
        inv_id = _make_invoice(full_db_conn, d, idli="2", date="2026-12-08")
        html = client.get(f"/franchise/invoices/{inv_id}/edit").get_data(as_text=True)
        assert 'name="invoiceDate" value="2026-12-08"' in html and 'name="shipmentId"' not in html
        _post(client, f"/franchise/invoices/{inv_id}/edit", gst="0", invoiceDate="2026-12-02", shipmentId=d["evening"])
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert (inv["shipmentName"], inv["invoiceDate"]) == ("Morning Shipment", "2026-12-02")

    def test_a_blank_date_keeps_the_current_one_and_a_bad_one_changes_nothing(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        inv_id = _make_invoice(full_db_conn, setup_data, idli="2", date="2026-12-08")
        _post(client, f"/franchise/invoices/{inv_id}/edit", gst="5", invoiceDate="")
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert (inv["invoiceDate"], inv["gstRate"]) == ("2026-12-08", 5)
        html = _post(client, f"/franchise/invoices/{inv_id}/edit", gst="18", invoiceDate="2026-13-40").get_data(as_text=True)
        assert "valid date" in html
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert (inv["invoiceDate"], inv["gstRate"]) == ("2026-12-08", 5)

    def test_changing_the_date_moves_it_on_the_dashboard_and_in_the_unpaid_age(self, full_app, full_db_conn, setup_data):
        inv_id = _make_invoice(full_db_conn, setup_data, idli="2", date=today_key())
        assert svc.get_invoice(full_db_conn, inv_id)["daysUnpaid"] == 0
        svc.update_invoice(full_db_conn, inv_id, "0", set(), {}, shift_date_key(today_key(), -6))
        assert svc.get_invoice(full_db_conn, inv_id)["daysUnpaid"] == 6
        days = svc.shipment_days(full_db_conn, setup_data["outlet"], shift_date_key(today_key(), -6), shift_date_key(today_key(), -6))
        assert days["invoiceCount"] == 1 and days["days"][0]["date"] == shift_date_key(today_key(), -6)

    def test_changing_the_quantity_of_an_item_reprices_it_at_the_same_rate(self, full_app, full_db_conn, setup_data):
        inv_id = _make_invoice(full_db_conn, setup_data, idli="5")
        before = svc.get_invoice(full_db_conn, inv_id)
        line = before["lines"][0]
        client = _client(full_app, full_db_conn)
        page = client.get(f"/franchise/invoices/{inv_id}/edit").get_data(as_text=True)
        assert f'name="qty_{line["id"]}"' in page and 'value="5"' in page
        _post(client, f"/franchise/invoices/{inv_id}/edit", gst="0", **{f"qty_{line['id']}": "8"})
        after = svc.get_invoice(full_db_conn, inv_id)
        assert [(l["qtyKg"], l["ratePerKg"]) for l in after["lines"]] == [(8, line["ratePerKg"])]
        assert after["total"] == after["lines"][0]["amount"] == round(8 * line["ratePerKg"], 2)

    @pytest.mark.parametrize("bad", ["0", "-2", "abc"])
    def test_a_bad_quantity_changes_nothing(self, full_app, full_db_conn, setup_data, bad):
        inv_id = _make_invoice(full_db_conn, setup_data, idli="5")
        line = svc.get_invoice(full_db_conn, inv_id)["lines"][0]
        _post(_client(full_app, full_db_conn), f"/franchise/invoices/{inv_id}/edit", gst="0", **{f"qty_{line['id']}": bad})
        assert [l["qtyKg"] for l in svc.get_invoice(full_db_conn, inv_id)["lines"]] == [5]

    def test_cannot_remove_every_item_and_nothing_changes(self, full_app, full_db_conn, setup_data):
        inv_id = _make_invoice(full_db_conn, setup_data, idli="2")
        line = svc.get_invoice(full_db_conn, inv_id)["lines"][0]
        html = _post(_client(full_app, full_db_conn), f"/franchise/invoices/{inv_id}/edit", gst="0",
                     **{f"remove_{line['id']}": "on"}).get_data(as_text=True)
        assert "at least one item" in html
        assert len(svc.get_invoice(full_db_conn, inv_id)["lines"]) == 1

    def test_removing_one_item_and_adding_another_in_one_go(self, full_app, full_db_conn, setup_data):
        d = setup_data
        inv_id = _make_invoice(full_db_conn, d, idli="2")
        line = svc.get_invoice(full_db_conn, inv_id)["lines"][0]
        _post(_client(full_app, full_db_conn), f"/franchise/invoices/{inv_id}/edit", gst="0",
              **{f"remove_{line['id']}": "on", f"add_{d['sambar']}": "4"})
        assert [(l["dishName"], l["qtyKg"]) for l in svc.get_invoice(full_db_conn, inv_id)["lines"]] == [("Sambar", 4)]

    def test_bad_values_leave_the_invoice_untouched(self, full_app, full_db_conn, setup_data):
        d = setup_data
        client = _client(full_app, full_db_conn)
        inv_id = _make_invoice(full_db_conn, d, idli="2")
        for fields in ({"gst": "7"}, {"gst": "0", f"add_{d['sambar']}": "abc"}, {"gst": "0", f"add_{d['sambar']}": "-1"},
                       {"gst": "0", f"add_{d['t_kesari']}": "1"}, {"gst": "0", f"add_{d['idli']}": "1"}):
            _post(client, f"/franchise/invoices/{inv_id}/edit", **fields)
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert (inv["total"], inv["gstRate"], len(inv["lines"])) == (400, 0, 1)

    def test_a_paid_invoice_cannot_be_edited_until_marked_unpaid(self, full_app, full_db_conn, setup_data):
        d = setup_data
        client = _client(full_app, full_db_conn)
        inv_id = _make_invoice(full_db_conn, d, idli="2")
        svc.mark_paid(full_db_conn, inv_id)
        assert "can't be changed" in client.get(f"/franchise/invoices/{inv_id}/edit").get_data(as_text=True)
        html = _post(client, f"/franchise/invoices/{inv_id}/edit", gst="0", **{f"add_{d['sambar']}": "1"}).get_data(as_text=True)
        assert "marked paid" in html and len(svc.get_invoice(full_db_conn, inv_id)["lines"]) == 1
        svc.mark_unpaid(full_db_conn, inv_id)
        _post(client, f"/franchise/invoices/{inv_id}/edit", gst="0", **{f"add_{d['sambar']}": "1"})
        assert len(svc.get_invoice(full_db_conn, inv_id)["lines"]) == 2

    def test_unknown_invoice_is_a_404(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        assert client.get("/franchise/invoices/nope").status_code == 404
        assert client.get("/franchise/invoices/nope/edit").status_code == 404


class TestUpgradeFromTheFirstRelease:
    """Tables made by the first version (one shared dish list, no GST numbers or
    payment status) are brought up to date in place on first use."""

    def test_old_tables_gain_the_new_columns_and_shared_dishes_are_given_to_each_outlet(self, full_db_conn):
        conn = full_db_conn
        for table in ("FranchiseInvoiceLine", "FranchiseInvoice", "FranchiseDish", "FranchiseShipment", "Franchise"):
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        conn.executescript("""
            CREATE TABLE Franchise (id TEXT PRIMARY KEY, name TEXT NOT NULL, location TEXT NOT NULL DEFAULT '',
              ownerName TEXT NOT NULL DEFAULT '', companyName TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
              active INTEGER NOT NULL DEFAULT 1, createdAt TEXT NOT NULL, updatedAt TEXT NOT NULL);
            CREATE TABLE FranchiseDish (id TEXT PRIMARY KEY, name TEXT NOT NULL, costPerKg REAL NOT NULL DEFAULT 0,
              sortOrder INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, createdAt TEXT NOT NULL, updatedAt TEXT NOT NULL);
            CREATE TABLE FranchiseShipment (id TEXT PRIMARY KEY, name TEXT NOT NULL, sortOrder INTEGER NOT NULL DEFAULT 0,
              active INTEGER NOT NULL DEFAULT 1, createdAt TEXT NOT NULL);
            CREATE TABLE FranchiseInvoice (id TEXT PRIMARY KEY, invoiceNumber TEXT NOT NULL UNIQUE, franchiseId TEXT,
              franchiseName TEXT NOT NULL, location TEXT NOT NULL DEFAULT '', ownerName TEXT NOT NULL DEFAULT '',
              companyName TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', shipmentId TEXT, shipmentName TEXT NOT NULL,
              invoiceDate TEXT NOT NULL, gstRate REAL NOT NULL DEFAULT 0, subtotal REAL NOT NULL DEFAULT 0,
              gstAmount REAL NOT NULL DEFAULT 0, total REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'SHIPPED',
              createdById TEXT, createdAt TEXT NOT NULL, updatedAt TEXT NOT NULL);
            CREATE TABLE FranchiseInvoiceLine (id TEXT PRIMARY KEY, invoiceId TEXT NOT NULL, dishId TEXT, dishName TEXT NOT NULL,
              qtyKg REAL NOT NULL, ratePerKg REAL NOT NULL, amount REAL NOT NULL, sortOrder INTEGER NOT NULL DEFAULT 0);
            INSERT INTO Franchise VALUES ('o1', 'Old One', '', '', '', '', 1, 'x', 'x'), ('o2', 'Old Two', '', '', '', '', 1, 'x', 'x');
            INSERT INTO FranchiseDish VALUES ('d1', 'Pongal', 120, 0, 1, 'x', 'x');
            INSERT INTO FranchiseInvoice VALUES ('i1', 'INV-0001', 'o1', 'Old One', '', '', '', '', NULL, 'Morning', '2026-12-01',
              0, 120, 0, 120, 'SHIPPED', NULL, 'x', 'x');
        """)
        conn.commit()

        assert [(d["name"], d["costPerKg"]) for d in svc.list_dishes(conn, "o1")] == [("Pongal", 120)]
        assert [(d["name"], d["costPerKg"]) for d in svc.list_dishes(conn, "o2")] == [("Pongal", 120)]
        invoice = svc.get_invoice(conn, "i1")
        assert invoice["paymentStatus"] == "UNPAID" and invoice["franchiseGstNumber"] == ""
        assert svc.get_outlet(conn, "o1")["gstNumber"] == ""
        svc.ensure_schema(conn)  # idempotent: nothing is copied twice
        assert len(svc.list_dishes(conn, "o1")) == 1


class TestWhatsAppIndent:
    """The indent for the kitchen team: dish and kg, no prices, as a WhatsApp link."""

    def test_message_lists_the_dishes_by_kg_with_a_total_and_no_prices(self):
        text = svc.indent_message("Anna Nagar", "Chennai", "Morning Shipment", "2026-12-08",
                                  [("Idli Batter", 12.5), ("Sambar", 8)], "INV-0007")
        assert text.splitlines() == [
            "*Indent - Morning Shipment*", "Outlet: Anna Nagar - Chennai", "Date: 08 Dec 2026", "Invoice: INV-0007", "",
            "1. Idli Batter - 12.5 kg", "2. Sambar - 8 kg", "", "Total: 20.5 kg"]
        assert "₹" not in text

    def test_message_without_a_location_or_invoice_number(self):
        text = svc.indent_message("Anna Nagar", "", "Evening Shipment", "2026-01-02", [("Kesari", 0.25)])
        assert "Outlet: Anna Nagar\n" in text and "Invoice" not in text and "0.25 kg" in text

    def test_link_goes_to_the_number_when_set_and_to_the_contact_picker_when_not(self):
        assert svc.whatsapp_url("a b\nc", "919876543210") == "https://wa.me/919876543210?text=a%20b%0Ac"
        assert svc.whatsapp_url("a b").startswith("https://wa.me/?text=a%20b")

    def test_number_is_cleaned_validated_and_cleared(self, full_db_conn):
        assert svc.set_kitchen_whatsapp(full_db_conn, "98400 12345") == "919840012345"
        assert svc.set_kitchen_whatsapp(full_db_conn, "+91 98400-12345") == "919840012345"
        assert svc.get_kitchen_whatsapp(full_db_conn) == "919840012345"
        for bad in ("abc", "12345", "1234567890123456"):
            with pytest.raises(ValueError):
                svc.set_kitchen_whatsapp(full_db_conn, bad)
        assert svc.get_kitchen_whatsapp(full_db_conn) == "919840012345"
        assert svc.set_kitchen_whatsapp(full_db_conn, "") == ""

    def test_admin_saves_the_number_from_setup(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        assert "saved" in _post(client, "/admin/franchise/whatsapp", number="9840012345").get_data(as_text=True)
        assert svc.get_kitchen_whatsapp(full_db_conn) == "919840012345"
        assert "919840012345" in client.get("/admin/franchise").get_data(as_text=True)
        assert "digits only" in _post(client, "/admin/franchise/whatsapp", number="call me").get_data(as_text=True)
        assert "cleared" in _post(client, "/admin/franchise/whatsapp", number="").get_data(as_text=True)

    def test_invoice_page_has_a_share_link_with_the_indent_and_no_prices(self, full_app, full_db_conn, setup_data):
        from urllib.parse import parse_qs, urlparse
        svc.set_kitchen_whatsapp(full_db_conn, "9840012345")
        inv_id = _make_invoice(full_db_conn, setup_data, idli="2.5", sambar="4", date="2026-12-08")
        html = _client(full_app, full_db_conn).get(f"/franchise/invoices/{inv_id}").get_data(as_text=True)
        assert "Share indent on WhatsApp" in html
        import re
        from html import unescape
        link = unescape(re.search(r'href="(https://wa\.me/[^"]+)"', html).group(1))
        url = urlparse(link)
        assert url.path == "/919840012345"
        text = parse_qs(url.query)["text"][0]
        assert "*Indent - Morning Shipment*" in text and "Anna Nagar" in text and "INV-0001" in text
        assert "1. Idli Batter - 2.5 kg" in text and "2. Sambar - 4 kg" in text and "Total: 6.5 kg" in text
        assert "₹" not in text and "200" not in text

    def test_transfer_form_has_the_share_button_carrying_the_number(self, full_app, full_db_conn, setup_data):
        svc.set_kitchen_whatsapp(full_db_conn, "9840012345")
        html = _client(full_app, full_db_conn).get(f"/franchise?franchiseId={setup_data['outlet']}").get_data(as_text=True)
        assert "Share on WhatsApp" in html and 'data-number="919840012345"' in html
        assert 'data-outlet="Anna Nagar"' in html

    def test_a_franchisee_never_gets_the_share_link(self, full_app, full_db_conn, setup_data):
        inv_id = _make_invoice(full_db_conn, setup_data, idli="1")
        franchisee = f"fr_{uuid.uuid4().hex[:6]}"
        from app.services import admin as admin_service
        admin_service.create_user(full_db_conn, "Owner", franchisee, "franchise-pass-1", "FRANCHISEE", None, None, setup_data["outlet"])
        client = full_app.test_client()
        login(client, franchisee, "franchise-pass-1")
        assert "wa.me" not in client.get(f"/shipments/invoices/{inv_id}").get_data(as_text=True)


class TestDeleteInvoice:
    """Admin can delete an invoice (it leaves every list and total, its number stays used)
    and restore it; Manager can edit but not delete."""

    def _two(self, conn, d):
        return (_make_invoice(conn, d, idli="2"), _make_invoice(conn, d, shipment="evening", sambar="4"))  # 400 and 602

    def test_deleting_takes_it_out_of_the_list_and_the_summary(self, full_app, full_db_conn, setup_data):
        a, b = self._two(full_db_conn, setup_data)
        client = _client(full_app, full_db_conn)
        html = _post(client, f"/franchise/invoices/{a}/delete").get_data(as_text=True)
        assert "Invoice INV-0001 deleted" in html
        listed = [i["invoiceNumber"] for i in svc.list_invoices(full_db_conn)]
        assert listed == ["INV-0002"]
        summary = svc.payment_summary(full_db_conn, 30)
        assert (summary["total"], summary["unpaid"], summary["unpaidAmount"]) == (1, 1, 602)
        days = svc.shipment_days(full_db_conn, setup_data["outlet"], *svc.parse_range(None, None))
        assert (days["invoiceCount"], days["total"]) == (1, 602)
        assert full_db_conn.execute("SELECT status FROM FranchiseInvoice WHERE id = ?", (a,)).fetchone()["status"] == "DELETED"

    def test_the_number_of_a_deleted_invoice_is_never_reused(self, full_app, full_db_conn, setup_data):
        a, b = self._two(full_db_conn, setup_data)
        svc.delete_invoice(full_db_conn, b)
        c = _make_invoice(full_db_conn, setup_data, idli="1")
        assert svc.get_invoice(full_db_conn, c)["invoiceNumber"] == "INV-0003"

    def test_a_paid_invoice_cannot_be_deleted_until_marked_unpaid(self, full_app, full_db_conn, setup_data):
        a, _ = self._two(full_db_conn, setup_data)
        svc.mark_paid(full_db_conn, a)
        html = _post(_client(full_app, full_db_conn), f"/franchise/invoices/{a}/delete").get_data(as_text=True)
        assert "Mark it unpaid first" in html
        assert svc.get_invoice(full_db_conn, a)["status"] == "SHIPPED"
        svc.mark_unpaid(full_db_conn, a)
        _post(_client(full_app, full_db_conn), f"/franchise/invoices/{a}/delete")
        assert svc.get_invoice(full_db_conn, a)["status"] == "DELETED"

    def test_restore_brings_it_back_everywhere(self, full_app, full_db_conn, setup_data):
        a, _ = self._two(full_db_conn, setup_data)
        client = _client(full_app, full_db_conn)
        _post(client, f"/franchise/invoices/{a}/delete")
        html = client.get("/franchise").get_data(as_text=True)
        assert "Deleted invoices (1)" in html and f"/franchise/invoices/{a}/restore" in html
        assert "Invoice INV-0001 restored" in _post(client, f"/franchise/invoices/{a}/restore").get_data(as_text=True)
        assert [i["invoiceNumber"] for i in svc.list_invoices(full_db_conn)] == ["INV-0002", "INV-0001"]
        assert svc.payment_summary(full_db_conn, 30)["total"] == 2
        assert "Deleted invoices" not in client.get("/franchise").get_data(as_text=True)

    def test_a_deleted_invoice_page_offers_restore_and_blocks_changes(self, full_app, full_db_conn, setup_data):
        a, _ = self._two(full_db_conn, setup_data)
        svc.delete_invoice(full_db_conn, a)
        client = _client(full_app, full_db_conn)
        html = client.get(f"/franchise/invoices/{a}").get_data(as_text=True)
        assert "This invoice was deleted" in html and "Restore invoice" in html
        assert "Edit invoice" not in html and "Mark as paid" not in html and "wa.me" not in html and "Delete invoice" not in html
        assert "was deleted" in _post(client, f"/franchise/invoices/{a}/edit", gst="0").get_data(as_text=True)
        assert "Restore it first" in _post(client, f"/franchise/invoices/{a}/paid", paidOn="2026-12-10").get_data(as_text=True)
        assert svc.get_invoice(full_db_conn, a)["paymentStatus"] == "UNPAID"

    def test_the_invoice_page_has_a_delete_button_with_a_confirmation(self, full_app, full_db_conn, setup_data):
        a, _ = self._two(full_db_conn, setup_data)
        html = _client(full_app, full_db_conn).get(f"/franchise/invoices/{a}").get_data(as_text=True)
        assert "Delete invoice" in html and "confirm('Delete invoice INV-0001?" in html

    def test_manager_can_edit_but_not_delete_or_restore(self, full_app, full_db_conn, branch_id, setup_data):
        a, _ = self._two(full_db_conn, setup_data)
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        html = manager.get(f"/franchise/invoices/{a}").get_data(as_text=True)
        assert "Edit invoice" in html and "Delete invoice" not in html
        assert manager.get(f"/franchise/invoices/{a}/edit").status_code == 200
        resp = manager.post(f"/franchise/invoices/{a}/delete", data={"_csrf_token": csrf_token(manager)})
        assert resp.status_code == 302 and svc.get_invoice(full_db_conn, a)["status"] == "SHIPPED"
        svc.delete_invoice(full_db_conn, a)
        manager.post(f"/franchise/invoices/{a}/restore", data={"_csrf_token": csrf_token(manager)})
        assert svc.get_invoice(full_db_conn, a)["status"] == "DELETED"
        assert "Deleted invoices" not in manager.get("/franchise").get_data(as_text=True)

    def test_manager_edits_an_invoice_like_an_admin(self, full_app, full_db_conn, branch_id, setup_data):
        d = setup_data
        inv_id = _make_invoice(full_db_conn, d, idli="2", sambar="4", date="2026-12-08")
        sambar = [l for l in svc.get_invoice(full_db_conn, inv_id)["lines"] if l["dishName"] == "Sambar"][0]
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        listing = manager.get("/franchise").get_data(as_text=True)
        assert f"/franchise/invoices/{inv_id}/edit" in listing
        html = _post(manager, f"/franchise/invoices/{inv_id}/edit", gst="5", invoiceDate="2026-12-05",
                     **{f"remove_{sambar['id']}": "on"}).get_data(as_text=True)
        assert "updated" in html
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert [l["dishName"] for l in inv["lines"]] == ["Idli Batter"]
        assert (inv["invoiceDate"], inv["gstRate"], inv["total"]) == ("2026-12-05", 5, 420)

    def test_unknown_invoice_and_restoring_one_that_is_not_deleted(self, full_app, full_db_conn, setup_data):
        a, _ = self._two(full_db_conn, setup_data)
        client = _client(full_app, full_db_conn)
        assert client.post("/franchise/invoices/nope/delete", data={"_csrf_token": csrf_token(client)}).status_code == 404
        assert client.post("/franchise/invoices/nope/restore", data={"_csrf_token": csrf_token(client)}).status_code == 404
        assert "is not deleted" in _post(client, f"/franchise/invoices/{a}/restore").get_data(as_text=True)

    def test_a_franchisee_no_longer_sees_a_deleted_shipment(self, full_app, full_db_conn, setup_data):
        a, b = self._two(full_db_conn, setup_data)
        svc.delete_invoice(full_db_conn, a)
        from app.services import admin as admin_service
        name = f"fr_{uuid.uuid4().hex[:6]}"
        admin_service.create_user(full_db_conn, "Owner", name, "franchise-pass-1", "FRANCHISEE", None, None, setup_data["outlet"])
        client = full_app.test_client()
        login(client, name, "franchise-pass-1")
        page = client.get("/annanagarchennai").get_data(as_text=True)
        assert "INV-0002" in page and "INV-0001" not in page
        assert client.get(f"/annanagarchennai/invoices/{a}").status_code == 404
        assert client.get(f"/annanagarchennai/invoices/{b}").status_code == 200


class TestApprovalBeforeTransfer:
    """A Manager's transfer is a request; only an Admin's approval generates the invoice
    (and unlocks sharing the indent on WhatsApp)."""

    def _submit(self, manager, d, gst="0", shipment="morning", outlet="outlet", **kgs):
        data = {"franchiseId": d[outlet], "shipmentId": d[shipment], "invoiceDate": "2026-12-08", "gst": gst}
        data.update({f"kg_{d[k]}": v for k, v in kgs.items()})
        return _post(manager, "/franchise/requests", **data)

    def _requests(self, conn):
        return [dict(r) for r in conn.execute("SELECT * FROM FranchiseRequest ORDER BY requestNumber")]

    def test_a_manager_submits_a_request_and_no_invoice_exists_yet(self, full_app, full_db_conn, branch_id, setup_data):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        html = self._submit(manager, setup_data, gst="5", idli="2.5", sambar="4").get_data(as_text=True)
        assert "REQ-0001 for Anna Nagar is sent for approval" in html
        (req,) = self._requests(full_db_conn)
        assert (req["status"], req["subtotal"], req["gstAmount"], req["total"]) == ("PENDING", 1102, 55.1, 1157.1)
        assert _invoices(full_db_conn) == []
        assert "Waiting for approval" in html and "Your requests" in html

    def test_a_managers_form_offers_submit_for_approval_not_transfer_or_whatsapp(self, full_app, full_db_conn, branch_id, setup_data):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        html = manager.get(f"/franchise?franchiseId={setup_data['outlet']}").get_data(as_text=True)
        assert "Submit for approval" in html and "/franchise/requests" in html
        assert "Transfer &amp; Generate Invoice" not in html and "Share on WhatsApp" not in html and 'js-whatsapp' not in html

    def test_an_admins_form_still_transfers_directly_with_whatsapp(self, full_app, full_db_conn, setup_data):
        html = _client(full_app, full_db_conn).get(f"/franchise?franchiseId={setup_data['outlet']}").get_data(as_text=True)
        assert "Transfer &amp; Generate Invoice" in html and "Share on WhatsApp" in html and "Submit for approval" not in html

    def test_a_manager_cannot_transfer_directly(self, full_app, full_db_conn, branch_id, setup_data):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        resp = manager.post("/franchise/transfer", data={"_csrf_token": csrf_token(manager), "franchiseId": setup_data["outlet"],
                                                         "shipmentId": setup_data["morning"], "gst": "0",
                                                         f"kg_{setup_data['idli']}": "5"})
        assert resp.status_code == 302 and _invoices(full_db_conn) == []

    def test_the_admin_sees_the_pending_request_with_its_items_and_a_nav_badge(self, full_app, full_db_conn, branch_id, setup_data):
        self._submit(_client(full_app, full_db_conn, "MANAGER", branch_id), setup_data, idli="2.5", sambar="4")
        admin = _client(full_app, full_db_conn)
        html = admin.get("/franchise").get_data(as_text=True)
        assert "Waiting for your approval (1)" in html and "REQ-0001" in html
        for text in ("Anna Nagar", "Morning Shipment", "Idli Batter", "Sambar", "2.5", "1,102.00", "Approve &amp; generate invoice", "Reject"):
            assert text in html
        assert 'title="Transfers waiting for your approval">1<' in html
        assert "Waiting for your approval" not in _client(full_app, full_db_conn, "MANAGER", branch_id).get("/franchise").get_data(as_text=True)

    def test_approving_generates_the_invoice_exactly_as_requested(self, full_app, full_db_conn, branch_id, setup_data):
        d = setup_data
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        self._submit(manager, d, gst="5", idli="2.5", sambar="4")
        req_id = self._requests(full_db_conn)[0]["id"]
        svc.update_dish(full_db_conn, d["idli"], "Idli Batter", "999")  # cost changes after the request was made
        admin = _client(full_app, full_db_conn)
        html = _post(admin, f"/franchise/requests/{req_id}/approve").get_data(as_text=True)
        assert "Approved. Invoice INV-0001 generated" in html and "Share indent on WhatsApp" in html
        (inv,) = _invoices(full_db_conn)
        assert (inv["status"], inv["paymentStatus"], inv["invoiceDate"], inv["gstRate"]) == ("SHIPPED", "UNPAID", "2026-12-08", 5)
        assert (inv["subtotal"], inv["gstAmount"], inv["total"]) == (1102, 55.1, 1157.1)  # the requested rate, not 999
        lines = svc.get_invoice(full_db_conn, inv["id"])["lines"]
        assert [(l["dishName"], l["qtyKg"], l["ratePerKg"], l["amount"]) for l in lines] == [
            ("Idli Batter", 2.5, 200, 500), ("Sambar", 4, 150.5, 602)]
        req = svc.get_request(full_db_conn, req_id)
        assert (req["status"], req["invoiceId"], req["invoiceNumber"]) == ("APPROVED", inv["id"], "INV-0001")
        assert req["decidedById"] and req["decidedAt"]

    def test_the_manager_then_sees_it_approved_with_the_invoice_and_can_share_the_indent(self, full_app, full_db_conn, branch_id, setup_data):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        self._submit(manager, setup_data, idli="2")
        req_id = self._requests(full_db_conn)[0]["id"]
        _post(_client(full_app, full_db_conn), f"/franchise/requests/{req_id}/approve")
        page = manager.get("/franchise").get_data(as_text=True)
        assert "Approved" in page and "INV-0001" in page
        inv_id = _invoices(full_db_conn)[0]["id"]
        assert "Share indent on WhatsApp" in manager.get(f"/franchise/invoices/{inv_id}").get_data(as_text=True)

    def test_a_request_cannot_be_approved_twice(self, full_app, full_db_conn, branch_id, setup_data):
        self._submit(_client(full_app, full_db_conn, "MANAGER", branch_id), setup_data, idli="2")
        req_id = self._requests(full_db_conn)[0]["id"]
        admin = _client(full_app, full_db_conn)
        _post(admin, f"/franchise/requests/{req_id}/approve")
        html = _post(admin, f"/franchise/requests/{req_id}/approve").get_data(as_text=True)
        assert "has already been approved" in html and len(_invoices(full_db_conn)) == 1

    def test_rejecting_needs_a_reason_and_the_manager_sees_it(self, full_app, full_db_conn, branch_id, setup_data):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        self._submit(manager, setup_data, idli="2")
        req_id = self._requests(full_db_conn)[0]["id"]
        admin = _client(full_app, full_db_conn)
        assert "reason is required" in _post(admin, f"/franchise/requests/{req_id}/reject", reason="  ").get_data(as_text=True)
        assert svc.get_request(full_db_conn, req_id)["status"] == "PENDING"
        assert "REQ-0001 rejected" in _post(admin, f"/franchise/requests/{req_id}/reject", reason="Too much idli").get_data(as_text=True)
        assert _invoices(full_db_conn) == []
        page = manager.get("/franchise").get_data(as_text=True)
        assert "Rejected" in page and "Too much idli" in page
        assert "Waiting for your approval" not in admin.get("/franchise").get_data(as_text=True)

    def test_a_manager_can_withdraw_their_own_pending_request_but_not_someone_elses(self, full_app, full_db_conn, branch_id, setup_data):
        mine = _client(full_app, full_db_conn, "MANAGER", branch_id)
        other = _client(full_app, full_db_conn, "MANAGER", branch_id)
        self._submit(mine, setup_data, idli="2")
        req_id = self._requests(full_db_conn)[0]["id"]
        assert other.post(f"/franchise/requests/{req_id}/cancel", data={"_csrf_token": csrf_token(other)}).status_code == 403
        assert svc.get_request(full_db_conn, req_id)["status"] == "PENDING"
        assert "REQ-0001 withdrawn" in _post(mine, f"/franchise/requests/{req_id}/cancel").get_data(as_text=True)
        assert svc.get_request(full_db_conn, req_id)["status"] == "CANCELLED"
        assert "has already been cancelled" in _post(_client(full_app, full_db_conn), f"/franchise/requests/{req_id}/approve").get_data(as_text=True)

    def test_a_manager_cannot_approve_or_reject(self, full_app, full_db_conn, branch_id, setup_data):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        self._submit(manager, setup_data, idli="2")
        req_id = self._requests(full_db_conn)[0]["id"]
        for action, data in (("approve", {}), ("reject", {"reason": "no"})):
            resp = manager.post(f"/franchise/requests/{req_id}/{action}", data={"_csrf_token": csrf_token(manager), **data})
            assert resp.status_code == 302
        assert svc.get_request(full_db_conn, req_id)["status"] == "PENDING" and _invoices(full_db_conn) == []

    @pytest.mark.parametrize("role", ["KITCHEN", "STORE", "VIEWER", "DEPARTMENT_LEAD"])
    def test_nobody_else_can_submit_or_decide(self, full_app, full_db_conn, branch_id, setup_data, role):
        client = _client(full_app, full_db_conn, role, branch_id)
        resp = client.post("/franchise/requests", data={"_csrf_token": csrf_token(client), "franchiseId": setup_data["outlet"],
                                                        "shipmentId": setup_data["morning"], f"kg_{setup_data['idli']}": "2"})
        assert resp.status_code in (302, 403) and self._requests(full_db_conn) == []

    def test_a_bad_request_is_refused_like_a_bad_transfer(self, full_app, full_db_conn, branch_id, setup_data):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        assert "at least one item" in self._submit(manager, setup_data).get_data(as_text=True)
        assert "Quantity must be a number" in self._submit(manager, setup_data, idli="abc").get_data(as_text=True)
        assert "not in this outlet" in self._submit(manager, setup_data, t_kesari="1").get_data(as_text=True)
        assert self._requests(full_db_conn) == []

    def test_approving_after_the_outlet_was_removed_is_refused_cleanly(self, full_app, full_db_conn, branch_id, setup_data):
        self._submit(_client(full_app, full_db_conn, "MANAGER", branch_id), setup_data, idli="2")
        req_id = self._requests(full_db_conn)[0]["id"]
        svc.remove_outlet(full_db_conn, setup_data["outlet"])
        html = _post(_client(full_app, full_db_conn), f"/franchise/requests/{req_id}/approve").get_data(as_text=True)
        assert "has been removed" in html and _invoices(full_db_conn) == []
        assert svc.get_request(full_db_conn, req_id)["status"] == "PENDING"

    def test_request_numbers_count_up_and_an_admins_direct_transfer_needs_no_approval(self, full_app, full_db_conn, branch_id, setup_data):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        self._submit(manager, setup_data, idli="1")
        self._submit(manager, setup_data, sambar="1")
        assert [r["requestNumber"] for r in self._requests(full_db_conn)] == ["REQ-0001", "REQ-0002"]
        _transfer(_client(full_app, full_db_conn), setup_data, idli="3")
        assert len(_invoices(full_db_conn)) == 1 and svc.pending_request_count(full_db_conn) == 2

    def test_past_requests_are_kept_for_the_admin(self, full_app, full_db_conn, branch_id, setup_data):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        self._submit(manager, setup_data, idli="1")
        req_id = self._requests(full_db_conn)[0]["id"]
        admin = _client(full_app, full_db_conn)
        _post(admin, f"/franchise/requests/{req_id}/reject", reason="Not needed today")
        assert "Past requests (1)" in admin.get("/franchise").get_data(as_text=True)
