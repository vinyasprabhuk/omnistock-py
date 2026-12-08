"""Franchise Transfer tab (/franchise) -- send dishes by the kg to a franchise
outlet in a shipment and generate its invoice -- and the admin setup page for
outlets, dishes with their food cost, and shipments (/admin/franchise)."""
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

@bp.route("", methods=["GET"])
@require_write
def index():
    conn = g.conn
    shipments = svc.list_shipments(conn)
    shipment_id = request.args.get("shipmentId") or (shipments[0]["id"] if shipments else "")
    return render_template(
        "franchise/index.html", outlets=svc.list_outlets(conn), dishes=svc.list_dishes(conn),
        shipments=shipments, shipment_id=shipment_id, franchise_id=request.args.get("franchiseId", ""),
        invoices=svc.list_invoices(conn), gst_rates=svc.GST_RATES, gst_labels=svc.GST_LABELS, today=today_key(),
    )


@bp.route("/transfer", methods=["POST"])
@require_write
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
    flash(f"Transferred to {invoice['franchiseName']}. Invoice {invoice['invoiceNumber']} generated and marked Shipped.",
          "success")
    return redirect(url_for("franchise.invoice", invoice_id=invoice_id))


@bp.route("/invoices/<invoice_id>", methods=["GET"])
@require_write
def invoice(invoice_id: str):
    inv = svc.get_invoice(g.conn, invoice_id)
    if inv is None:
        abort(404)
    return render_template("franchise/invoice.html", invoice=inv, gst_labels=svc.GST_LABELS)


@bp.route("/invoices/<invoice_id>/edit", methods=["GET", "POST"])
@require_write
def edit(invoice_id: str):
    conn = g.conn
    inv = svc.get_invoice(conn, invoice_id)
    if inv is None:
        abort(404)
    if request.method == "POST":
        try:
            svc.update_invoice(
                conn, invoice_id, request.form.get("shipmentId", ""), request.form.get("invoiceDate", ""),
                request.form.get("gst", "0"), _prefixed("kg_"), set(_prefixed("remove_")), _prefixed("add_"),
            )
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("franchise.edit", invoice_id=invoice_id))
        flash(f"Invoice {inv['invoiceNumber']} updated.", "success")
        return redirect(url_for("franchise.invoice", invoice_id=invoice_id))

    on_invoice = {line["dishId"] for line in inv["lines"]}
    shipments = svc.list_shipments(conn)
    if not any(s["id"] == inv["shipmentId"] for s in shipments):
        shipments.append({"id": inv["shipmentId"], "name": inv["shipmentName"]})
    return render_template(
        "franchise/edit.html", invoice=inv, shipments=shipments,
        addable=[d for d in svc.list_dishes(conn) if d["id"] not in on_invoice],
        gst_rates=svc.GST_RATES, gst_labels=svc.GST_LABELS,
    )


# --- Admin setup ---

@admin_bp.route("", methods=["GET"])
@require_role("ADMIN")
def setup():
    conn = g.conn
    return render_template("admin/franchise.html", outlets=svc.list_outlets(conn), dishes=svc.list_dishes(conn),
                           shipments=svc.list_shipments(conn))


def _done(message: str):
    flash(message, "success")
    return redirect(url_for("franchise_admin.setup"))


def _failed(e: Exception):
    flash("That item no longer exists." if isinstance(e, LookupError) else str(e), "error")
    return redirect(url_for("franchise_admin.setup"))


@admin_bp.route("/outlets/create", methods=["POST"])
@require_role("ADMIN")
def outlet_create():
    f = request.form
    try:
        svc.create_outlet(g.conn, f.get("name"), f.get("location"), f.get("ownerName"), f.get("companyName"), f.get("phone"))
    except ValueError as e:
        return _failed(e)
    return _done("Franchise outlet added.")


@admin_bp.route("/outlets/<outlet_id>/update", methods=["POST"])
@require_role("ADMIN")
def outlet_update(outlet_id: str):
    f = request.form
    try:
        svc.update_outlet(g.conn, outlet_id, f.get("name"), f.get("location"), f.get("ownerName"),
                          f.get("companyName"), f.get("phone"))
    except (ValueError, LookupError) as e:
        return _failed(e)
    return _done("Franchise outlet saved.")


@admin_bp.route("/outlets/<outlet_id>/delete", methods=["POST"])
@require_role("ADMIN")
def outlet_delete(outlet_id: str):
    try:
        name = svc.remove_outlet(g.conn, outlet_id)
    except LookupError as e:
        return _failed(e)
    return _done(f"{name} removed. Its past invoices are kept.")


@admin_bp.route("/dishes/create", methods=["POST"])
@require_role("ADMIN")
def dish_create():
    try:
        svc.create_dish(g.conn, request.form.get("name"), request.form.get("costPerKg"))
    except ValueError as e:
        return _failed(e)
    return _done("Dish added.")


@admin_bp.route("/dishes/<dish_id>/update", methods=["POST"])
@require_role("ADMIN")
def dish_update(dish_id: str):
    try:
        svc.update_dish(g.conn, dish_id, request.form.get("name"), request.form.get("costPerKg"))
    except (ValueError, LookupError) as e:
        return _failed(e)
    return _done("Dish saved. New transfers use this cost; invoices already made keep theirs.")


@admin_bp.route("/dishes/<dish_id>/delete", methods=["POST"])
@require_role("ADMIN")
def dish_delete(dish_id: str):
    try:
        name = svc.remove_dish(g.conn, dish_id)
    except LookupError as e:
        return _failed(e)
    return _done(f"{name} removed from the supply list. Past invoices are kept.")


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
