"""Franchise Transfer tab (/franchise) -- send dishes by the kg to a franchise
outlet in a shipment, generate its invoice and track whether it has been paid.
Admin transfers directly; a Manager submits a request that an Admin approves (which
generates the invoice) or rejects --
and the admin setup page for outlets, each outlet's dishes with their food cost,
shipments and the business GST number (/admin/franchise)."""
from __future__ import annotations

import re

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from app.dates import today_key
from app.security import require_role, require_write
from app.services import franchise as svc
from app.services import franchise_export as export
from app.services.recipe_cost import list_recipes

bp = Blueprint("franchise", __name__, url_prefix="/franchise")
admin_bp = Blueprint("franchise_admin", __name__, url_prefix="/admin/franchise")


def _prefixed(prefix: str) -> dict[str, str]:
    """{suffix: value} for every form field named '<prefix><suffix>'."""
    return {k[len(prefix):]: v for k, v in request.form.items() if k.startswith(prefix)}


# --- Transfer & invoices ---

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _date_arg(name: str) -> str:
    """A YYYY-MM-DD from the query string / form, or '' if absent or not a date."""
    raw = (request.values.get(name) or "").strip()
    return raw if _DATE_RE.match(raw) else ""


def _days_arg() -> int | None:
    """The 'last N days' choice for the payment summary and list; None means all time."""
    raw = request.args.get("days", str(svc.DEFAULT_SUMMARY_DAYS))
    if raw == "all":
        return None
    return int(raw) if raw.isdigit() and int(raw) in svc.SUMMARY_DAYS else svc.DEFAULT_SUMMARY_DAYS


@bp.route("", methods=["GET"])
@require_write
def index():
    conn = g.conn
    shipments = svc.list_shipments(conn)
    shipment_id = request.args.get("shipmentId") or (shipments[0]["id"] if shipments else "")
    outlet = svc.get_outlet(conn, request.args.get("franchiseId", ""))
    days = _days_arg()
    payment = request.args.get("payment", "")
    date_from, date_to = _date_arg("from"), _date_arg("to")
    is_admin = g.user["role"] == "ADMIN"
    return render_template(
        "franchise/index.html", outlets=svc.list_outlets(conn), outlet=outlet,
        dishes=svc.list_dishes(conn, outlet["id"]) if outlet else [], shipments=shipments, shipment_id=shipment_id,
        invoices=svc.list_invoices(conn, limit=svc.MAX_EXPORT, days=days, payment=payment,
                                   date_from=date_from or None, date_to=date_to or None),
        payment=payment, days=days, date_from=date_from, date_to=date_to, export_formats=export.FORMATS,
        summary=svc.payment_summary(conn, days), summary_days=svc.SUMMARY_DAYS,
        gst_rates=svc.GST_RATES, gst_labels=svc.GST_LABELS, today=today_key(),
        kitchen_whatsapp=svc.get_kitchen_whatsapp(conn),
        deleted_invoices=svc.list_deleted_invoices(conn) if is_admin else [],
        history_invoices=svc.list_history_invoices(conn),
        pending_requests=svc.list_requests(conn, status=svc.REQ_PENDING) if is_admin else [],
        past_requests=(svc.list_requests(conn, exclude_pending=True, limit=20) if is_admin else []),
        my_requests=(svc.list_requests(conn, user_id=g.user["id"], limit=20) if not is_admin else []),
    )


@bp.route("/transfer", methods=["POST"])
@require_role("ADMIN")
def transfer():
    try:
        invoice_id = svc.create_invoice(
            g.conn, g.user["id"], request.form.get("franchiseId", ""), request.form.get("shipmentId", ""),
            request.form.get("invoiceDate", ""), request.form.get("gst", "0"), _prefixed("kg_"),
        )
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("franchise.index", franchiseId=request.form.get("franchiseId", ""),
                                shipmentId=request.form.get("shipmentId", "")))
    invoice = svc.get_invoice(g.conn, invoice_id)
    flash(f"Transferred to {invoice['franchiseName']}. Invoice {invoice['invoiceNumber']} generated: Shipped, Unpaid.",
          "success")
    return redirect(url_for("franchise.invoice", invoice_id=invoice_id))


@bp.route("/requests", methods=["POST"])
@require_role("ADMIN", "MANAGER")
def submit_request():
    """A Manager's transfer: saved for an Admin to approve; no invoice yet."""
    try:
        request_id = svc.create_request(
            g.conn, g.user["id"], request.form.get("franchiseId", ""), request.form.get("shipmentId", ""),
            request.form.get("invoiceDate", ""), request.form.get("gst", "0"), _prefixed("kg_"),
        )
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("franchise.index", franchiseId=request.form.get("franchiseId", ""),
                                shipmentId=request.form.get("shipmentId", "")))
    submitted = svc.get_request(g.conn, request_id)
    flash(f"{submitted['requestNumber']} for {submitted['franchiseName']} is sent for approval. The invoice is "
          f"generated once an admin approves it.", "success")
    return redirect(url_for("franchise.index"))


@bp.route("/requests/<request_id>/approve", methods=["POST"])
@require_role("ADMIN")
def approve_request(request_id: str):
    try:
        invoice_id = svc.approve_request(g.conn, request_id, g.user["id"])
    except LookupError:
        abort(404)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("franchise.index"))
    inv = svc.get_invoice(g.conn, invoice_id)
    flash(f"Approved. Invoice {inv['invoiceNumber']} generated for {inv['franchiseName']}: Shipped, Unpaid. "
          f"You can share the indent on WhatsApp below.", "success")
    return redirect(url_for("franchise.invoice", invoice_id=invoice_id))


@bp.route("/requests/<request_id>/reject", methods=["POST"])
@require_role("ADMIN")
def reject_request(request_id: str):
    try:
        rejected = svc.reject_request(g.conn, request_id, g.user["id"], request.form.get("reason"))
    except LookupError:
        abort(404)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("franchise.index"))
    flash(f"{rejected['requestNumber']} rejected.", "success")
    return redirect(url_for("franchise.index"))


@bp.route("/requests/<request_id>/cancel", methods=["POST"])
@require_role("ADMIN", "MANAGER")
def cancel_request(request_id: str):
    try:
        cancelled = svc.cancel_request(g.conn, request_id, g.user["id"], g.user["role"] == "ADMIN")
    except LookupError:
        abort(404)
    except PermissionError:
        abort(403)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("franchise.index"))
    flash(f"{cancelled['requestNumber']} withdrawn.", "success")
    return redirect(url_for("franchise.index"))


@bp.route("/invoices/<invoice_id>", methods=["GET"])
@require_write
def invoice(invoice_id: str):
    inv = svc.get_invoice(g.conn, invoice_id)
    if inv is None:
        abort(404)
    return render_template("franchise/invoice.html", invoice=inv, gst_labels=svc.GST_LABELS, today=today_key(),
                           supplier_gstin=inv["supplierGstNumber"],
                           whatsapp_url=svc.whatsapp_url(svc.invoice_indent_message(inv), svc.get_kitchen_whatsapp(g.conn)))


def _file_response(fmt: str, invoices: list[dict], name: str) -> Response:
    mimetype, extension = export.FORMATS[fmt]
    body = export.build(fmt, invoices)
    return Response(body, mimetype=mimetype, headers={
        "Content-Disposition": f'attachment; filename="{name}.{extension}"', "Cache-Control": "no-store"})


@bp.route("/invoices/<invoice_id>/download/<fmt>", methods=["GET"])
@require_role("ADMIN", "MANAGER")
def download_one(invoice_id: str, fmt: str):
    """One invoice as PDF, Excel or CSV."""
    if fmt not in export.FORMATS:
        abort(404)
    inv = svc.get_invoice(g.conn, invoice_id)
    if inv is None or inv["status"] == svc.STATUS_DELETED:
        abort(404)
    return _file_response(fmt, [inv], f"invoice-{inv['invoiceNumber']}")


@bp.route("/invoices/download", methods=["POST"])
@require_role("ADMIN", "MANAGER")
def download_many():
    """Several invoices in one file: the ones ticked, or every invoice the list is showing."""
    fmt = request.form.get("fmt", "")
    if fmt not in export.FORMATS:
        flash("Choose PDF, Excel or CSV.", "error")
        return redirect(url_for("franchise.index"))
    try:
        if request.form.get("scope") == "selected":
            ids = request.form.getlist("ids")
            if not ids:
                flash("Tick the invoices you want to download first.", "error")
                return redirect(url_for("franchise.index", **_list_args()))
            invoices = svc.invoices_for_export(g.conn, ids=ids)
        else:
            days = request.form.get("days", "")
            invoices = svc.invoices_for_export(
                g.conn, days=int(days) if days.isdigit() and int(days) in svc.SUMMARY_DAYS else None,
                payment=request.form.get("payment", ""), date_from=_date_arg("from") or None,
                date_to=_date_arg("to") or None)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("franchise.index", **_list_args()))
    if not invoices:
        flash("There are no invoices to download.", "error")
        return redirect(url_for("franchise.index", **_list_args()))
    name = (f"invoices-{invoices[0]['invoiceDate']}" if len(invoices) == 1 else
            f"invoices-{invoices[0]['invoiceDate']}-to-{invoices[-1]['invoiceDate']}")
    return _file_response(fmt, invoices, name)


def _list_args() -> dict:
    return {k: v for k, v in (("days", request.form.get("days")), ("payment", request.form.get("payment")),
                              ("from", _date_arg("from")), ("to", _date_arg("to"))) if v}


@bp.route("/invoices/<invoice_id>/edit", methods=["GET", "POST"])
@require_role("ADMIN", "MANAGER")
def edit(invoice_id: str):
    conn = g.conn
    inv = svc.get_invoice(conn, invoice_id)
    if inv is None:
        abort(404)
    if inv["status"] == svc.STATUS_DELETED:
        flash(f"Invoice {inv['invoiceNumber']} was deleted. Restore it first.", "error")
        return redirect(url_for("franchise.invoice", invoice_id=invoice_id))
    if request.method == "POST":
        try:
            svc.update_invoice(conn, invoice_id, request.form.get("gst", "0"), set(_prefixed("remove_")),
                               _prefixed("add_"), request.form.get("invoiceDate"), changed_kgs=_prefixed("qty_"))
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("franchise.edit", invoice_id=invoice_id))
        flash(f"Invoice {inv['invoiceNumber']} updated.", "success")
        return redirect(url_for("franchise.invoice", invoice_id=invoice_id))

    on_invoice = {line["dishId"] for line in inv["lines"]}
    return render_template(
        "franchise/edit.html", invoice=inv,
        addable=[d for d in svc.list_dishes(conn, inv["franchiseId"]) if d["id"] not in on_invoice],
        gst_rates=svc.GST_RATES, gst_labels=svc.GST_LABELS,
    )


@bp.route("/invoices/<invoice_id>/paid", methods=["POST"])
@require_write
def paid(invoice_id: str):
    try:
        inv = svc.mark_paid(g.conn, invoice_id, request.form.get("paidOn", ""))
    except LookupError:
        abort(404)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("franchise.invoice", invoice_id=invoice_id))
    flash(f"Invoice {inv['invoiceNumber']} marked paid.", "success")
    return redirect(url_for("franchise.invoice", invoice_id=invoice_id))


@bp.route("/invoices/<invoice_id>/delete", methods=["POST"])
@require_role("ADMIN")
def delete(invoice_id: str):
    try:
        inv = svc.delete_invoice(g.conn, invoice_id, g.user["id"])
    except LookupError:
        abort(404)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("franchise.invoice", invoice_id=invoice_id))
    flash(f"Invoice {inv['invoiceNumber']} deleted. It is out of every list and total; Admin can restore it from the "
          f"Franchise Transfer page.", "success")
    return redirect(url_for("franchise.index"))


@bp.route("/invoices/<invoice_id>/restore", methods=["POST"])
@require_role("ADMIN")
def restore(invoice_id: str):
    try:
        inv = svc.restore_invoice(g.conn, invoice_id)
    except LookupError:
        abort(404)
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("franchise.index"))
    flash(f"Invoice {inv['invoiceNumber']} restored.", "success")
    return redirect(url_for("franchise.invoice", invoice_id=invoice_id))


@bp.route("/invoices/<invoice_id>/unpaid", methods=["POST"])
@require_write
def unpaid(invoice_id: str):
    try:
        inv = svc.mark_unpaid(g.conn, invoice_id)
    except LookupError:
        abort(404)
    flash(f"Invoice {inv['invoiceNumber']} marked unpaid.", "success")
    return redirect(url_for("franchise.invoice", invoice_id=invoice_id))


# --- Admin setup ---

@admin_bp.route("", methods=["GET"])
@require_role("ADMIN")
def setup():
    conn = g.conn
    outlets = svc.list_outlets(conn)
    selected = svc.get_outlet(conn, request.args.get("outletId", "")) or (outlets[0] if outlets else None)
    return render_template(
        "admin/franchise.html", outlets=outlets, selected=selected, shipments=svc.list_shipments(conn),
        dishes=svc.list_dishes(conn, selected["id"], svc.KIND_DISH) if selected else [],
        grocery=svc.list_dishes(conn, selected["id"], svc.KIND_GROCERY) if selected else [],
        recipes=list_recipes(conn), default_margin=svc.DEFAULT_MARGIN,
        supplier_gstin=svc.get_supplier_gstin(conn), kitchen_whatsapp=svc.get_kitchen_whatsapp(conn),
    )


def _back(outlet_id: str | None = None):
    return redirect(url_for("franchise_admin.setup", outletId=outlet_id) if outlet_id else url_for("franchise_admin.setup"))


def _done(message: str, outlet_id: str | None = None):
    flash(message, "success")
    return _back(outlet_id)


def _failed(e: Exception, outlet_id: str | None = None):
    flash("That item no longer exists." if isinstance(e, LookupError) else str(e), "error")
    return _back(outlet_id)


def _reprice_scope() -> dict:
    return {"from": _date_arg("from"), "to": _date_arg("to"), "shipmentId": request.values.get("shipmentId", ""),
            "margin": (request.values.get("margin") or "").strip()}


def _reprice_back(scope: dict):
    return redirect(url_for("franchise_admin.reprice", **{k: v for k, v in scope.items() if v}))


@admin_bp.route("/reprice", methods=["GET"])
@require_role("ADMIN")
def reprice():
    """Preview of re-pricing invoices (nothing changes here): all of them, or a date range / one shipment,
    at today's prices or at one margin %, with a tick box per invoice."""
    scope = _reprice_scope()
    try:
        margin = svc.parse_margin(scope["margin"])
    except ValueError as e:
        flash(str(e), "error")
        scope["margin"], margin = "", None
    return render_template(
        "admin/franchise_reprice.html",
        preview=svc.reprice_preview(g.conn, scope["from"] or None, scope["to"] or None, scope["shipmentId"] or None, margin),
        shipments=svc.list_shipments(g.conn), scope=scope, default_margin=svc.DEFAULT_MARGIN)


@admin_bp.route("/reprice", methods=["POST"])
@require_role("ADMIN")
def reprice_apply():
    scope = _reprice_scope()
    ids = request.form.getlist("ids")
    if request.form.get("confirm") != "yes":
        flash("Tick the box to confirm first.", "error")
        return _reprice_back(scope)
    if not ids:
        flash("Tick at least one invoice to re-price.", "error")
        return _reprice_back(scope)
    try:
        margin = svc.parse_margin(scope["margin"])
    except ValueError as e:
        flash(str(e), "error")
        return _reprice_back(scope)
    result = svc.reprice_invoices(g.conn, ids, margin)
    flash(f"{result['count']} invoice{'s' if result['count'] != 1 else ''} re-priced"
          f"{f' at a {margin:g}% margin' if margin is not None else ''} (combined total "
          f"{result['oldTotal']:,.2f} to {result['newTotal']:,.2f}). {result['history']} saved as <number>_history "
          f"under Invoice history on the Franchise Transfer page, as they were before.", "success")
    return _reprice_back(scope)


@admin_bp.route("/business", methods=["POST"])
@require_role("ADMIN")
def business_save():
    try:
        gstin = svc.set_supplier_gstin(g.conn, request.form.get("gstNumber"))
    except ValueError as e:
        return _failed(e)
    return _done("Your GST number is saved. It appears on new invoices." if gstin else "Your GST number is cleared.")


@admin_bp.route("/whatsapp", methods=["POST"])
@require_role("ADMIN")
def whatsapp_save():
    try:
        number = svc.set_kitchen_whatsapp(g.conn, request.form.get("number"))
    except ValueError as e:
        return _failed(e)
    return _done("Kitchen team WhatsApp number saved." if number else "Kitchen team WhatsApp number cleared.")


@admin_bp.route("/outlets/create", methods=["POST"])
@require_role("ADMIN")
def outlet_create():
    f = request.form
    try:
        outlet_id = svc.create_outlet(g.conn, f.get("name"), f.get("location"), f.get("ownerName"),
                                      f.get("companyName"), f.get("phone"), f.get("gstNumber"),
                                      f.get("copyDishesFrom") or None, f.get("slug", ""))
    except ValueError as e:
        return _failed(e)
    return _done("Franchise outlet added. Set its dishes and food cost below.", outlet_id)


@admin_bp.route("/outlets/<outlet_id>/update", methods=["POST"])
@require_role("ADMIN")
def outlet_update(outlet_id: str):
    f = request.form
    try:
        svc.update_outlet(g.conn, outlet_id, f.get("name"), f.get("location"), f.get("ownerName"),
                          f.get("companyName"), f.get("phone"), f.get("gstNumber"), f.get("slug"))
    except (ValueError, LookupError) as e:
        return _failed(e, outlet_id)
    return _done("Franchise outlet saved.", outlet_id)


@admin_bp.route("/outlets/<outlet_id>/delete", methods=["POST"])
@require_role("ADMIN")
def outlet_delete(outlet_id: str):
    try:
        name = svc.remove_outlet(g.conn, outlet_id)
    except LookupError as e:
        return _failed(e)
    return _done(f"{name} removed. Its past invoices are kept.")


@admin_bp.route("/outlets/<outlet_id>/copy-dishes", methods=["POST"])
@require_role("ADMIN")
def outlet_copy_dishes(outlet_id: str):
    try:
        added = svc.copy_dishes(g.conn, request.form.get("sourceId", ""), outlet_id)
    except (ValueError, LookupError) as e:
        return _failed(e, outlet_id)
    return _done(f"Copied {added} dish{'es' if added != 1 else ''} with their costs." if added
                 else "Nothing to copy: this outlet already has every dish from that outlet.", outlet_id)


@admin_bp.route("/dishes/create", methods=["POST"])
@require_role("ADMIN")
def dish_create():
    outlet_id = request.form.get("franchiseId", "")
    try:
        svc.create_dish(g.conn, outlet_id, request.form.get("name"), request.form.get("costPerKg"),
                        kind=request.form.get("kind") or svc.KIND_DISH, recipe_id=request.form.get("recipeId"),
                        margin=request.form.get("margin"))
    except ValueError as e:
        return _failed(e, outlet_id)
    return _done("Item added." if request.form.get("kind") == svc.KIND_GROCERY else "Dish added.", outlet_id)


@admin_bp.route("/dishes/<dish_id>/update", methods=["POST"])
@require_role("ADMIN")
def dish_update(dish_id: str):
    try:
        fields = {}
        if "kind" in request.form:
            fields["kind"] = request.form["kind"]
        if "recipeId" in request.form:
            fields["recipe_id"] = request.form["recipeId"]
        if "margin" in request.form:
            fields["margin"] = request.form["margin"]
        outlet_id = svc.update_dish(g.conn, dish_id, request.form.get("name"), request.form.get("costPerKg"), **fields)
    except (ValueError, LookupError) as e:
        return _failed(e, request.form.get("franchiseId"))
    return _done("Saved. New transfers use this price; invoices already made keep theirs.", outlet_id)


@admin_bp.route("/dishes/<dish_id>/delete", methods=["POST"])
@require_role("ADMIN")
def dish_delete(dish_id: str):
    try:
        name, outlet_id = svc.remove_dish(g.conn, dish_id)
    except LookupError as e:
        return _failed(e, request.form.get("franchiseId"))
    return _done(f"{name} removed from this outlet's list. Past invoices are kept.", outlet_id)


@admin_bp.route("/shipments/create", methods=["POST"])
@require_role("ADMIN")
def shipment_create():
    try:
        svc.create_shipment(g.conn, request.form.get("name"))
    except ValueError as e:
        return _failed(e)
    return _done("Shipment added.")


@admin_bp.route("/shipments/<shipment_id>/update", methods=["POST"])
@require_role("ADMIN")
def shipment_update(shipment_id: str):
    try:
        svc.update_shipment(g.conn, shipment_id, request.form.get("name"))
    except (ValueError, LookupError) as e:
        return _failed(e)
    return _done("Shipment saved.")


@admin_bp.route("/shipments/<shipment_id>/delete", methods=["POST"])
@require_role("ADMIN")
def shipment_delete(shipment_id: str):
    try:
        name = svc.remove_shipment(g.conn, shipment_id)
    except LookupError as e:
        return _failed(e)
    return _done(f"{name} removed. Past invoices are kept.")
