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
        html = _post(client, "/admin/franchise/reprice", confirm="yes", ids=[inv_id]).get_data(as_text=True)
        assert "1 invoice re-priced" in html
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert [(l["qtyKg"], l["ratePerKg"], l["amount"]) for l in inv["lines"]] == [(10, 73.8, 738.0), (2, 50, 100.0)]
        assert (inv["subtotal"], inv["gstAmount"], inv["total"]) == (838.0, 41.9, 879.9)
        assert inv["paymentStatus"] == "PAID" and inv["gstRate"] == 5 and inv["invoiceDate"] == "2026-12-01"
        assert "Nothing to change" in client.get("/admin/franchise/reprice").get_data(as_text=True)

    def test_needs_the_confirm_box_and_admin(self, full_app, full_db_conn, branch_id):
        d, inv_id = self._old_invoice(full_db_conn)
        client = _admin(full_app, full_db_conn)
        assert "Tick the box" in _post(client, "/admin/franchise/reprice", ids=[inv_id]).get_data(as_text=True)
        assert "Tick at least one" in _post(client, "/admin/franchise/reprice", confirm="yes").get_data(as_text=True)
        assert svc.get_invoice(full_db_conn, inv_id)["total"] == 1155.0
        other = full_app.test_client()
        _, username, password = make_user(full_db_conn, "MANAGER", branch_id)
        login(other, username, password)
        resp = other.post("/admin/franchise/reprice", data={"_csrf_token": csrf_token(other), "confirm": "yes", "ids": [inv_id]})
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


class TestInvoiceHistory:
    def _setup_old(self, conn, paid=False):
        return TestRepriceExistingInvoices()._old_invoice(conn, paid=paid)

    def test_reprice_saves_every_invoice_as_a_history_copy_with_the_old_amounts(self, full_app, full_db_conn):
        d, inv_id = self._setup_old(full_db_conn, paid=True)
        original = svc.get_invoice(full_db_conn, inv_id)
        result = svc.reprice_invoices(full_db_conn)
        assert result["count"] == 1 and result["history"] == 1
        history = svc.list_history_invoices(full_db_conn)
        assert [h["invoiceNumber"] for h in history] == [original["invoiceNumber"] + "_history"]
        copy = svc.get_invoice(full_db_conn, history[0]["id"])
        assert copy["status"] == "HISTORY" and copy["total"] == original["total"] == 1155.0
        assert [(l["dishName"], l["qtyKg"], l["ratePerKg"], l["amount"]) for l in copy["lines"]] == \
               [(l["dishName"], l["qtyKg"], l["ratePerKg"], l["amount"]) for l in original["lines"]]
        assert svc.get_invoice(full_db_conn, inv_id)["total"] == 879.9      # the live one is re-priced

    def test_history_copies_are_never_counted(self, full_db_conn):
        d, inv_id = self._setup_old(full_db_conn)
        svc.reprice_invoices(full_db_conn)
        assert len(svc.list_invoices(full_db_conn, days=None)) == 1
        assert svc.payment_summary(full_db_conn, None)["total"] == 1
        assert svc.shipment_days(full_db_conn, None, "2026-01-01", "2026-12-31")["invoiceCount"] == 1

    def test_running_it_again_does_not_make_more_copies_and_new_numbers_ignore_history(self, full_db_conn):
        d, inv_id = self._setup_old(full_db_conn)
        svc.reprice_invoices(full_db_conn)
        assert svc.reprice_invoices(full_db_conn)["history"] == 0
        assert len(svc.list_history_invoices(full_db_conn)) == 1
        user = make_user(full_db_conn, "ADMIN", None)[0]
        new_id = svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-05", "0", {d["dish"]: "1"})
        assert svc.get_invoice(full_db_conn, new_id)["invoiceNumber"] == "INV-0002"

    def test_a_history_copy_can_be_edited_even_though_it_was_paid(self, full_app, full_db_conn):
        d, inv_id = self._setup_old(full_db_conn, paid=True)
        svc.reprice_invoices(full_db_conn)
        hist_id = svc.list_history_invoices(full_db_conn)[0]["id"]
        client = _admin(full_app, full_db_conn)
        assert "marked paid" not in client.get(f"/franchise/invoices/{hist_id}/edit").get_data(as_text=True)
        line = svc.get_invoice(full_db_conn, hist_id)["lines"][1]["id"]
        _post(client, f"/franchise/invoices/{hist_id}/edit", gst="0", **{f"remove_{line}": "on"})
        copy = svc.get_invoice(full_db_conn, hist_id)
        assert len(copy["lines"]) == 1 and copy["total"] == 1000.0 and copy["status"] == "HISTORY"

    def test_history_copy_has_no_payment_buttons_and_cannot_be_marked_paid(self, full_app, full_db_conn):
        d, inv_id = self._setup_old(full_db_conn)
        svc.reprice_invoices(full_db_conn)
        hist_id = svc.list_history_invoices(full_db_conn)[0]["id"]
        html = _admin(full_app, full_db_conn).get(f"/franchise/invoices/{hist_id}").get_data(as_text=True)
        assert "saved copy of" in html and "Mark as paid" not in html
        try:
            svc.mark_paid(full_db_conn, hist_id)
            assert False, "expected ValueError"
        except ValueError as e:
            assert "history copy" in str(e)

    def test_history_shows_on_the_transfer_page_and_downloads(self, full_app, full_db_conn):
        d, inv_id = self._setup_old(full_db_conn)
        svc.reprice_invoices(full_db_conn)
        client = _admin(full_app, full_db_conn)
        page = client.get("/franchise").get_data(as_text=True)
        assert "Invoice history (1)" in page and "INV-0001_history" in page
        hist_id = svc.list_history_invoices(full_db_conn)[0]["id"]
        resp = client.get(f"/franchise/invoices/{hist_id}/download/csv")
        assert resp.status_code == 200 and "INV-0001_history" in resp.get_data(as_text=True)

    def test_deleting_and_restoring_a_history_copy_keeps_it_history(self, full_db_conn):
        d, inv_id = self._setup_old(full_db_conn)
        svc.reprice_invoices(full_db_conn)
        hist_id = svc.list_history_invoices(full_db_conn)[0]["id"]
        svc.delete_invoice(full_db_conn, hist_id)
        assert svc.list_history_invoices(full_db_conn) == []
        svc.restore_invoice(full_db_conn, hist_id)
        assert svc.get_invoice(full_db_conn, hist_id)["status"] == "HISTORY"

    def test_a_franchisee_never_sees_history(self, full_app, full_db_conn):
        d, inv_id = self._setup_old(full_db_conn)
        svc.reprice_invoices(full_db_conn)
        hist_id = svc.list_history_invoices(full_db_conn)[0]["id"]
        outlet = svc.get_outlet(full_db_conn, d["outlet"])
        user_id, username, password = make_user(full_db_conn, "FRANCHISEE", None)
        svc.link_user_to_outlet(full_db_conn, user_id, d["outlet"])
        client = full_app.test_client()
        login(client, username, password)
        assert client.get(f"/{outlet['slug']}/invoices/{hist_id}").status_code == 404


class TestLinesFollowTheItemsGroup:
    def test_moving_an_item_to_grocery_fixes_its_old_invoice_lines_and_kg_totals(self, full_db_conn):
        d = _setup(full_db_conn)
        user = make_user(full_db_conn, "ADMIN", None)[0]
        # an item that started life as a "dish" (as the bought-in items did), then was moved to grocery
        milk = svc.create_dish(full_db_conn, d["outlet"], "Pricing Milk", "79")
        inv_id = svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-05", "0",
                                    {d["dish"]: "10", milk: "10"})
        assert svc.shipment_days(full_db_conn, None, "2026-12-01", "2026-12-31")["kg"] == 20   # milk counted as kg
        svc.update_dish(full_db_conn, milk, "Pricing Milk", "79", kind="GROCERY")
        lines = {l["dishName"]: l["kind"] for l in svc.get_invoice(full_db_conn, inv_id)["lines"]}
        assert lines == {"Pongal": "DISH", "Pricing Milk": "GROCERY"}
        assert svc.shipment_days(full_db_conn, None, "2026-12-01", "2026-12-31")["kg"] == 10   # only the dish is kg

    def test_saving_an_item_again_in_its_group_syncs_old_lines(self, full_db_conn):
        d = _setup(full_db_conn)
        user = make_user(full_db_conn, "ADMIN", None)[0]
        inv_id = svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-05", "0", {d["grocery"]: "2"})
        full_db_conn.execute("UPDATE FranchiseInvoiceLine SET kind = 'DISH' WHERE invoiceId = ?", (inv_id,))
        full_db_conn.commit()
        svc.update_dish(full_db_conn, d["grocery"], "Pricing Cylinder", "50", kind="GROCERY")
        assert svc.get_invoice(full_db_conn, inv_id)["lines"][0]["kind"] == "GROCERY"


class TestShipmentsTrend:
    def _day(self, conn, d, outlet, morning, evening, date_key, kg_m, kg_e):
        user = make_user(conn, "ADMIN", None)[0]
        a = svc.create_invoice(conn, user, outlet, morning, date_key, "0", {d["dish"]: str(kg_m)})
        b = svc.create_invoice(conn, user, outlet, evening, date_key, "0", {d["dish"]: str(kg_e)})
        return a, b

    def test_the_trend_is_one_bar_per_date_with_the_days_total_spend(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        evening = svc.create_shipment(full_db_conn, "Pricing Evening")
        self._day(full_db_conn, d, d["outlet"], d["shipment"], evening, "2026-12-05", 10, 5)     # 73.80/kg -> 1,107.00
        client = _admin(full_app, full_db_conn)
        html = client.get("/shipments?from=2026-12-04&to=2026-12-06").get_data(as_text=True)
        assert "Daily food cost trend" in html
        assert "Food: \u20b91,107.00" in html and "15 kg" in html and "2 shipments" in html
        assert html.count('class="js-chart-bar"') == 3        # 4th and 6th are shown empty
        assert "No shipment" in html
        # the trend itself never splits morning and evening
        trend_part = html[html.index("Daily food cost trend"):html.index("Day by day")]
        assert "Pricing Morning" not in trend_part and "Pricing Evening" not in trend_part

    def test_day_by_day_table_still_adds_morning_and_evening_into_the_total(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        evening = svc.create_shipment(full_db_conn, "Pricing Evening")
        self._day(full_db_conn, d, d["outlet"], d["shipment"], evening, "2026-12-05", 10, 5)
        html = _admin(full_app, full_db_conn).get("/shipments?from=2026-12-01&to=2026-12-10").get_data(as_text=True)
        assert "Total shipment" in html and "738.00" in html and "369.00" in html and "1,107.00" in html

    def test_a_day_with_only_one_shipment_shows_a_dash_for_the_other(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        evening = svc.create_shipment(full_db_conn, "Pricing Evening")
        user = make_user(full_db_conn, "ADMIN", None)[0]
        svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-05", "0", {d["dish"]: "2"})
        svc.create_invoice(full_db_conn, user, d["outlet"], evening, "2026-12-06", "0", {d["dish"]: "3"})
        html = _admin(full_app, full_db_conn).get("/shipments?from=2026-12-01&to=2026-12-10").get_data(as_text=True)
        assert html.count("&ndash;") >= 4

    def test_a_franchisee_sees_the_trend_for_their_own_outlet(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        evening = svc.create_shipment(full_db_conn, "Pricing Evening")
        self._day(full_db_conn, d, d["outlet"], d["shipment"], evening, "2026-12-05", 10, 5)
        outlet = svc.get_outlet(full_db_conn, d["outlet"])
        user_id, username, password = make_user(full_db_conn, "FRANCHISEE", None)
        svc.link_user_to_outlet(full_db_conn, user_id, d["outlet"])
        client = full_app.test_client()
        login(client, username, password)
        html = client.get(f"/{outlet['slug']}?from=2026-12-01&to=2026-12-10").get_data(as_text=True)
        assert "Daily food cost trend" in html and "1,107.00" in html


class TestShipmentsTwoTrends:
    def test_food_and_groceries_get_their_own_trend_and_add_up_to_the_total(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        cover = svc.create_dish(full_db_conn, d["outlet"], "Parcel cover", "2.5", kind=svc.KIND_GROCERY)
        user = make_user(full_db_conn, "ADMIN", None)[0]
        svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-05", "5", {d["dish"]: "10", cover: "100"})
        html = _admin(full_app, full_db_conn).get("/shipments?from=2026-12-05&to=2026-12-05").get_data(as_text=True)
        food = html[html.index("Daily food cost trend"):html.index("Daily utility and groceries trend")]
        grocery = html[html.index("Daily utility and groceries trend"):html.index("Day by day")]
        assert "Food: \u20b9774.90" in food                        # 738.00 + 5% GST
        assert "Utility and groceries: \u20b9262.50" in grocery    # 250.00 + 5% GST
        assert "1,037.40" in html                                   # the two together: the invoice total

    def test_the_cards_show_food_and_groceries_separately(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        cover = svc.create_dish(full_db_conn, d["outlet"], "Parcel cover", "2.5", kind=svc.KIND_GROCERY)
        user = make_user(full_db_conn, "ADMIN", None)[0]
        for day in ("2026-12-05", "2026-12-06"):
            svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], day, "5", {d["dish"]: "10", cover: "100"})
        client = _admin(full_app, full_db_conn)
        html = client.get("/shipments?from=2026-12-05&to=2026-12-06").get_data(as_text=True)
        cards = html[html.index("Total spend (with GST)"):html.index("Before GST")]
        assert "2,074.80" in cards                                                  # the total
        assert "Food cost (with GST)" in cards and "1,549.80" in cards              # 2 x 774.90
        assert "Utility and groceries (with GST)" in cards and "525.00" in cards    # 2 x 262.50
        empty = client.get("/shipments?from=2026-11-01&to=2026-11-02")
        assert empty.status_code == 200 and "Food cost (with GST)" in empty.get_data(as_text=True)

    def test_a_period_without_groceries_says_so(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        user = make_user(full_db_conn, "ADMIN", None)[0]
        svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-05", "0", {d["dish"]: "2"})
        html = _admin(full_app, full_db_conn).get("/shipments?from=2026-12-05&to=2026-12-05").get_data(as_text=True)
        assert "No utility and groceries items were shipped in this period." in html


class TestRepriceSelected:
    def _three(self, conn):
        """Three invoices made while the dish was a fixed 100/kg: 1 Dec morning, 1 Dec evening, 5 Dec morning."""
        d = _setup(conn)
        conn.execute("UPDATE FranchiseDish SET recipeId = NULL, costPerKg = 100 WHERE id = ?", (d["dish"],))
        conn.commit()
        user = make_user(conn, "ADMIN", None)[0]
        evening = svc.create_shipment(conn, "Pricing Evening")
        a = svc.create_invoice(conn, user, d["outlet"], d["shipment"], "2026-12-01", "0", {d["dish"]: "10"})
        b = svc.create_invoice(conn, user, d["outlet"], evening, "2026-12-01", "0", {d["dish"]: "10"})
        c = svc.create_invoice(conn, user, d["outlet"], d["shipment"], "2026-12-05", "0", {d["dish"]: "10"})
        conn.execute("UPDATE FranchiseDish SET recipeId = ?, marginPct = 23 WHERE id = ?", (d["recipe"], d["dish"]))
        conn.commit()
        return d, evening, a, b, c

    def test_filter_by_date_range_and_shipment(self, full_db_conn):
        d, evening, a, b, c = self._three(full_db_conn)
        both_days = svc.reprice_preview(full_db_conn, "2026-12-01", "2026-12-03")
        assert sorted(p["invoice"]["id"] for p in both_days["invoices"]) == sorted([a, b])
        morning_only = svc.reprice_preview(full_db_conn, shipment_id=d["shipment"])
        assert sorted(p["invoice"]["id"] for p in morning_only["invoices"]) == sorted([a, c])
        one = svc.reprice_preview(full_db_conn, "2026-12-05", "2026-12-05", d["shipment"])
        assert [p["invoice"]["id"] for p in one["invoices"]] == [c]

    def test_only_the_ticked_invoices_change_and_only_they_get_a_history_copy(self, full_app, full_db_conn):
        d, evening, a, b, c = self._three(full_db_conn)
        client = _admin(full_app, full_db_conn)
        html = _post(client, "/admin/franchise/reprice", confirm="yes", ids=[a, c]).get_data(as_text=True)
        assert "2 invoices re-priced" in html
        assert svc.get_invoice(full_db_conn, a)["total"] == 738.0 and svc.get_invoice(full_db_conn, c)["total"] == 738.0
        assert svc.get_invoice(full_db_conn, b)["total"] == 1000.0           # not ticked: untouched
        assert sorted(h["originalNumber"] for h in svc.list_history_invoices(full_db_conn)) == sorted(
            [svc.get_invoice(full_db_conn, a)["invoiceNumber"], svc.get_invoice(full_db_conn, c)["invoiceNumber"]])

    def test_the_page_lists_the_filtered_invoices_with_tick_boxes(self, full_app, full_db_conn):
        d, evening, a, b, c = self._three(full_db_conn)
        html = _admin(full_app, full_db_conn).get(
            f"/admin/franchise/reprice?from=2026-12-01&to=2026-12-03&shipmentId={d['shipment']}").get_data(as_text=True)
        assert f'value="{a}"' in html and f'value="{b}"' not in html and f'value="{c}"' not in html
        assert "Pricing Morning" in html and "Show invoices" in html

    def test_an_unknown_id_is_ignored(self, full_db_conn):
        d, evening, a, b, c = self._three(full_db_conn)
        assert svc.reprice_invoices(full_db_conn, ["nope"])["count"] == 0
        assert svc.get_invoice(full_db_conn, a)["total"] == 1000.0


class TestInvoiceListShowsEverything:
    def test_more_than_fifty_invoices_are_all_listed_including_the_oldest(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        user = make_user(full_db_conn, "ADMIN", None)[0]
        from app.dates import today_key, shift_date_key
        first = None
        for i in range(60):
            day = shift_date_key(today_key(), -(i % 25))
            inv_id = svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], day, "0", {d["dish"]: "1"})
            if i == 24:
                first = inv_id           # a 24-day-old invoice, among the oldest
        oldest_number = svc.get_invoice(full_db_conn, first)["invoiceNumber"]
        html = _admin(full_app, full_db_conn).get("/franchise?days=30").get_data(as_text=True)
        assert "Invoices <span" in html and "(60)" in html
        assert oldest_number in html
        assert html.count('name="ids"') == 60


class TestRepriceAtAGivenMargin:
    def _invoice_with_dish_margin(self, conn, dish_margin):
        d = _setup(conn)
        conn.execute("UPDATE FranchiseDish SET marginPct = ? WHERE id = ?", (dish_margin, d["dish"]))
        conn.commit()
        user = make_user(conn, "ADMIN", None)[0]
        inv_id = svc.create_invoice(conn, user, d["outlet"], d["shipment"], "2026-12-01", "0", {d["dish"]: "10", d["grocery"]: "2"})
        return d, inv_id

    def test_the_margin_box_prices_recipe_dishes_at_that_margin_not_the_dishs_own(self, full_db_conn):
        d, inv_id = self._invoice_with_dish_margin(full_db_conn, 40)           # made at 40%: 60 x 1.40 = 84.00
        assert svc.get_invoice(full_db_conn, inv_id)["lines"][0]["ratePerKg"] == 84.0
        assert svc.reprice_preview(full_db_conn)["invoices"] == []              # the dish itself is still 40%
        preview = svc.reprice_preview(full_db_conn, margin=23)
        assert [p["newTotal"] for p in preview["invoices"]] == [838.0]          # 10 x 73.80 + 2 x 50
        result = svc.reprice_invoices(full_db_conn, [inv_id], margin=23)
        inv = svc.get_invoice(full_db_conn, inv_id)
        assert result["count"] == 1 and inv["lines"][0]["ratePerKg"] == 73.8 and inv["total"] == 838.0
        assert inv["lines"][1]["ratePerKg"] == 50                               # grocery keeps its set price

    def test_the_page_takes_the_margin_and_reports_it(self, full_app, full_db_conn):
        d, inv_id = self._invoice_with_dish_margin(full_db_conn, 40)
        client = _admin(full_app, full_db_conn)
        page = client.get("/admin/franchise/reprice?margin=23").get_data(as_text=True)
        assert "At a <strong>23%</strong> margin" in page and f'value="{inv_id}"' in page
        html = _post(client, "/admin/franchise/reprice", confirm="yes", ids=[inv_id], margin="23").get_data(as_text=True)
        assert "re-priced at a 23% margin" in html
        assert svc.get_invoice(full_db_conn, inv_id)["total"] == 838.0

    def test_a_bad_margin_is_explained(self, full_app, full_db_conn):
        d, inv_id = self._invoice_with_dish_margin(full_db_conn, 40)
        client = _admin(full_app, full_db_conn)
        assert "Margin % must be a number" in client.get("/admin/franchise/reprice?margin=abc").get_data(as_text=True)
        html = _post(client, "/admin/franchise/reprice", confirm="yes", ids=[inv_id], margin="-5").get_data(as_text=True)
        assert "Margin %" in html and svc.get_invoice(full_db_conn, inv_id)["total"] != 838.0


class TestInvoiceFoodAndGrocerySections:
    LINES = [{"dishId": "a", "dishName": "Sambar", "kind": "DISH", "qtyKg": 2, "ratePerKg": 100.0, "amount": 200.0},
             {"dishId": "b", "dishName": "Parcel cover", "kind": "GROCERY", "qtyKg": 10, "ratePerKg": 2.5, "amount": 25.0},
             {"dishId": "c", "dishName": "Rasam", "kind": "DISH", "qtyKg": 1, "ratePerKg": 80.5, "amount": 80.5}]

    def invoice(self):
        return {"invoiceNumber": "INV-0001", "invoiceDate": "2026-12-01", "franchiseName": "Outlet", "location": "",
                "shipmentName": "Morning", "lines": self.LINES, "subtotal": 305.5, "gstRate": 0, "gstAmount": 0.0,
                "total": 305.5, "paymentStatus": "UNPAID"}

    def test_food_comes_first_and_each_part_has_its_subtotal(self):
        from app.services.franchise import invoice_sections
        parts = invoice_sections(self.LINES)
        assert [(p["title"], p["subtotal"], len(p["lines"])) for p in parts] == [
            ("Food", 280.5, 2), ("Utility and groceries", 25.0, 1)]
        assert [p["title"] for p in invoice_sections(self.LINES[1:2])] == ["Utility and groceries"]

    def test_one_bill_in_every_download(self):
        from app.services import franchise_export as export
        pdf = export.build("pdf", [self.invoice()])
        assert pdf.count(b"/Type /Page ") == 1
        assert pdf.index(b"Food subtotal") < pdf.index(b"Parcel cover") < pdf.index(b"Utility and groceries subtotal")
        text = export.build("csv", [self.invoice()]).decode("utf-8-sig")
        assert text.index("Rasam") < text.index("Food subtotal") < text.index("Parcel cover")

    def test_a_line_saved_before_its_item_became_grocery_is_listed_with_groceries(self, full_db_conn):
        from app.services import franchise as svc
        svc.ensure_schema(full_db_conn)
        outlet = svc.create_outlet(full_db_conn, "Sections", "Here", "", "", "")
        dish = svc.create_dish(full_db_conn, outlet, "Parcel cover", "2.5", kind=svc.KIND_GROCERY)
        lines = svc._apply_dish_kinds(full_db_conn, [{"dishId": dish, "kind": "DISH"}])
        assert lines[0]["kind"] == svc.KIND_GROCERY

    def test_invoice_page_shows_both_headings_in_one_bill(self, full_app, full_db_conn):
        from app.services import franchise as svc
        client = _admin(full_app, full_db_conn)
        svc.ensure_schema(full_db_conn)
        outlet = svc.create_outlet(full_db_conn, "Screen", "Here", "", "", "")
        food = svc.create_dish(full_db_conn, outlet, "Sambar", "100")
        item = svc.create_dish(full_db_conn, outlet, "Parcel cover", "2.5", kind=svc.KIND_GROCERY)
        shipment = svc.create_shipment(full_db_conn, "Screen shipment")
        invoice = svc.create_invoice(full_db_conn, None, outlet, shipment, "2026-07-01", "0", {food: "2", item: "10"})
        full_db_conn.commit()
        html = client.get(f"/franchise/invoices/{invoice}").get_data(as_text=True)
        assert html.index("Food subtotal") < html.index("Utility and groceries subtotal")
        assert html.count('class="totals-table"') == 1


class TestInvoiceLunchSection:
    LUNCH = ["Bisi Bele Bath", "Veg Biriyani", "Curd Rice", "Variety Rice of the Day", "Poriyal", "Kurma"]

    def test_the_six_lunch_dishes_get_their_own_part(self):
        from app.services.franchise import invoice_sections
        lines = [{"dishName": n, "kind": "DISH", "amount": 10.0} for n in ["Pongal", "Avial", *self.LUNCH, "curd  RICE"]]
        lines.append({"dishName": "Parcel cover", "kind": "GROCERY", "amount": 5.0})
        assert [(p["title"], p["subtotal"], len(p["lines"])) for p in invoice_sections(lines)] == [
            ("Food", 20.0, 2), ("Lunch", 70.0, 7), ("Utility and groceries", 5.0, 1)]

    def test_lunch_has_its_own_part_on_every_franchise_screen(self, full_app, full_db_conn):
        d = _setup(full_db_conn)
        rice = svc.create_dish(full_db_conn, d["outlet"], "Curd Rice", "100")
        cover = svc.create_dish(full_db_conn, d["outlet"], "Parcel cover", "2.5", kind=svc.KIND_GROCERY)
        user = make_user(full_db_conn, "ADMIN", None)[0]
        inv = svc.create_invoice(full_db_conn, user, d["outlet"], d["shipment"], "2026-12-05", "0",
                                 {d["dish"]: "10", rice: "2", cover: "100"})
        saved = svc.get_invoice(full_db_conn, inv)
        parts = {s["title"]: s["subtotal"] for s in saved["sections"]}
        assert set(parts) == {"Food", "Lunch", "Utility and groceries"}
        assert "*Lunch*\n2. Curd Rice - 2 kg\n\nTotal: 12 kg" in svc.invoice_indent_message(saved)
        client = _admin(full_app, full_db_conn)
        page = client.get(f"/franchise/invoices/{inv}").get_data(as_text=True)
        assert page.index("Food subtotal") < page.index("Lunch subtotal") < page.index("Utility and groceries subtotal")
        entry = client.get(f"/franchise?franchiseId={d['outlet']}").get_data(as_text=True)
        assert "Lunch items</h3>" in entry and 'data-section="Lunch"' in entry
        edit = client.get(f"/franchise/invoices/{inv}/edit").get_data(as_text=True)
        assert edit.index("<strong>Food</strong>") < edit.index("<strong>Lunch</strong>") < edit.index("Curd Rice")
        assert "Lunch items (1)" in client.get(f"/admin/franchise?outletId={d['outlet']}").get_data(as_text=True)
        html = client.get("/shipments?from=2026-12-05&to=2026-12-05").get_data(as_text=True)
        food = html[html.index("Food cost (with GST)"):html.index("Lunch cost (with GST)")]
        lunch = html[html.index("Lunch cost (with GST)"):html.index("Utility and groceries (with GST)")]
        assert f"{parts['Food']:,.2f}" in food and f"{parts['Lunch']:,.2f}" in lunch
        assert "Daily lunch cost trend" in html
        assert 'data-day="2026-12-05"' in html and 'id="day-2026-12-05"' in html
