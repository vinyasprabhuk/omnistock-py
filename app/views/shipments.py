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


FOOD, LUNCH, GROCERY = svc.SECTION_TITLES
PARTS = (FOOD, LUNCH, GROCERY)
TRENDS = ((FOOD, "Daily food cost trend"), (LUNCH, "Daily lunch cost trend"), (GROCERY, "Daily utility and groceries trend"))


def _part_spend(inv: dict) -> dict[str, float]:
    """One invoice's spend split into food, lunch and utility/groceries, GST included. The last part
    on the invoice takes what is left of the total, so the parts always add back to it."""
    subtotals = {s["title"]: s["subtotal"] for s in svc.invoice_sections(inv["lines"])}
    spend = {part: 0.0 for part in PARTS}
    present = [part for part in PARTS if part in subtotals] or [FOOD]
    for part in present[:-1]:
        spend[part] = round(subtotals[part] * (100 + inv["gstRate"]) / 100, 2)
    spend[present[-1]] = round(inv["total"] - sum(spend.values()), 2)
    return spend


def _part_totals(data: dict) -> list[dict]:
    """The period's food, lunch and utility/groceries spend, GST included; together they are the total spend."""
    splits = [_part_spend(inv) for day in data["days"] for inv in day["invoices"]]
    return [{"title": title, "total": round(sum(s[part] for s in splits), 2)}
            for part, title in ((FOOD, "Food cost"), (LUNCH, "Lunch cost"), (GROCERY, GROCERY))]


def _part_kg(invoices: list[dict], part: str) -> float:
    return sum(l["qtyKg"] for inv in invoices for s in inv["sections"] if s["title"] == part for l in s["lines"])


def _split_parts(data: dict) -> None:
    """Gives every day its food, lunch and utility/groceries spend, and every invoice its item list in those parts."""
    for day in data["days"]:
        splits = []
        for inv in day["invoices"]:
            inv["sections"] = svc.invoice_sections(inv["lines"])
            splits.append(_part_spend(inv))
        day["split"] = {part: round(sum(s[part] for s in splits), 2) for part in PARTS}


def _trend(data: dict, part: str) -> dict:
    """One bar per date: what that day's shipments cost for one part (food, lunch, or utility and groceries),
    GST included. Dates with none show as empty; the dashed line is the average of the dates that had some."""
    by_date = {day["date"]: day for day in data["days"]}
    start = date.fromisoformat(data["from"])
    end = date.fromisoformat(data["to"])
    if (end - start).days + 1 <= MAX_FILLED_DAYS:
        keys = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
    else:
        keys = sorted(by_date)
    spend, counts = {}, {}
    for key, day in by_date.items():
        amounts = [_part_spend(inv)[part] for inv in day["invoices"]]
        spend[key] = round(sum(amounts), 2)
        counts[key] = sum(1 for amount in amounts if amount)
    top = max((spend.get(k, 0) for k in keys), default=0) or 1
    days = []
    for k in keys:
        y, m, d = (int(x) for x in k.split("-"))
        total, count = spend.get(k, 0.0), counts.get(k, 0)
        height = round(total / top * CHART_HEIGHT, 1)
        if count:
            tip = f"<strong>{part}: \u20b9{total:,.2f}</strong><br>"
            if part != GROCERY:
                tip += f"{_part_kg(by_date[k]['invoices'], part):,.2f}".rstrip("0").rstrip(".") + " kg \u00b7 "
            tip += f"{count} shipment{'' if count == 1 else 's'}"
        else:
            tip = "No shipment" if k not in by_date else f"No {part.lower()}"
        days.append({"date": k, "label": date(y, m, d).strftime("%a, %-d %b"), "short": f"{d}",
                     "weekday": date(y, m, d).strftime("%a")[0], "top": round(CHART_HEIGHT - height, 1),
                     "height": height, "total": total, "empty": not count, "tip": tip})
    spending = [v["total"] for v in days if not v["empty"]]
    average = sum(spending) / len(spending) if spending else 0.0
    return {"days": days, "height": CHART_HEIGHT, "average": round(average, 2), "sum": round(sum(spending), 2),
            "averageTop": round(CHART_HEIGHT - average / top * CHART_HEIGHT, 1), "max": round(top, 2)}


def _item_summary(data: dict, picked: list[str]) -> dict:
    """What was spent on the picked items in the period, and which invoices have at least one of them."""
    wanted = {svc.item_key(name): name for name in picked}
    items = {key: {"name": name, "section": None, "qty": 0.0, "before": 0.0, "spend": 0.0, "invoices": set()}
             for key, name in wanted.items()}
    invoices = []
    for day in data["days"]:
        for inv in day["invoices"]:
            gst = (100 + inv["gstRate"]) / 100
            names, spend = [], 0.0
            for line in inv["lines"]:
                item = items.get(svc.item_key(line["dishName"]))
                if item is None:
                    continue
                item["section"] = line["section"]
                item["qty"] += line["qtyKg"]
                item["before"] += line["amount"]
                item["spend"] += line["amount"] * gst
                item["invoices"].add(inv["id"])
                spend += line["amount"] * gst
                names.append((line["dishName"], line["qtyKg"], line["section"]))
            if names:
                invoices.append({"invoice": inv, "items": names, "spend": round(spend, 2)})
    rows = [{**item, "qty": round(item["qty"], 3), "before": round(item["before"], 2),
             "spend": round(item["spend"], 2), "invoices": len(item["invoices"])} for item in items.values()]
    rows.sort(key=lambda r: (-r["spend"], r["name"].lower()))
    return {"rows": rows, "invoices": invoices, "allInvoices": data["invoiceCount"],
            "spend": round(sum(r["spend"] for r in rows), 2), "before": round(sum(r["before"] for r in rows), 2)}


def _picked_items() -> list[str]:
    """The item names ticked in the filter, once each."""
    seen = {}
    for name in request.args.getlist("item"):
        if svc.item_key(name):
            seen.setdefault(svc.item_key(name), name)
    return list(seen.values())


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
        _split_parts(data)
        ship_totals = {n: {"kg": round(sum(d["parts"][n]["kg"] for d in data["days"]), 3),
                           "total": round(sum(d["parts"][n]["total"] for d in data["days"]), 2)} for n in names}
    trends = [{"title": title, "part": part, **_trend(data, part)} for part, title in TRENDS] if data and data["days"] else []
    endpoint, where = ("shipments.outlet", {"slug": outlet["slug"]}) if outlet else ("shipments.index", {})
    here = url_for(endpoint, **where)
    picked = _picked_items()
    quick = [{**q, "url": url_for(endpoint, **where, **{"from": q["from"], "to": q["to"]}, item=picked)} for q in _quick_ranges()]
    return render_template(
        "shipments/index.html", data=data, outlet=outlet, linked=linked, is_franchisee=is_franchisee,
        outlets=[] if is_franchisee else svc.list_outlets(conn),
        price_list=svc.list_dishes(conn, outlet["id"]) if outlet else [], quick_ranges=quick,
        item_groups=svc.item_choices(conn, outlet["id"] if outlet else None) if linked else [],
        picked={svc.item_key(name) for name in picked}, item_key=svc.item_key,
        picked_summary=_item_summary(data, picked) if data and picked else None,
        date_from=date_from, date_to=date_to, gst_labels=svc.GST_LABELS, here=here,
        shipment_names=names, trends=trends, ship_totals=ship_totals,
        part_totals=_part_totals(data) if data else [],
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
        return redirect(url_for("shipments.outlet", slug=slug, **request.args.to_dict(flat=False)))
    picked = svc.get_outlet(g.conn, request.args.get("franchiseId", ""))
    if picked:
        args = {k: v for k, v in request.args.to_dict(flat=False).items() if k in ("from", "to", "item")}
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
