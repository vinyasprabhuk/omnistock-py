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


# A franchisee is outside the business: they get the shipments dashboard for
# their own outlet and nothing else. Every other route -- including the ones
# that are open to any signed-in user above (exports, photo and receipt
# downloads) -- is closed to them.
FRANCHISEE_ROUTES = ("/shipments", "/logout", "/api/csrf-token")


def can_access_route(pathname: str, role: str) -> bool:
    if role == "FRANCHISEE":
        return any(pathname == p or pathname.startswith(p + "/") for p in FRANCHISEE_ROUTES)
    for prefix, roles in ROUTE_ACCESS:
        if pathname.startswith(prefix):
            return role in roles
    return True  # routes not listed (e.g. /login) are open to any authenticated user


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
