"""Franchise pricing from recipes (cost per kg + margin %), Grocery and utility items,
the combined-rate invoice and the PDF / CSV / Excel downloads."""
from __future__ import annotations

import io
import sqlite3
import zipfile

from app.services import franchise as svc
from tests.conftest import csrf_token, login, make_user
from tests.test_e2e_recipe_rematch_yield import _item, _recipe


def _admin(full_app, conn):
    client = full_app.test_client()
    _, username, password = make_user(conn, "ADMIN", None)
    login(client, username, password)
    return client


def _post(client, url, **data):
    return client.post(url, data={"_csrf_token": csrf_token(client), **data}, follow_redirects=True)


def _setup(conn):
    """An outlet with a shipment, a recipe-priced dish (cost 60/kg) and a grocery item (50)."""
    rice = _item(conn, "Pricing Test Rice", "Kg", price=100)
    oil = _item(conn, "Pricing Test Oil", "Litre", price=200)
    recipe_id, _ = _recipe(conn, "Pricing Test Pongal", [("Rice", 2, "kg", rice), ("Oil", 0.5, "litre", oil)], litres=5)
    outlet = svc.create_outlet(conn, "Pricing Outlet", "Anna Nagar", "Owner", "Co", "9999999999")
    shipment = svc.create_shipment(conn, "Pricing Morning")
    dish = svc.create_dish(conn, outlet, "Pongal", None, recipe_id=recipe_id)  # default margin
    grocery = svc.create_dish(conn, outlet, "Pricing Cylinder", "50", kind=svc.KIND_GROCERY)
    return {"outlet": outlet, "shipment": shipment, "recipe": recipe_id, "dish": dish, "grocery": grocery}


class TestRecipePricing:
    def test_default_margin_is_23_percent(self, full_db_conn):
        d = _setup(full_db_conn)
        dish = svc.list_dishes(full_db_conn, d["outlet"], svc.KIND_DISH)[0]
        assert dish["marginPct"] == 23 and dish["recipeCostPerKg"] == 60 and dish["rate"] == 73.8

    def test_admin_can_change_each_dishs_margin(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        client = _admin(full_app, full_db_conn)
        html = _post(client, f"/admin/franchise/dishes/{d['dish']}/update", franchiseId=d["outlet"], name="Pongal",
                     kind="DISH", recipeId=d["recipe"], margin="40").get_data(as_text=True)
        assert "Saved" in html
        assert svc.list_dishes(full_db_conn, d["outlet"], svc.KIND_DISH)[0]["rate"] == 84.0

    def test_blank_margin_keeps_the_current_one(self, full_db_conn):
        d = _setup(full_db_conn)
        svc.update_dish(full_db_conn, d["dish"], "Pongal", None, margin="10")
        svc.update_dish(full_db_conn, d["dish"], "Pongal", None, margin="")
        assert svc.list_dishes(full_db_conn, d["outlet"], svc.KIND_DISH)[0]["marginPct"] == 10

    def test_recipe_price_change_flows_into_new_transfers_only(self, full_db_conn):
        d = _setup(full_db_conn)
        user = make_user(full_db_conn, "ADMIN", None)[0]
        inv1 = svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-01", "0", {d["dish"]: "10"})
        full_db_conn.execute("UPDATE Item SET purchasePrice = 200 WHERE name = 'Pricing Test Rice'")
        full_db_conn.commit()
        inv2 = svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-02", "0", {d["dish"]: "10"})
        assert svc.get_invoice(full_db_conn, inv1)["lines"][0]["ratePerKg"] == 73.8
        assert svc.get_invoice(full_db_conn, inv2)["lines"][0]["ratePerKg"] == 123.0   # rice now 200: (400 + 100) / 5 = 100 per kg, plus 23%

    def test_a_dish_with_no_recipe_batch_size_cannot_be_transferred(self, full_db_conn):
        d = _setup(full_db_conn)
        full_db_conn.execute("UPDATE Recipe SET servesVolumeLitre = NULL WHERE id = ?", (d["recipe"],))
        full_db_conn.commit()
        user = make_user(full_db_conn, "ADMIN", None)[0]
        try:
            svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-01", "0", {d["dish"]: "1"})
            assert False, "expected ValueError"
        except ValueError as e:
            assert "no batch size" in str(e)


class TestGroceryAndInvoice:
    def test_transfer_with_dishes_and_grocery_keeps_them_apart(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        client = _admin(full_app, full_db_conn)
        page = client.get(f"/franchise?franchiseId={d['outlet']}").get_data(as_text=True)
        assert "Grocery and utility items" in page and "Pricing Cylinder" in page
        _post(client, "/franchise/transfer", franchiseId=d["outlet"], shipmentId=d["shipment"], invoiceDate="2026-12-03",
              gst="5", **{f"kg_{d['dish']}": "10", f"kg_{d['grocery']}": "2"})
        inv = svc.get_invoice(full_db_conn, full_db_conn.execute("SELECT id FROM FranchiseInvoice").fetchone()[0])
        kinds = [(l["dishName"], l["kind"], l["qtyKg"], l["ratePerKg"], l["amount"]) for l in inv["lines"]]
        assert kinds == [("Pongal", "DISH", 10, 73.8, 738.0), ("Pricing Cylinder", "GROCERY", 2, 50, 100.0)]
        assert inv["subtotal"] == 838.0 and inv["gstAmount"] == 41.9 and inv["total"] == 879.9

    def test_invoice_shows_only_the_combined_rate(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        client = _admin(full_app, full_db_conn)
        _post(client, "/franchise/transfer", franchiseId=d["outlet"], shipmentId=d["shipment"], invoiceDate="2026-12-03",
              gst="0", **{f"kg_{d['dish']}": "1"})
        inv_id = full_db_conn.execute("SELECT id FROM FranchiseInvoice").fetchone()[0]
        html = client.get(f"/franchise/invoices/{inv_id}").get_data(as_text=True)
        assert "73.80" in html and "Margin" not in html and "ood cost" not in html and "60.00" not in html

    def test_indent_lists_grocery_separately_without_prices(self, full_db_conn):
        d = _setup(full_db_conn)
        user = make_user(full_db_conn, "ADMIN", None)[0]
        inv = svc.get_invoice(full_db_conn, svc.create_invoice(
            full_db_conn, user, d["outlet"], d["shipment"], "2026-12-03", "0", {d["dish"]: "10", d["grocery"]: "2"}))
        text = svc.invoice_indent_message(inv)
        assert "1. Pongal - 10 kg" in text and "Total: 10 kg" in text
        assert "*Grocery and utility items*" in text and "1. Pricing Cylinder - 2" in text and "73" not in text

    def test_grocery_can_be_added_when_editing_an_invoice(self, full_db_conn):
        d = _setup(full_db_conn)
        user = make_user(full_db_conn, "ADMIN", None)[0]
        inv_id = svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-03", "0", {d["dish"]: "1"})
        svc.update_invoice(full_db_conn, inv_id, "0", set(), {d["grocery"]: "3"})
        lines = svc.get_invoice(full_db_conn, inv_id)["lines"]
        assert [(l["dishName"], l["kind"], l["amount"]) for l in lines] == [("Pongal", "DISH", 73.8), ("Pricing Cylinder", "GROCERY", 150.0)]

    def test_setup_page_has_the_grocery_heading(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        html = _admin(full_app, full_db_conn).get(f"/admin/franchise?outletId={d['outlet']}").get_data(as_text=True)
        assert "Grocery and utility items" in html and "Margin %" in html and "Pricing Test Pongal" in html


class TestDownloads:
    def _two_invoices(self, conn):
        d = _setup(conn)
        user = make_user(conn, "ADMIN", None)[0]
        a = svc.create_invoice(conn, user, d["outlet"], d["shipment"], "2026-12-01", "5", {d["dish"]: "10", d["grocery"]: "2"})
        b = svc.create_invoice(conn, user, d["outlet"], d["shipment"], "2026-12-02", "0", {d["dish"]: "4"})
        return d, a, b

    def test_single_invoice_in_all_three_formats(self, full_app, full_db_conn):
        d, a, _ = self._two_invoices(full_db_conn)
        client = _admin(full_app, full_db_conn)
        pdf = client.get(f"/franchise/invoices/{a}/download/pdf")
        assert pdf.status_code == 200 and pdf.data[:5] == b"%PDF-" and b"%%EOF" in pdf.data
        assert "attachment" in pdf.headers["Content-Disposition"] and ".pdf" in pdf.headers["Content-Disposition"]
        assert b"Pongal" in pdf.data and b"879.90" in pdf.data
        csv_resp = client.get(f"/franchise/invoices/{a}/download/csv").get_data(as_text=True)
        assert "Pongal" in csv_resp and "Pricing Cylinder" in csv_resp and "879.9" in csv_resp
        xlsx = client.get(f"/franchise/invoices/{a}/download/xlsx")
        assert zipfile.ZipFile(io.BytesIO(xlsx.data)).namelist()  # a real xlsx (zip)

    def test_excel_has_an_invoices_sheet_and_an_items_sheet(self, full_app, full_db_conn):
        from openpyxl import load_workbook
        d, a, b = self._two_invoices(full_db_conn)
        client = _admin(full_app, full_db_conn)
        resp = client.post("/franchise/invoices/download", data={"_csrf_token": csrf_token(client), "fmt": "xlsx",
                                                                  "scope": "selected", "ids": [a, b]})
        wb = load_workbook(io.BytesIO(resp.data))
        assert wb.sheetnames == ["Invoices", "Items"]
        assert wb["Invoices"].max_row == 3 and wb["Items"].max_row == 4   # header + 2 invoices / header + 3 items

    def test_bulk_pdf_has_a_page_per_invoice(self, full_app, full_db_conn):
        d, a, b = self._two_invoices(full_db_conn)
        client = _admin(full_app, full_db_conn)
        resp = client.post("/franchise/invoices/download", data={"_csrf_token": csrf_token(client), "fmt": "pdf",
                                                                  "scope": "selected", "ids": [a, b]})
        assert resp.data.count(b"/Type /Page ") == 2 and "to" in resp.headers["Content-Disposition"]

    def test_download_all_shown_respects_the_date_filter(self, full_app, full_db_conn):
        self._two_invoices(full_db_conn)
        client = _admin(full_app, full_db_conn)
        resp = client.post("/franchise/invoices/download", data={
            "_csrf_token": csrf_token(client), "fmt": "csv", "scope": "all", "from": "2026-12-02", "to": "2026-12-02"})
        text = resp.get_data(as_text=True)
        assert "INV-" in text and text.count("Pongal") == 1 and "Pricing Cylinder" not in text

    def test_nothing_ticked_is_reported_and_deleted_invoices_are_not_downloadable(self, full_app, full_db_conn):
        d, a, _ = self._two_invoices(full_db_conn)
        client = _admin(full_app, full_db_conn)
        html = _post(client, "/franchise/invoices/download", fmt="csv", scope="selected").get_data(as_text=True)
        assert "Tick the invoices" in html
        svc.delete_invoice(full_db_conn, a)
        assert client.get(f"/franchise/invoices/{a}/download/pdf").status_code == 404

    def test_other_roles_cannot_download(self, full_app, full_db_conn, branch_id):
        d, a, _ = self._two_invoices(full_db_conn)
        client = full_app.test_client()
        _, username, password = make_user(full_db_conn, "KITCHEN", branch_id)
        login(client, username, password)
        assert client.get(f"/franchise/invoices/{a}/download/pdf").status_code in (302, 403)

    def test_a_bad_format_is_a_404(self, full_app, full_db_conn):
        d, a, _ = self._two_invoices(full_db_conn)
        assert _admin(full_app, full_db_conn).get(f"/franchise/invoices/{a}/download/docx").status_code == 404


class TestRepriceExistingInvoices:
    def _old_invoice(self, conn, paid=False):
        """An invoice made while the dish had a fixed price of 100/kg and the grocery item 50."""
        d = _setup(conn)
        conn.execute("UPDATE FranchiseDish SET recipeId = NULL, costPerKg = 100 WHERE id = ?", (d["dish"],))
        conn.commit()
        user = make_user(conn, "ADMIN", None)[0]
        inv_id = svc.create_invoice(conn, user, d["outlet"], d["shipment"], "2026-12-01", "5",
                                    {d["dish"]: "10", d["grocery"]: "2"})
        if paid:
            svc.mark_paid(conn, inv_id, "2026-12-02")
        conn.execute("UPDATE FranchiseDish SET recipeId = ?, marginPct = 23 WHERE id = ?", (d["recipe"], d["dish"]))
        conn.commit()
        return d, inv_id

    def test_preview_shows_old_and_new_without_changing_anything(self, full_app, full_db_conn):
        d, inv_id = self._old_invoice(full_db_conn)
        html = _admin(full_app, full_db_conn).get("/admin/franchise/reprice").get_data(as_text=True)
        assert "1,155.00" in html and "838.00" not in html and "879.90" in html   # old 1100+5% / new 738+100 +5%
        assert svc.get_invoice(full_db_conn, inv_id)["total"] == 1155.0

    def test_apply_reprices_every_invoice_including_paid_and_keeps_quantities(self, full_app, full_db_conn):
        d, inv_id = self._old_invoice(full_db_conn, paid=True)
        client = _admin(full_app, full_db_conn)
        html = _post(client, "/admin/franchise/reprice", confirm="yes").get_data(as_text=True)
        assert "1 invoice re-priced" in html
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert [(l["qtyKg"], l["ratePerKg"], l["amount"]) for l in inv["lines"]] == [(10, 73.8, 738.0), (2, 50, 100.0)]
        assert (inv["subtotal"], inv["gstAmount"], inv["total"]) == (838.0, 41.9, 879.9)
        assert inv["paymentStatus"] == "PAID" and inv["gstRate"] == 5 and inv["invoiceDate"] == "2026-12-01"
        assert "Nothing to change" in client.get("/admin/franchise/reprice").get_data(as_text=True)

    def test_needs_the_confirm_box_and_admin(self, full_app, full_db_conn, branch_id):
        d, inv_id = self._old_invoice(full_db_conn)
        client = _admin(full_app, full_db_conn)
        assert "Tick the box" in _post(client, "/admin/franchise/reprice").get_data(as_text=True)
        assert svc.get_invoice(full_db_conn, inv_id)["total"] == 1155.0
        other = full_app.test_client()
        _, username, password = make_user(full_db_conn, "MANAGER", branch_id)
        login(other, username, password)
        resp = other.post("/admin/franchise/reprice", data={"_csrf_token": csrf_token(other), "confirm": "yes"})
        assert resp.status_code in (302, 403) and svc.get_invoice(full_db_conn, inv_id)["total"] == 1155.0

    def test_an_item_that_cannot_be_priced_or_was_removed_keeps_its_old_rate(self, full_app, full_db_conn):
        d, inv_id = self._old_invoice(full_db_conn)
        svc.remove_dish(full_db_conn, d["grocery"])
        full_db_conn.execute("UPDATE Recipe SET servesVolumeLitre = NULL WHERE id = ?", (d["recipe"],))
        full_db_conn.commit()
        result = svc.reprice_invoices(full_db_conn)
        assert result["count"] == 0   # nothing could be re-priced, so nothing changed
        assert svc.get_invoice(full_db_conn, inv_id)["total"] == 1155.0

    def test_deleted_invoices_are_left_alone(self, full_db_conn):
        d, inv_id = self._old_invoice(full_db_conn)
        svc.delete_invoice(full_db_conn, inv_id)
        assert svc.reprice_invoices(full_db_conn)["count"] == 0
        assert svc.get_invoice(full_db_conn, inv_id)["total"] == 1155.0
