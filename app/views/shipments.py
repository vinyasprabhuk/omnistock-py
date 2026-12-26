"""Shipments dashboard -- what was sent to a franchise outlet, day by day: each
shipment's items, rate and amount, and what the day and the period cost.

Every outlet has its own dashboard at its own address on the site, made from the
outlet's name and location (inventory.mokshamveg.com/tiffinmokshaannanagar). A
franchisee login belongs to one outlet and can open only that address, read-only.
Admin and Manager can open any outlet's address, and /shipments gives them every
outlet together."""
from __future__ import annotations

from datetime import date

from flask import Blueprint, abort, g, redirect, render_template, request, url_for

from app.dates import shift_date_key, today_key
from app.security import require_role
from app.services import franchise as svc

bp = Blueprint("shipments", __name__)

VIEWERS = ("ADMIN", "MANAGER", "FRANCHISEE")


def _quick_ranges() -> list[dict]:
    today = today_key()
    return [
        {"label": "Today", "from": today, "to": today},
        {"label": "Last 7 days", "from": shift_date_key(today, -6), "to": today},
        {"label": "Last 30 days", "from": shift_date_key(today, -29), "to": today},
        {"label": "This month", "from": today[:8] + "01", "to": today},
    ]


def _weekday(date_key: str) -> str:
    y, m, d = (int(p) for p in date_key.split("-"))
    return date(y, m, d).strftime("%a")


def _range() -> tuple[str, str]:
    return svc.parse_range(request.args.get("from"), request.args.get("to"))


def _render(outlet: dict | None, linked: bool = True):
    """The dashboard for one outlet, or (outlet None, Admin/Manager only) for all of them."""
    conn = g.conn
    is_franchisee = g.user["role"] == "FRANCHISEE"
    date_from, date_to = _range()
    data = svc.shipment_days(conn, outlet["id"] if outlet else None, date_from, date_to) if linked else None
    for day in (data["days"] if data else []):
        day["weekday"] = _weekday(day["date"])
    here = url_for("shipments.outlet", slug=outlet["slug"]) if outlet else url_for("shipments.index")
    return render_template(
        "shipments/index.html", data=data, outlet=outlet, linked=linked, is_franchisee=is_franchisee,
        outlets=[] if is_franchisee else svc.list_outlets(conn),
        price_list=svc.list_dishes(conn, outlet["id"]) if outlet else [], quick_ranges=_quick_ranges(),
        date_from=date_from, date_to=date_to, gst_labels=svc.GST_LABELS, here=here,
    )


@bp.route("/shipments", methods=["GET"])
@require_role(*VIEWERS)
def index():
    """Admin/Manager: every outlet together (or send them to one outlet's address).
    A franchisee is sent to their own outlet's address."""
    if g.user["role"] == "FRANCHISEE":
        slug = g.user.get("franchiseSlug")
        if not slug:
            return _render(None, linked=False)
        return redirect(url_for("shipments.outlet", slug=slug, **request.args))
    picked = svc.get_outlet(g.conn, request.args.get("franchiseId", ""))
    if picked:
        args = {k: v for k, v in request.args.items() if k in ("from", "to")}
        return redirect(url_for("shipments.outlet", slug=picked["slug"], **args))
    return _render(None)


def _outlet_or_404(slug: str) -> dict:
    outlet = svc.get_outlet_by_slug(g.conn, slug)
    if outlet is None or (g.user["role"] == "FRANCHISEE" and outlet["id"] != g.user.get("franchiseId")):
        abort(404)
    return outlet


@bp.route("/<slug>", methods=["GET"])
@require_role(*VIEWERS)
def outlet(slug: str):
    return _render(_outlet_or_404(slug))


@bp.route("/<slug>/invoices/<invoice_id>", methods=["GET"])
@require_role(*VIEWERS)
def outlet_invoice(slug: str, invoice_id: str):
    outlet = _outlet_or_404(slug)
    inv = svc.get_invoice(g.conn, invoice_id)
    if inv is None or inv["franchiseId"] != outlet["id"] or inv["status"] in (svc.STATUS_DELETED, svc.STATUS_HISTORY):
        abort(404)
    return render_template("franchise/invoice.html", invoice=inv, gst_labels=svc.GST_LABELS, today=today_key(),
                           supplier_gstin=inv["supplierGstNumber"], read_only=True,
                           back_url=url_for("shipments.outlet", slug=outlet["slug"]))
