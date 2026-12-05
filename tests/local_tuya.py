"""A stand-in for Tuya's API on a local port, for running the real SDK client.

It speaks the SDK's request signing and encryption, so tuya_sharing works
against it unchanged. Nothing here reaches Tuya.
"""

import hashlib
import http.server
import json
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

from tuya_sharing import customerapi

REFRESH_TOKEN = "refresh-token-value"

DEVICE_PATHS = (
    (re.compile(r"^/v1\.1/m/life/([^/]+)/specifications$"), "specifications"),
    (re.compile(r"^/v1\.0/m/life/devices/([^/]+)/status$"), "strategy"),
    (re.compile(r"^/v1\.0/m/life/ha/([^/]+)/code/custom-type$"), "custom_type"),
    (re.compile(r"^/v1\.0/m/life/ha/([^/]+)/dp-report-types$"), "report_types"),
    (re.compile(r"^/v1\.0/m/thing/ha/([^/]+)/room$"), "room"),
)

DROP = "drop"   # a failure that closes the connection without answering


def device(device_id, **fields):
    """A device record as Tuya lists it in a home."""
    return dict({
        "id": device_id, "name": f"Device {device_id}", "local_key": f"key-{device_id}",
        "category": "cz", "product_id": f"product-{device_id}", "product_name": "Plug",
        "sub": False, "uuid": f"uuid-{device_id}", "asset_id": "", "online": True,
        "icon": "smart/icon/plug.png", "ip": "203.0.113.10", "time_zone": "+05:30",
        "active_time": 1, "create_time": 1, "update_time": 1,
        "status": [{"code": "switch", "value": True}],
    }, **fields)


def session(endpoint, expires_in=7200):
    """A saved login for the server at `endpoint`, with this many seconds left on its token."""
    return {
        "client_id": "client", "user_code": "user-code", "terminal_id": "terminal",
        "endpoint": endpoint,
        "token_info": {"t": int(time.time() * 1000), "expire_time": expires_in, "uid": "uid",
                       "access_token": "access-token-value", "refresh_token": REFRESH_TOKEN},
    }


class LocalTuya:
    """homes: {home id: [device records]}. rooms: {device id: room or None}.

    `fail(kind, device_id)` may return an HTTP status, an API error as
    {"code", "msg"}, or DROP, to fail that request. `kind` is "homes",
    "devices", "token", or one of the DEVICE_PATHS names. A renewed token
    lasts `renewed_for` seconds.
    """

    def __init__(self, homes, *, rooms=None, delay=0.0, fail=None, renewed_for=7200):
        self.homes = homes
        self.rooms = rooms or {}
        self.delay = delay
        self.fail = fail or (lambda kind, device_id: None)
        self.renewed_for = renewed_for
        self.requests = []      # (kind, device id or None), in arrival order
        self.most_at_once = 0
        self._active = 0
        self._lock = threading.Lock()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                outer._serve(self)

            def log_message(self, *args):
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.endpoint = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()

    def count(self, kind, device_id=None):
        return sum(1 for seen in self.requests
                   if seen[0] == kind and device_id in (None, seen[1]))

    def _route(self, path, params):
        if path == "/v1.0/m/life/users/homes":
            return "homes", None, [{"ownerId": home_id, "name": f"Home {home_id}"} for home_id in self.homes]
        if path == "/v1.0/m/life/ha/home/devices":
            return "devices", None, [dict(record) for record in self.homes[params["homeId"]]]
        if path.startswith("/v1.0/m/token/"):
            return "token", None, {"expireTime": self.renewed_for, "uid": "uid",
                                   "accessToken": "renewed-access-token", "refreshToken": REFRESH_TOKEN}
        for pattern, kind in DEVICE_PATHS:
            match = pattern.match(path)
            if match:
                return kind, match.group(1), getattr(self, "_" + kind)(match.group(1))
        raise KeyError(path)

    # Every answer names its device, so one device's details landing on another shows.
    def _specifications(self, device_id):
        spec = {"code": "switch", "type": "Boolean", "values": json.dumps({"of": device_id})}
        return {"functions": [dict(spec, name="Switch", desc="")], "status": [spec]}

    def _strategy(self, device_id):
        return {"productKey": f"product-{device_id}", "dpStatusRelationDTOS": [{
            "supportLocal": True, "dpId": 1, "valueConvert": "raw", "statusCode": "switch",
            "statusFormat": "{}", "valueDesc": "{}", "valueType": "Boolean", "enumMappingMap": {}}]}

    def _custom_type(self, device_id):
        return False

    def _report_types(self, device_id):
        return [{"dp_code": "switch", "report_type": f"sum-{device_id}"}]

    def _room(self, device_id):
        return self.rooms.get(device_id)

    def _serve(self, handler):
        url = urlsplit(handler.path)
        request_id = handler.headers["X-requestId"]
        hash_key = hashlib.md5((request_id + REFRESH_TOKEN).encode()).hexdigest()
        secret = customerapi._secret_generating(request_id, "", hash_key)
        encrypted = parse_qs(url.query).get("encdata")
        params = json.loads(customerapi._aex_gcm_decrypt(encrypted[0], secret)) if encrypted else {}
        kind, device_id, result = self._route(url.path, params)
        with self._lock:
            self.requests.append((kind, device_id))
            self._active += 1
            self.most_at_once = max(self.most_at_once, self._active)
            failure = self.fail(kind, device_id)
        try:
            if self.delay:
                time.sleep(self.delay)
            if failure == DROP:
                handler.close_connection = True
                handler.connection.close()
                return
            status, body = 200, {"success": True, "t": int(time.time() * 1000)}
            if isinstance(failure, int):
                status = failure
            elif failure:
                body = {"success": False, "t": body["t"], "code": failure["code"], "msg": failure["msg"]}
            else:
                body["result"] = customerapi._aes_gcm_encrypt(json.dumps(result), secret).decode()
            payload = json.dumps(body).encode()
            handler.send_response(status)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(payload)))
            handler.end_headers()
            handler.wfile.write(payload)
        finally:
            with self._lock:
                self._active -= 1
