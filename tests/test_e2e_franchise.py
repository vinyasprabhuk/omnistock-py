"""Franchise Transfer: admin setup (outlets, dishes with food cost, shipments),
the transfer page that prices kg entries and generates a SHIPPED invoice, and
editing that invoice afterwards."""
from __future__ import annotations

import pytest

from app.services import franchise as svc
from tests.conftest import csrf_token, login, make_user


def _client(full_app, conn, role="ADMIN", branch_id=None):
    client = full_app.test_client()
    _, username, password = make_user(conn, role, branch_id)
    login(client, username, password)
    return client


def _post(client, url, **data):
    return client.post(url, data={"_csrf_token": csrf_token(client), **data}, follow_redirects=True)


@pytest.fixture()
def setup_data(full_db_conn):
    """An outlet, two dishes (cost per kg 200 and 150.5) and two shipments."""
    outlet = svc.create_outlet(full_db_conn, "Anna Nagar", "Chennai", "Ravi", "Moksha Foods LLP", "9840012345")
    idli = svc.create_dish(full_db_conn, "Idli Batter", "200")
    sambar = svc.create_dish(full_db_conn, "Sambar", "150.5")
    morning = svc.create_shipment(full_db_conn, "Morning Shipment")
    evening = svc.create_shipment(full_db_conn, "Evening Shipment")
    return {"outlet": outlet, "idli": idli, "sambar": sambar, "morning": morning, "evening": evening}


def _transfer(client, d, gst="0", shipment="morning", **kgs):
    data = {"franchiseId": d["outlet"], "shipmentId": d[shipment], "invoiceDate": "2026-12-08", "gst": gst}
    data.update({f"kg_{d[k]}": v for k, v in kgs.items()})
    return _post(client, "/franchise/transfer", **data)


def _invoices(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM FranchiseInvoice ORDER BY invoiceNumber")]


class TestAdminSetup:
    def test_admin_adds_edits_and_removes_an_outlet(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        html = _post(client, "/admin/franchise/outlets/create", name="T Nagar", location="Chennai", ownerName="Mala",
                     companyName="Mala Foods", phone="9000000001").get_data(as_text=True)
        assert "Franchise outlet added" in html and "Mala Foods" in html
        outlet = dict(full_db_conn.execute("SELECT * FROM Franchise WHERE name = 'T Nagar'").fetchone())
        assert (outlet["location"], outlet["ownerName"], outlet["companyName"], outlet["phone"]) == (
            "Chennai", "Mala", "Mala Foods", "9000000001")

        _post(client, f"/admin/franchise/outlets/{outlet['id']}/update", name="T Nagar 2", location="Chennai South",
              ownerName="Mala K", companyName="Mala Foods", phone="9000000002")
        row = full_db_conn.execute("SELECT name, location, ownerName, phone FROM Franchise WHERE id = ?", (outlet["id"],)).fetchone()
        assert tuple(row) == ("T Nagar 2", "Chennai South", "Mala K", "9000000002")

        html = _post(client, f"/admin/franchise/outlets/{outlet['id']}/delete").get_data(as_text=True)
        assert "T Nagar 2 removed" in html
        assert all(o["id"] != outlet["id"] for o in svc.list_outlets(full_db_conn))

    def test_outlet_name_is_required(self, full_app, full_db_conn):
        html = _post(_client(full_app, full_db_conn), "/admin/franchise/outlets/create", name="  ").get_data(as_text=True)
        assert "Outlet name is required" in html
        assert svc.list_outlets(full_db_conn) == []

    def test_dish_cost_is_editable_and_validated(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        _post(client, "/admin/franchise/dishes/create", name="Pongal", costPerKg="120")
        dish = svc.list_dishes(full_db_conn)[0]
        assert (dish["name"], dish["costPerKg"]) == ("Pongal", 120)

        _post(client, f"/admin/franchise/dishes/{dish['id']}/update", name="Ven Pongal", costPerKg="135.75")
        dish = svc.list_dishes(full_db_conn)[0]
        assert (dish["name"], dish["costPerKg"]) == ("Ven Pongal", 135.75)

        for bad in ("", "abc", "-5", "nan"):
            html = _post(client, f"/admin/franchise/dishes/{dish['id']}/update", name="Ven Pongal", costPerKg=bad).get_data(as_text=True)
            assert "Food cost per kg" in html
        assert svc.list_dishes(full_db_conn)[0]["costPerKg"] == 135.75

    def test_duplicate_dish_and_shipment_names_are_refused(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        _post(client, "/admin/franchise/dishes/create", name="Pongal", costPerKg="100")
        assert "already in the list" in _post(client, "/admin/franchise/dishes/create", name="pongal", costPerKg="90").get_data(as_text=True)
        _post(client, "/admin/franchise/shipments/create", name="Morning Shipment")
        assert "already exists" in _post(client, "/admin/franchise/shipments/create", name="MORNING shipment").get_data(as_text=True)
        assert len(svc.list_dishes(full_db_conn)) == 1 and len(svc.list_shipments(full_db_conn)) == 1

    def test_shipments_can_be_added_renamed_and_removed(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        _post(client, "/admin/franchise/shipments/create", name="Morning Shipment")
        _post(client, "/admin/franchise/shipments/create", name="Evening Shipment")
        assert [s["name"] for s in svc.list_shipments(full_db_conn)] == ["Morning Shipment", "Evening Shipment"]
        first = svc.list_shipments(full_db_conn)[0]
        _post(client, f"/admin/franchise/shipments/{first['id']}/update", name="Early Morning")
        _post(client, f"/admin/franchise/shipments/{first['id']}/delete")
        assert [s["name"] for s in svc.list_shipments(full_db_conn)] == ["Evening Shipment"]

    def test_setup_page_lists_what_was_configured(self, full_app, full_db_conn, setup_data):
        html = _client(full_app, full_db_conn).get("/admin/franchise").get_data(as_text=True)
        for text in ("Anna Nagar", "Moksha Foods LLP", "Idli Batter", "150.50", "Morning Shipment", "Evening Shipment"):
            assert text in html

    def test_hub_links_to_franchise_setup(self, full_app, full_db_conn):
        assert "/admin/franchise" in _client(full_app, full_db_conn).get("/admin").get_data(as_text=True)

    def test_only_admin_reaches_setup(self, full_app, full_db_conn, branch_id):
        manager = _client(full_app, full_db_conn, "MANAGER", branch_id)
        assert manager.get("/admin/franchise").status_code == 302
        _post(manager, "/admin/franchise/dishes/create", name="Sneaky", costPerKg="1")
        assert svc.list_dishes(full_db_conn) == []


class TestTransferPage:
    def test_lists_the_configured_dishes_shipments_gst_choices_and_outlets(self, full_app, full_db_conn, setup_data):
        html = _client(full_app, full_db_conn).get("/franchise").get_data(as_text=True)
        for text in ("Idli Batter", "Sambar", "Morning Shipment", "Evening Shipment", "Anna Nagar",
                     "No GST", "5%", "18%", "Transfer &amp; Generate Invoice", "200.00", "150.50"):
            assert text in html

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
    def test_prices_the_kg_from_the_setup_and_marks_it_shipped(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        html = _transfer(client, setup_data, idli="2.5", sambar="4").get_data(as_text=True)
        assert "Invoice INV-0001 generated and marked Shipped" in html
        (inv,) = _invoices(full_db_conn)
        assert inv["status"] == "SHIPPED" and inv["invoiceNumber"] == "INV-0001"
        assert inv["franchiseName"] == "Anna Nagar" and inv["shipmentName"] == "Morning Shipment"
        assert inv["subtotal"] == 500 + 602 and inv["gstAmount"] == 0 and inv["total"] == 1102
        lines = svc.get_invoice(full_db_conn, inv["id"])["lines"]
        assert [(l["dishName"], l["qtyKg"], l["ratePerKg"], l["amount"]) for l in lines] == [
            ("Idli Batter", 2.5, 200, 500), ("Sambar", 4, 150.5, 602)]

    @pytest.mark.parametrize("gst,expected_gst", [("0", 0), ("5", 55.1), ("18", 198.36)])
    def test_gst_choices(self, full_app, full_db_conn, setup_data, gst, expected_gst):
        _transfer(_client(full_app, full_db_conn), setup_data, gst=gst, idli="2.5", sambar="4")
        (inv,) = _invoices(full_db_conn)
        assert inv["gstRate"] == int(gst)
        assert inv["gstAmount"] == expected_gst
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
        assert "Kg must be a number" in html
        assert _invoices(full_db_conn) == []

    def test_needs_at_least_one_kg(self, full_app, full_db_conn, setup_data):
        html = _transfer(_client(full_app, full_db_conn), setup_data).get_data(as_text=True)
        assert "Enter the kg for at least one dish" in html and _invoices(full_db_conn) == []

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

    def test_invoice_page_shows_outlet_details_lines_gst_and_total(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        html = _transfer(client, setup_data, gst="5", idli="2.5", sambar="4").get_data(as_text=True)
        for text in ("INV-0001", "Shipped", "Anna Nagar", "Moksha Foods LLP", "Chennai", "Ravi", "9840012345",
                     "Idli Batter", "Sambar", "500.00", "602.00", "1,102.00", "55.10", "1,157.10", "Morning Shipment"):
            assert text in html

    def test_rate_changes_later_do_not_rewrite_an_existing_invoice(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        _transfer(client, setup_data, idli="2")
        svc.update_dish(full_db_conn, setup_data["idli"], "Idli Batter", "999")
        svc.update_outlet(full_db_conn, setup_data["outlet"], "Renamed", "", "", "", "")
        (inv,) = _invoices(full_db_conn)
        assert inv["total"] == 400 and inv["franchiseName"] == "Anna Nagar"
        assert svc.get_invoice(full_db_conn, inv["id"])["lines"][0]["ratePerKg"] == 200


class TestEditInvoice:
    def test_edit_page_shows_the_lines_and_dishes_that_can_be_added(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        _transfer(client, setup_data, idli="2")
        inv_id = _invoices(full_db_conn)[0]["id"]
        html = client.get(f"/franchise/invoices/{inv_id}/edit").get_data(as_text=True)
        assert "Idli Batter" in html and "Remove" in html and "Sambar" in html and "add" in html

    def test_remove_an_item_and_totals_follow(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        _transfer(client, setup_data, gst="5", idli="2.5", sambar="4")
        inv_id = _invoices(full_db_conn)[0]["id"]
        sambar_line = [l for l in svc.get_invoice(full_db_conn, inv_id)["lines"] if l["dishName"] == "Sambar"][0]
        idli_line = [l for l in svc.get_invoice(full_db_conn, inv_id)["lines"] if l["dishName"] == "Idli Batter"][0]
        html = _post(client, f"/franchise/invoices/{inv_id}/edit", shipmentId=setup_data["morning"],
                     invoiceDate="2026-12-08", gst="5", **{f"kg_{idli_line['id']}": "2.5", f"kg_{sambar_line['id']}": "4",
                                                          f"remove_{sambar_line['id']}": "on"}).get_data(as_text=True)
        assert "updated" in html
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert [l["dishName"] for l in inv["lines"]] == ["Idli Batter"]
        assert (inv["subtotal"], inv["gstAmount"], inv["total"]) == (500, 25, 525)
        assert inv["status"] == "SHIPPED"

    def test_change_quantity_gst_shipment_and_keep_the_old_rate(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        _transfer(client, setup_data, idli="2")
        inv_id = _invoices(full_db_conn)[0]["id"]
        line = svc.get_invoice(full_db_conn, inv_id)["lines"][0]
        svc.update_dish(full_db_conn, setup_data["idli"], "Idli Batter", "999")
        _post(client, f"/franchise/invoices/{inv_id}/edit", shipmentId=setup_data["evening"], invoiceDate="2026-12-09",
              gst="18", **{f"kg_{line['id']}": "5"})
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert (inv["shipmentName"], inv["invoiceDate"], inv["gstRate"]) == ("Evening Shipment", "2026-12-09", 18)
        assert inv["lines"][0]["qtyKg"] == 5 and inv["lines"][0]["ratePerKg"] == 200
        assert (inv["subtotal"], inv["gstAmount"], inv["total"]) == (1000, 180, 1180)

    def test_add_a_dish_at_todays_cost(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        _transfer(client, setup_data, idli="2")
        inv_id = _invoices(full_db_conn)[0]["id"]
        line = svc.get_invoice(full_db_conn, inv_id)["lines"][0]
        _post(client, f"/franchise/invoices/{inv_id}/edit", shipmentId=setup_data["morning"], invoiceDate="2026-12-08",
              gst="0", **{f"kg_{line['id']}": "2", f"add_{setup_data['sambar']}": "2"})
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert sorted(l["dishName"] for l in inv["lines"]) == ["Idli Batter", "Sambar"]
        assert inv["total"] == 400 + 301

    def test_blank_kg_also_drops_a_line(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        _transfer(client, setup_data, idli="2", sambar="1")
        inv_id = _invoices(full_db_conn)[0]["id"]
        lines = {l["dishName"]: l for l in svc.get_invoice(full_db_conn, inv_id)["lines"]}
        _post(client, f"/franchise/invoices/{inv_id}/edit", shipmentId=setup_data["morning"], invoiceDate="2026-12-08",
              gst="0", **{f"kg_{lines['Idli Batter']['id']}": "", f"kg_{lines['Sambar']['id']}": "1"})
        assert [l["dishName"] for l in svc.get_invoice(full_db_conn, inv_id)["lines"]] == ["Sambar"]

    def test_cannot_remove_every_item_and_nothing_changes(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        _transfer(client, setup_data, idli="2")
        inv_id = _invoices(full_db_conn)[0]["id"]
        line = svc.get_invoice(full_db_conn, inv_id)["lines"][0]
        html = _post(client, f"/franchise/invoices/{inv_id}/edit", shipmentId=setup_data["morning"],
                     invoiceDate="2026-12-08", gst="0", **{f"kg_{line['id']}": "2", f"remove_{line['id']}": "on"}).get_data(as_text=True)
        assert "at least one item" in html
        assert len(svc.get_invoice(full_db_conn, inv_id)["lines"]) == 1

    def test_bad_values_leave_the_invoice_untouched(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        _transfer(client, setup_data, idli="2")
        inv_id = _invoices(full_db_conn)[0]["id"]
        line = svc.get_invoice(full_db_conn, inv_id)["lines"][0]
        for gst, kg in (("7", "2"), ("0", "abc"), ("0", "-1")):
            _post(client, f"/franchise/invoices/{inv_id}/edit", shipmentId=setup_data["morning"],
                  invoiceDate="2026-12-08", gst=gst, **{f"kg_{line['id']}": kg})
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert (inv["total"], inv["gstRate"], inv["lines"][0]["qtyKg"]) == (400, 0, 2)

    def test_unknown_invoice_is_a_404(self, full_app, full_db_conn):
        client = _client(full_app, full_db_conn)
        assert client.get("/franchise/invoices/nope").status_code == 404
        assert client.get("/franchise/invoices/nope/edit").status_code == 404

    def test_edit_still_works_after_the_shipment_is_removed_from_setup(self, full_app, full_db_conn, setup_data):
        client = _client(full_app, full_db_conn)
        _transfer(client, setup_data, shipment="evening", idli="2")
        inv_id = _invoices(full_db_conn)[0]["id"]
        svc.remove_shipment(full_db_conn, setup_data["evening"])
        line = svc.get_invoice(full_db_conn, inv_id)["lines"][0]
        assert client.get(f"/franchise/invoices/{inv_id}/edit").status_code == 200
        _post(client, f"/franchise/invoices/{inv_id}/edit", shipmentId=setup_data["evening"], invoiceDate="2026-12-08",
              gst="0", **{f"kg_{line['id']}": "3"})
        assert svc.get_invoice(full_db_conn, inv_id)["lines"][0]["qtyKg"] == 3

