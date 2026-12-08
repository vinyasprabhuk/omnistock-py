"""
Port of src/lib/auth/permissions.ts.

Single source of truth for route access. Deliberately a flat list, not a
generic permissions engine -- extend by adding rows, not by building more
machinery, until there's an actual need for finer-grained permissions.

VIEWER gets read access to everything MANAGER can see, but is blocked from
mutating routes -- checked separately via require_write (app/security.py).
"""
from __future__ import annotations

ROUTE_ACCESS: list[tuple[str, list[str]]] = [
    ("/admin", ["ADMIN"]),
    ("/dashboard", ["ADMIN", "VIEWER"]),
    ("/tracker", ["ADMIN", "STORE", "VIEWER"]),
    ("/wastage", ["ADMIN", "MANAGER", "KITCHEN", "DEPARTMENT_LEAD"]),
    ("/kitchen", ["ADMIN", "MANAGER", "KITCHEN"]),
    ("/intent", ["ADMIN"]),
    ("/recipe", ["ADMIN"]),
    ("/franchise", ["ADMIN", "MANAGER"]),
    ("/shipments", ["ADMIN", "MANAGER", "FRANCHISEE"]),
    ("/requirements", ["ADMIN", "MANAGER", "VIEWER"]),
    ("/inventory", ["ADMIN", "MANAGER", "STORE", "VIEWER"]),
    ("/opening-stock", ["ADMIN", "MANAGER", "STORE", "KITCHEN"]),
    ("/purchases", ["ADMIN", "STORE"]),
    ("/issue", ["ADMIN", "MANAGER", "STORE"]),
    ("/reports", ["ADMIN", "MANAGER", "VIEWER"]),
]


# A franchisee is outside the business: they get the dashboard at their own outlet's
# address (and /shipments, which just sends them there) and nothing else. Every other route -- including the ones
# that are open to any signed-in user above (exports, photo and receipt
# downloads) -- is closed to them.
FRANCHISEE_ROUTES = ("/logout", "/api/csrf-token")


def _under(pathname: str, prefix: str) -> bool:
    return pathname == prefix or pathname.startswith(prefix + "/")


def can_access_route(pathname: str, role: str, own_slug: str | None = None) -> bool:
    """own_slug: a franchisee's own outlet address (e.g. 'tiffinmokshaannanagar'), the one
    page tree outside FRANCHISEE_ROUTES they may use."""
    if role == "FRANCHISEE":
        return (pathname == "/shipments" or any(_under(pathname, p) for p in FRANCHISEE_ROUTES)
                or bool(own_slug and _under(pathname, "/" + own_slug)))
    for prefix, roles in ROUTE_ACCESS:
        if _under(pathname, prefix):
            return role in roles
    return True  # routes not listed (e.g. /login, or an outlet's own address) are open to any signed-in user


def can_write(role: str) -> bool:
    return role not in ("VIEWER", "FRANCHISEE")


def default_route_for_role(role: str) -> str:
    if role == "KITCHEN":
        return "/kitchen"
    if role == "STORE":
        return "/tracker"
    if role == "DEPARTMENT_LEAD":
        return "/wastage"
    if role == "MANAGER":
        return "/requirements"
    if role == "FRANCHISEE":
        return "/shipments"
    return "/dashboard"
