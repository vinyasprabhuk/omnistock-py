"""Franchise Transfer tab (/franchise) -- send dishes by the kg to a franchise
outlet in a shipment, generate its invoice and track whether it has been paid.
Admin transfers directly; a Manager submits a request that an Admin approves (which
generates the invoice) or rejects --
and the admin setup page for outlets, each outlet's dishes with their food cost,
shipments and the business GST number (/admin/franchise)."""
from __future__ import annotations

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from app.dates import today_key
from app.security import require_role, require_write
from app.services import franchise as svc

bp = Blueprint("franchise", __name__, url_prefix="/franchise")
admin_bp = Blueprint("franchise_admin", __name__, url_prefix="/admin/franchise")


def _prefixed(prefix: str) -> dict[str, str]:
    """{suffix: value} for every form field named '<prefix><suffix>'."""
    return {k[len(prefix):]: v for k, v in request.form.items() if k.startswith(prefix)}


# --- Transfer & invoices ---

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
    is_admin = g.user["role"] == "ADMIN"
    return render_template(
        "franchise/index.html", outlets=svc.list_outlets(conn), outlet=outlet,
        dishes=svc.list_dishes(conn, outlet["id"]) if outlet else [], shipments=shipments, shipment_id=shipment_id,
        invoices=svc.list_invoices(conn, days=days, payment=payment), payment=payment, days=days,
        summary=svc.payment_summary(conn, days), summary_days=svc.SUMMARY_DAYS,
        gst_rates=svc.GST_RATES, gst_labels=svc.GST_LABELS, today=today_key(),
        kitchen_whatsapp=svc.get_kitchen_whatsapp(conn),
        deleted_invoices=svc.list_deleted_invoices(conn) if is_admin else [],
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
                               _prefixed("add_"), request.form.get("invoiceDate"))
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
        dishes=svc.list_dishes(conn, selected["id"]) if selected else [],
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
        svc.create_dish(g.conn, outlet_id, request.form.get("name"), request.form.get("costPerKg"))
    except ValueError as e:
        return _failed(e, outlet_id)
    return _done("Dish added.", outlet_id)


@admin_bp.route("/dishes/<dish_id>/update", methods=["POST"])
@require_role("ADMIN")
def dish_update(dish_id: str):
    try:
        outlet_id = svc.update_dish(g.conn, dish_id, request.form.get("name"), request.form.get("costPerKg"))
    except (ValueError, LookupError) as e:
        return _failed(e, request.form.get("franchiseId"))
    return _done("Dish saved. New transfers use this cost; invoices already made keep theirs.", outlet_id)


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
