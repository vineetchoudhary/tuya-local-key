"""Who may use the app: a login for direct access, and refusing changes another website asks for."""

import hmac
from urllib.parse import urlsplit

from flask import Blueprint, jsonify, request

from web import settings

blueprint = Blueprint("security", __name__)

APP_REQUEST_HEADER_VALUE = "tuya-local-key"   # X-Requested-With, sent by static/js/shared/api.js


def _from_ingress_proxy():
    """Supervisor's proxy peer, never a client-supplied header alone."""
    return request.remote_addr == "172.30.32.2" and bool(request.headers.get("X-Ingress-Path"))


@blueprint.before_app_request
def _require_auth():
    if not (settings.AUTH_USERNAME and settings.AUTH_PASSWORD):
        return

    if _from_ingress_proxy():
        return

    auth = request.authorization
    ok = bool(auth) and auth.type == "basic" and (
        hmac.compare_digest((auth.username or "").encode(), settings.AUTH_USERNAME.encode())
        & hmac.compare_digest((auth.password or "").encode(), settings.AUTH_PASSWORD.encode())
    )
    if not ok:
        return ("Authentication required.", 401,
                {"WWW-Authenticate": 'Basic realm="Tuya Local Key"'})


@blueprint.before_app_request
def _refuse_cross_site_changes():
    """Refuse changes another website asks the browser to make (CSRF).

    Browsers send Sec-Fetch-Site over HTTPS and to localhost. Over plain HTTP
    they send only Origin, which no longer matches Host behind a reverse proxy
    that rewrites it, so the app's own page also names itself in a header
    (static/js/shared/api.js). Another site cannot send that header without a
    CORS preflight, which the app never approves. A request with neither
    Sec-Fetch-Site nor Origin comes from a script or a tool. Home Assistant's
    own session already guards ingress.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        allowed = site in ("same-origin", "none")
    else:
        origin = request.headers.get("Origin")
        if (origin is None or _from_ingress_proxy()
                or request.headers.get("X-Requested-With") == APP_REQUEST_HEADER_VALUE):
            return None
        try:
            allowed = urlsplit(origin).netloc.lower() == request.host.lower()
        except ValueError:   # e.g. a malformed IPv6 address
            allowed = False
    if not allowed:
        return jsonify({"error": "cross_site_request"}), 403
    return None


@blueprint.after_app_request
def no_store_api_responses(response):
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response
