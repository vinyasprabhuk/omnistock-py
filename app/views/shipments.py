"""Shipments dashboard -- what was sent to a franchise outlet, day by day: each
shipment's items, rate and amount, and what the day and the period cost.

Every outlet has its own dashboard at its own address on the site, made from the
outlet's name and location (inventory.mokshamveg.com/tiffinmokshaannanagar). A
franchisee login belongs to one outlet and can open only that address, read-only.
Admin and Manager can open any outlet's address, and /shipments gives them every
outlet together."""
from __future__ import annotations

from datetime import date, timedelta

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


CHART_HEIGHT = 170
MAX_FILLED_DAYS = 62


def _shipment_names(conn, data: dict) -> list[str]:
    """The shipment names that appear in the period, in the order they are set up (Morning, Evening, ...)."""
    seen = {inv["shipmentName"] for day in data["days"] for inv in day["invoices"]}
    ordered = [s["name"] for s in svc.list_shipments(conn)]
    return [n for n in ordered if n in seen] + sorted(seen - set(ordered))


def _split_days(data: dict, names: list[str]) -> None:
    """Gives every day its kg and spend per shipment, so morning + evening = the day's total."""
    for day in data["days"]:
        parts = {n: {"kg": 0.0, "total": 0.0, "count": 0} for n in names}
        for inv in day["invoices"]:
            part = parts[inv["shipmentName"]]
            part["kg"] += inv["kg"]
            part["total"] += inv["total"]
            part["count"] += 1
        day["parts"] = parts


def _trend(data: dict) -> dict:
    """One bar per date: the day's total spend (all its shipments together, GST included). Dates with no
    shipment show as empty; the dashed line is the average of the dates that had shipments."""
    by_date = {day["date"]: day for day in data["days"]}
    start = date.fromisoformat(data["from"])
    end = date.fromisoformat(data["to"])
    if (end - start).days + 1 <= MAX_FILLED_DAYS:
        keys = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    else:
        keys = sorted(by_date)
    top = max((by_date[k]["total"] for k in keys if k in by_date), default=0) or 1
    days = []
    for k in keys:
        day = by_date.get(k)
        y, m, d = (int(x) for x in k.split("-"))
        total = day["total"] if day else 0.0
        height = round(total / top * CHART_HEIGHT, 1)
        count = len(day["invoices"]) if day else 0
        tip = (f"<strong>Total spend: \u20b9{total:,.2f}</strong><br>{day['kg']:,.2f}".rstrip("0").rstrip(".") + f" kg \u00b7 {count} shipment"
               f"{'' if count == 1 else 's'}") if day else "No shipment"
        days.append({"date": k, "label": date(y, m, d).strftime("%a, %-d %b"), "short": f"{d}",
                     "weekday": date(y, m, d).strftime("%a")[0], "top": round(CHART_HEIGHT - height, 1),
                     "height": height, "total": total, "empty": day is None, "tip": tip})
    spending = [v["total"] for v in days if not v["empty"]]
    average = sum(spending) / len(spending) if spending else 0.0
    return {"days": days, "height": CHART_HEIGHT, "average": round(average, 2),
            "averageTop": round(CHART_HEIGHT - average / top * CHART_HEIGHT, 1), "max": round(top, 2)}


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
    names = _shipment_names(conn, data) if data else []
    ship_totals = {}
    if data:
        _split_days(data, names)
        ship_totals = {n: {"kg": round(sum(d["parts"][n]["kg"] for d in data["days"]), 3),
                           "total": round(sum(d["parts"][n]["total"] for d in data["days"]), 2)} for n in names}
    trend = _trend(data) if data and data["days"] else None
    here = url_for("shipments.outlet", slug=outlet["slug"]) if outlet else url_for("shipments.index")
    return render_template(
        "shipments/index.html", data=data, outlet=outlet, linked=linked, is_franchisee=is_franchisee,
        outlets=[] if is_franchisee else svc.list_outlets(conn),
        price_list=svc.list_dishes(conn, outlet["id"]) if outlet else [], quick_ranges=_quick_ranges(),
        date_from=date_from, date_to=date_to, gst_labels=svc.GST_LABELS, here=here,
        shipment_names=names, trend=trend, ship_totals=ship_totals,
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
