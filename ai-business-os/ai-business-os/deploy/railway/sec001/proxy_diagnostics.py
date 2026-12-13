"""TEMPORARY Railway edge diagnostic - NOT wired into the app, NOT deployed.

Purpose: measure, on a Railway *staging* environment only, what the Railway
edge actually delivers to the container, because Railway's official docs do
not pin the proxy source range or the X-Forwarded-For behaviour
(see deploy/railway/SEC-001.md). Use only if sec001_blackbox.sh leaves the
question open.

To use (on a throwaway branch, never on main / production):
  1. cp deploy/railway/sec001/proxy_diagnostics.py backend/app/api/v1/proxy_diagnostics.py
  2. in backend/app/api/v1/router.py:
         from app.api.v1 import proxy_diagnostics
         api_router.include_router(proxy_diagnostics.router)
  3. staging variables: PROXY_DIAGNOSTICS_ENABLED=true,
     PROXY_DIAGNOSTICS_TOKEN=<openssl rand -hex 32>   (settings already exist)
  4. measure (see SEC-001.md), then delete the branch/deployment and unset
     both variables. Never enable in production.

Security properties: returns 404 unless enabled AND a token is configured;
constant-time token comparison; the token is read from a header (not the
URL, so it is not written to access logs); responds with request metadata
only (no settings, no secrets); `Cache-Control: no-store`.
"""
import ipaddress
import secrets

from fastapi import APIRouter, HTTPException, Request, Response

from app.core.client_ip import resolve_client_identity
from app.core.config import settings

router = APIRouter(prefix="/internal", tags=["Internal"], include_in_schema=False)

_RANGES = {
    "cgnat_100.64.0.0/10": ipaddress.ip_network("100.64.0.0/10"),
    "rfc1918_10/8": ipaddress.ip_network("10.0.0.0/8"),
    "rfc1918_172.16/12": ipaddress.ip_network("172.16.0.0/12"),
    "rfc1918_192.168/16": ipaddress.ip_network("192.168.0.0/16"),
    "ula_fc00::/7": ipaddress.ip_network("fc00::/7"),
}
_ECHO = ("x-forwarded-for", "x-real-ip", "x-forwarded-proto", "x-forwarded-host",
         "x-railway-edge", "x-railway-request-id", "forwarded", "cf-connecting-ip", "via")


def _classify(raw: str | None) -> dict:
    try:
        ip = ipaddress.ip_address((raw or "").strip())
    except ValueError:
        return {"value": raw, "valid": False}
    return {"value": str(ip), "valid": True, "version": ip.version,
            "in": [name for name, net in _RANGES.items() if ip.version == net.version and ip in net]}


@router.get("/proxy-diagnostics")
async def proxy_diagnostics(request: Request, response: Response) -> dict:
    token = settings.PROXY_DIAGNOSTICS_TOKEN
    supplied = request.headers.get("x-diagnostics-token", "")
    if (not settings.PROXY_DIAGNOSTICS_ENABLED or token is None
            or len(token.get_secret_value()) < 32
            or not secrets.compare_digest(supplied.encode(), token.get_secret_value().encode())):
        raise HTTPException(status_code=404)
    response.headers["Cache-Control"] = "no-store"
    peer = request.client.host if request.client else None
    identity = resolve_client_identity(request)
    xff = request.headers.get("x-forwarded-for")
    return {
        "peer": _classify(peer),
        "headers": {h: request.headers.get(h) for h in _ECHO},
        "x_forwarded_for_hops": [_classify(p) for p in xff.split(",")] if xff else [],
        "x_real_ip": _classify(request.headers.get("x-real-ip")),
        "other_header_names": sorted(h for h in request.headers.keys()
                                     if h.startswith(("x-envoy", "x-railway")) and h not in _ECHO),
        "app_resolution": {"mode": settings.TRUSTED_PROXY_MODE,
                           "resolved_ip": identity.resolved_ip, "peer_ip": identity.peer_ip},
    }
