"""Shipments dashboard (/shipments): what was sent to a franchise outlet, day by
day -- each shipment's items, rate and amount, and what the day and the period
cost. Admin and Manager pick an outlet (or see every outlet together); a
franchisee login is tied to one outlet and sees only that outlet's own dashboard,
read-only."""
from __future__ import annotations

from datetime import date

from flask import Blueprint, abort, g, render_template, request

from app.dates import shift_date_key, today_key
from app.security import require_role
from app.services import franchise as svc

bp = Blueprint("shipments", __name__, url_prefix="/shipments")


def _own_outlet_id() -> str | None:
    """The outlet a franchisee is locked to; None for Admin/Manager."""
    return g.user.get("franchiseId") if g.user["role"] == "FRANCHISEE" else None


def _quick_ranges() -> list[dict]:
    today = today_key()
    first_of_month = today[:8] + "01"
    return [
        {"label": "Today", "from": today, "to": today},
        {"label": "Last 7 days", "from": shift_date_key(today, -6), "to": today},
        {"label": "Last 30 days", "from": shift_date_key(today, -29), "to": today},
        {"label": "This month", "from": first_of_month, "to": today},
    ]


def _weekday(date_key: str) -> str:
    y, m, d = (int(p) for p in date_key.split("-"))
    return date(y, m, d).strftime("%a")


@bp.route("", methods=["GET"])
@require_role("ADMIN", "MANAGER", "FRANCHISEE")
def index():
    conn = g.conn
    is_franchisee = g.user["role"] == "FRANCHISEE"
    outlets = [] if is_franchisee else svc.list_outlets(conn)

    if is_franchisee:
        outlet = svc.get_outlet(conn, _own_outlet_id() or "")
        linked = outlet is not None
    else:
        outlet = svc.get_outlet(conn, request.args.get("franchiseId", ""))  # None = every outlet
        linked = True

    date_from, date_to = svc.parse_range(request.args.get("from"), request.args.get("to"))
    data = svc.shipment_days(conn, outlet["id"] if outlet else None, date_from, date_to) if linked else None
    for day in (data["days"] if data else []):
        day["weekday"] = _weekday(day["date"])

    return render_template(
        "shipments/index.html", data=data, outlet=outlet, outlets=outlets, linked=linked, is_franchisee=is_franchisee,
        price_list=svc.list_dishes(conn, outlet["id"]) if outlet else [], quick_ranges=_quick_ranges(),
        date_from=date_from, date_to=date_to, gst_labels=svc.GST_LABELS,
    )


@bp.route("/invoices/<invoice_id>", methods=["GET"])
@require_role("ADMIN", "MANAGER", "FRANCHISEE")
def invoice(invoice_id: str):
    inv = svc.get_invoice(g.conn, invoice_id)
    if inv is None or (g.user["role"] == "FRANCHISEE" and inv["franchiseId"] != _own_outlet_id()):
        abort(404)
    return render_template("franchise/invoice.html", invoice=inv, gst_labels=svc.GST_LABELS, today=today_key(),
                           supplier_gstin=inv["supplierGstNumber"], read_only=True)
