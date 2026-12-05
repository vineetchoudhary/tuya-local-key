#!/usr/bin/env python3
"""
tuya_devices.py — list your Smart Life devices via QR-code login.

No Tuya IoT developer account, no Access ID/Secret. You log in with your own
Smart Life app account:

  1. Enter your Smart Life "user code" (app -> Me -> gear -> Account and
     Security -> User Code).
  2. Scan the QR code this prints, in the Smart Life app (+ -> Scan), and tap
     "Confirm login".
  3. The devices in your account are listed with every field the SDK exposes
     (name, id, local_key, product_id, uuid, ip, online, timestamps, and the
     data point values/specifications with --json).

The session token is cached (~/.config/tuya-smartlife/session.json) and
auto-refreshed, so you only scan again when the login fully expires.

Auth uses Home Assistant's public "device sharing" app credentials
(client_id HA_3y9q4ak7g4ephrvke, schema haauthorize) via Tuya's official
tuya-device-sharing-sdk — the same mechanism the Home Assistant Tuya
integration and make-all/tuya-local use.
"""

import argparse
import json
import logging
import os
import re
import stat
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

# Home Assistant's public device-sharing app registration (not a secret; it is
# published in the HA/tuya-local source). The actual authorization is your QR
# scan — these just identify which app schema the login belongs to.
CLIENT_ID = "HA_3y9q4ak7g4ephrvke"
SCHEMA = "haauthorize"

DEFAULT_SESSION = os.path.expanduser("~/.config/tuya-smartlife/session.json")
DEFAULT_QR_PNG = os.path.join(os.getcwd(), "tuya-login-qr.png")

# Device attributes exposed by tuya_sharing.CustomerDevice.
TOKEN_FIELDS = ("t", "uid", "expire_time", "access_token", "refresh_token")

# Request timeout for the SDK (seconds)
REQUEST_TIMEOUT_SECONDS = 60

# How long a logout waits for Tuya, per request. Logging out has to stay quick
# and work offline, so this is far shorter than a device fetch gets.
REVOKE_TIMEOUT_SECONDS = 5

# What the SDK and urllib3 can write to the log, and what gives a secret away:
# the token renewal URL holds the refresh token, and a decrypted reply, logged
# at debug level, holds tokens and local keys.
REFRESH_TOKEN_IN_LOG = re.compile(r"(/v1\.0/m/token/)[^\s/?'\"]+")
SECRET_VALUE_IN_LOG = re.compile(
    r"""(?i)(['"](?:access_?token|refresh_?token|local_?key)['"]\s*:\s*)"""
    r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""
)
SDK_ERROR_BODY_IN_LOG = re.compile(r"^(Response error: code=\d+), content=.*", re.DOTALL)
# urllib3.util.retry logs each retried URL at debug level, the renewal URL too.
# urllib3.connection warns about a reply whose headers it cannot parse, with the full URL.
LOGGERS_WITH_SECRETS = ("tuya_sharing", "urllib3.connectionpool", "urllib3.util.retry", "urllib3.connection")


def _redact_secrets(record):
    """A logging filter: the line is still written, without the secret.

    The SDK logs a failed token renewal with the requests error, whose URL is
    /v1.0/m/token/<refresh token>. That line reaches the add-on log on any
    device fetch that renews a token while Tuya is out of reach.
    """
    try:
        message = record.getMessage()
    except Exception:
        # It could not be written anyway, and logging's error report would
        # print its arguments as they are.
        return False
    # The SDK formats HTTP error bodies as raw bytes. Keep the status alone.
    redacted = SDK_ERROR_BODY_IN_LOG.sub(r"\1", message)
    redacted = SECRET_VALUE_IN_LOG.sub(r'\1"<redacted>"', redacted)
    redacted = REFRESH_TOKEN_IN_LOG.sub(r"\1<redacted>", redacted)
    if redacted != message:
        record.msg, record.args = redacted, None
    return True


def _keep_secrets_out_of_logs():
    # On each logger, not on a handler, so it applies to every handler the app
    # or a user adds.
    for name in LOGGERS_WITH_SECRETS:
        logger = logging.getLogger(name)
        if _redact_secrets not in logger.filters:
            logger.addFilter(_redact_secrets)


_keep_secrets_out_of_logs()


class LoginError(Exception):
    """Raised when starting the QR login fails (e.g. an invalid user code)."""


# --------------------------------------------------------------------------- #
# Session persistence
# --------------------------------------------------------------------------- #
def load_session(path):
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def atomic_write(path, data, prefix=".tmp-"):
    """Write `data` (bytes) to `path` atomically, mode 600.

    Temp file + fsync + os.replace, so a crash mid-write can't leave a partial
    file where a session or a device cache is expected. Everything written this
    way holds secrets, hence 600.
    """
    path = os.fspath(path)
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        os.replace(tmp, path)  # atomic on POSIX
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


_session_write_lock = threading.Lock()


def save_session(path, session):
    payload = json.dumps(session, indent=2).encode("utf-8")
    with _session_write_lock:
        atomic_write(path, payload, prefix=".session-")


class _SessionSaver:
    """Passed to Manager; the SDK calls update_token() on every auto-refresh.

    Duck-typed (the SDK only needs an .update_token(dict) method), so we don't
    have to import tuya_sharing just to define this.
    """

    def __init__(self, path, session):
        self.path = path
        self.session = session

    def update_token(self, token_info):
        self.session["token_info"] = {k: token_info.get(k) for k in TOKEN_FIELDS}
        save_session(self.path, self.session)


# --------------------------------------------------------------------------- #
# Authentication
# --------------------------------------------------------------------------- #
USER_CODE_HELP = """\
You need your Smart Life "user code":
  Open the Smart Life app -> Me -> tap the gear icon (top-right)
  -> Account and Security -> User Code (at the bottom).
"""


def render_qr(content, png_path):
    import qrcode

    qr = qrcode.QRCode(border=2)
    qr.add_data(content)
    qr.make(fit=True)
    # Terminal QR (works in most terminals; invert scans better on dark themes).
    qr.print_ascii(invert=True)
    # Reliable PNG fallback in case the terminal QR won't scan.
    try:
        qr.make_image().save(png_path)
        print(f"(Saved {png_path}. Open it and scan that if the one above won't scan.)\n")
    except Exception:
        pass


def qr_png_bytes(content):
    """Return PNG bytes for a QR code encoding `content` (for the web UI)."""
    import io
    import qrcode

    buf = io.BytesIO()
    qrcode.make(content).save(buf, format="PNG")
    return buf.getvalue()


def mint_qr_token(user_code):
    """Ask Tuya for a login QR token. Raises LoginError on failure."""
    from tuya_sharing import LoginControl

    resp = LoginControl().qr_code(CLIENT_ID, SCHEMA, user_code)
    if not resp.get("success"):
        raise LoginError(f"Could not start login [{resp.get('code')}]: {resp.get('msg')}")
    return resp["result"]["qrcode"]


def _session_from_info(info, user_code):
    return {
        "client_id": CLIENT_ID,
        "user_code": user_code,
        "terminal_id": info.get("terminal_id"),
        "endpoint": info.get("endpoint") or info.get("end_point"),
        "token_info": {k: info.get(k) for k in TOKEN_FIELDS},
    }


def poll_login(token, user_code):
    """One non-blocking login check. Returns a session dict on success, else None."""
    from tuya_sharing import LoginControl

    try:
        ok, result = LoginControl().login_result(token, CLIENT_ID, user_code)
    except Exception:
        return None
    return _session_from_info(result, user_code) if ok else None


def qr_login(user_code, scheme, png_path, poll_seconds=150):
    """Interactive (CLI) QR login: prints the QR and blocks until confirmed."""
    if not user_code:
        print(USER_CODE_HELP)
        user_code = input("Enter your Smart Life user code: ").strip()
    if not user_code:
        raise SystemExit("A user code is required.")

    try:
        token = mint_qr_token(user_code)
    except LoginError as e:
        raise SystemExit(f"{e}\nDouble-check the user code (from the Smart Life app).")

    print("\nScan this QR code in the Smart Life app  (+  ->  Scan),")
    print("then tap \"Confirm login\":\n")
    render_qr(f"{scheme}--qrLogin?token={token}", png_path)

    print("Waiting for you to confirm in the app", end="", flush=True)
    deadline = time.time() + poll_seconds
    session = None
    while time.time() < deadline:
        session = poll_login(token, user_code)
        if session:
            break
        print(".", end="", flush=True)
        time.sleep(2)
    print()

    if not session:
        raise SystemExit(
            "Login timed out. The QR code expires quickly, so re-run and scan promptly."
        )
    print("Logged in.\n")
    return session

def _apply_request_timeout():
    # ponytail: rebinding the SDK's module globals is the only injection point;
    # ceiling: silently no-ops if the SDK stops reading DEFAULT_TIMEOUT here.
    try:
        import tuya_sharing.customerapi as customerapi
        import tuya_sharing.user as user

        customerapi.DEFAULT_TIMEOUT = user.DEFAULT_TIMEOUT = REQUEST_TIMEOUT_SECONDS
    except (ImportError, AttributeError):
        pass


def _manager(session, token_listener):
    from tuya_sharing import Manager

    return Manager(
        session.get("client_id", CLIENT_ID),
        session["user_code"],
        session["terminal_id"],
        session["endpoint"],
        session["token_info"],
        token_listener,
    )


def build_manager(session, session_path):
    _apply_request_timeout()
    return _manager(session, _SessionSaver(session_path, session))


SESSION_INVALID_ERROR_CODES = {
    "1002",  # access_token is null
    "1010",  # token is expired
    "1011",  # token invalid
    "1012",  # token status is invalid
    "1400",  # token invalid
    "2029",  # session status is invalid,
}


def is_session_invalid_error(error):
    """Whether an SDK error means this login no longer works, so a new QR login is needed."""
    if isinstance(error, KeyError):
        return True

    code = str(getattr(error, "error_code", ""))
    if code in SESSION_INVALID_ERROR_CODES:
        return True

    message = str(getattr(error, "error_message", error)).lower()
    if "sign invalid" in message or "signature invalid" in message:
        return code == "-9999999" or "-9999999" in message

    return any(
        marker in message
        for marker in (
            "access_token is null",
            "invalid token",
            "token is expired",
            "token invalid",
            "token expired",
            "token status is invalid",
            "login expired",
            "session expired",
            "session status is invalid",
        )
    )


def _token_rejected(error):
    """Tuya's own answer that a token no longer works. An SDK failure, such as
    a KeyError while it parses a reply, carries no error code and proves nothing."""
    return getattr(error, "error_code", None) is not None and is_session_invalid_error(error)


def revoke_session(session, timeout=REVOKE_TIMEOUT_SECONDS):
    """Ask Tuya to end this login, so its tokens stop working there too.

    Deleting the session file only forgets the tokens here. A copy of the file,
    in a backup say, would keep working until Tuya expires it.

    Returns True when Tuya confirmed, or when it rejected the login's token as
    no longer valid. Returns False when it answered without confirming. A
    rejection right after a token renewal that failed for another reason reads
    as False too: it proves only that the old access token expired, and the
    refresh token may still work. Raises when Tuya could not be reached (a
    ConnectionError that names only the error's type) or the SDK failed in
    another way. Callers log out locally whatever happens here.
    """
    # No token listener: a token renewed on the way must not be written back
    # to the session file the caller is deleting.
    manager = _manager(session, None)
    api = manager.customer_api
    send, get, post = api.session.request, api.get, api.post
    replies, renewals, unreachable = [], [], []

    def send_briefly(*args, **kwargs):
        # The SDK tries twice to renew an expired token before it posts. Once
        # Tuya is out of reach, later requests fail at once instead of each
        # waiting out the timeout again.
        if unreachable:
            raise ConnectionError(unreachable[0])
        try:
            return send(*args, **dict(kwargs, timeout=timeout))
        except Exception as error:
            # requests puts the URL in its message, the renewal URL holds the
            # refresh token, and the SDK logs that message. Keep the type only.
            unreachable.append(type(error).__name__)
            raise ConnectionError(unreachable[0]) from None

    def renew_and_keep(*args, **kwargs):
        # A logout makes no other GET: this is the SDK renewing the token, and
        # it keeps what went wrong to itself.
        try:
            renewals.append(get(*args, **kwargs))
        except Exception as error:
            renewals.append(error)
            raise
        return renewals[-1]

    def post_and_keep(*args, **kwargs):
        replies.append(post(*args, **kwargs))
        return replies[-1]

    # unload() drops the reply, and the SDK answers an HTTP error with None
    # instead of raising. Wrapping this one client's calls is the only way to
    # bound the wait and to know what Tuya said. If a later SDK stops routing
    # the logout through them, the result reads as unconfirmed, never as a
    # false success. A renewal that stops going through get() would let a
    # refused token read as ended: the tests with the real SDK fail then.
    api.session.request, api.get, api.post = send_briefly, renew_and_keep, post_and_keep
    try:
        manager.unload()
    except Exception as error:
        if not _token_rejected(error):
            raise
        # The rejected token ends the login if it was the one in use, or if
        # Tuya also refused to renew it.
        return not renewals or any(_token_rejected(renewal) for renewal in renewals)
    reply = replies[-1] if replies else None
    return isinstance(reply, dict) and reply.get("success") is True


class Devices(list):
    """A device list with authoritative home and room metadata for the web.

    Keep metadata on the collection rather than adding attributes to SDK
    devices, so CLI output and other callers still see the same device fields.
    A plain list from an older source simply has no established home metadata.
    """

    def __init__(self, devices=(), *, homes=(), home_ids=None, device_rooms=None):
        super().__init__(devices)
        self.homes = [{"id": str(home["id"]), "name": str(home.get("name") or "")}
                      for home in homes]
        self.home_ids = {str(device_id): list(dict.fromkeys(str(home_id) for home_id in ids))
                         for device_id, ids in (home_ids or {}).items()}
        # None means room lookups were not attempted (e.g. CLI/older data).
        # A missing ID means its lookup failed; an explicit None is no room.
        self.device_rooms = None if device_rooms is None else {
            str(device_id): None if room is None else {
                "id": str(room["id"]), "name": str(room.get("name") or ""),
                "display_order": room.get("display_order", 0),
            } for device_id, room in device_rooms.items()
        }


# Tuya answers one request per detail per device: three or four for its
# specifications, then one for its room. This many devices are asked about at a
# time. Each device's own requests still go one after another, in the SDK's order.
FETCH_WORKERS = 4

# The SDK's per-device requests, in the order DeviceRepository runs them. The
# report types are written into what the specification request returned.
DETAIL_STEPS = ("update_device_specification", "update_device_strategy_info",
                "update_device_report_type")

# The SDK renews a token inside whichever request first finds it about to
# expire, and the requests beside it would still carry the old one. With less
# than this left, a fetch asks about one device at a time, as the SDK does.
TOKEN_MARGIN_SECONDS = 300

# After a fetch fails while it asks about several devices at once and then works
# one device at a time, fetches go one device at a time for this long. A refusal
# can be passing, such as a busy Tuya, so later fetches try several again.
ONE_AT_A_TIME_SECONDS = 60 * 60

# Until when fetches go one device at a time (time.time()). 0 when they need not.
_one_device_at_a_time_until = 0.0


def _renew_one_at_a_time(api):
    """Let one request at a time renew the token on this SDK client.

    The SDK renews inside whichever request first finds the token close to
    expiry, and guards that with a plain flag: a request made beside it skips
    the renewal and goes on with the old token. Here it waits, then finds the
    token renewed. Reentrant, because the renewal's own request checks again.
    """
    renew = getattr(api, "refresh_access_token_if_need", None)
    if renew is None:
        return
    lock = threading.RLock()

    def renew_alone():
        with lock:
            renew()

    api.refresh_access_token_if_need = renew_alone


def _detail_steps(manager):
    """The SDK's per-device requests, when several devices can be asked at once.

    None leaves them to the SDK, which runs them one device at a time while it
    lists a home: for a token close to expiry, and for a client that does not
    have the methods this relies on.
    """
    if time.time() < _one_device_at_a_time_until:
        return None
    try:
        steps = [getattr(manager.device_repository, name) for name in DETAIL_STEPS]
        expires_at = manager.customer_api.token_info.expire_time / 1000
    except (AttributeError, TypeError):
        return None
    return steps if expires_at - time.time() > TOKEN_MARGIN_SECONDS else None


def _list_devices(manager, homes, deferred=()):
    """Manager.update_device_cache()'s loop, keeping each device's homes.

    `deferred` names the repository's per-device requests to leave out while
    listing. The caller makes them afterwards.
    """
    repository = manager.device_repository
    manager.device_map.clear()
    home_ids = {}
    for name in deferred:
        # On this one client: the SDK's listing calls these as it builds each device.
        setattr(repository, name, lambda device: None)
    try:
        for home in homes:
            for device in repository.query_devices_by_home(home.id):
                # The SDK keeps the last record if a shared device occurs in more
                # than one home. Retain that behavior and every reported membership.
                manager.device_map[device.id] = device
                membership = home_ids.setdefault(str(device.id), [])
                home_id = str(home.id)
                if home_id not in membership:
                    membership.append(home_id)
    finally:
        for name in deferred:
            delattr(repository, name)
    return home_ids


def _each(items, work, workers):
    """work(item) for every item, `workers` at a time. Results come in item order.

    A failure keeps items that have not started from starting. The first one in
    item order is raised once the items already under way finish.
    """
    items = list(items)
    if workers <= 1 or len(items) <= 1:
        return [work(item) for item in items]

    from concurrent.futures import ThreadPoolExecutor

    failed = threading.Event()

    def guarded(item):
        if failed.is_set():
            return None
        try:
            return work(item)
        except BaseException:
            failed.set()
            raise

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="tuya-fetch") as pool:
        futures = [pool.submit(guarded, item) for item in items]
    return [future.result() for future in futures]


def _device_rooms(manager, workers):
    """{device id: room, or None for no room}. A device whose lookup failed is left out."""
    from requests.exceptions import ConnectionError as RequestsConnectionError, Timeout

    unknown = object()
    offline = threading.Event()

    def room_of(device_id):
        if offline.is_set():
            return unknown
        try:
            room = manager.query_room_by_device(device_id)
        except (RequestsConnectionError, Timeout):
            # The device list is already usable. A transport outage should
            # not incur the same timeout for every remaining room lookup.
            offline.set()
            return unknown
        except Exception:
            # A failed optional lookup must not discard device keys or
            # label a device as unassigned. Leave its room unknown.
            return unknown
        if room is None:
            return None
        if room.id is None or not str(room.id):
            return unknown
        return {"id": room.id, "name": room.name, "display_order": getattr(room, "display_order", 0)}

    device_ids = list(manager.device_map)
    rooms = _each(device_ids, room_of, workers)
    return {str(device_id): room for device_id, room in zip(device_ids, rooms) if room is not unknown}


def devices_from_session(session, session_path, *, include_rooms=True):
    """Fetch the SDK's device list, retaining the homes it normally flattens.

    This is Manager.update_device_cache()'s public repository loop, with each
    device's home membership retained from the query that returned it. It uses
    the same requests and token refresh behavior, without inferring membership
    from owner_id or repeating the device/home calls. Web fetches also query
    each unique device's room. CLI callers skip that optional enrichment.

    The SDK asks about one device at a time, which is most of the time a fetch
    takes. Here FETCH_WORKERS devices are asked about at once. If that fails
    for a reason other than the network, the fetch is made again the SDK's way,
    and so are the fetches in the next ONE_AT_A_TIME_SECONDS.
    """
    global _one_device_at_a_time_until
    from requests.exceptions import ConnectionError as RequestsConnectionError, Timeout

    manager = build_manager(session, session_path)
    # First and alone: this is the request that renews a token about to expire.
    homes = manager.home_repository.query_homes()
    manager.user_homes = homes
    steps = _detail_steps(manager)
    workers = FETCH_WORKERS if steps else 1
    if steps:
        # A long fetch can still reach the token's renewal with several requests out.
        _renew_one_at_a_time(manager.customer_api)
    try:
        home_ids = _list_devices(manager, homes, DETAIL_STEPS if steps else ())
        if steps:
            # A device listed in two homes is asked about once, as the record kept.
            _each(manager.device_map.values(), lambda device: [step(device) for step in steps], workers)
    except (RequestsConnectionError, Timeout):
        raise   # Tuya is out of reach either way
    except Exception as error:
        if not steps:
            raise
        # The type only: a message could carry a device's details.
        print(f"Fetching several devices at once failed ({type(error).__name__}). "
              "Fetching one device at a time.", file=sys.stderr)
        workers = 1
        home_ids = _list_devices(manager, homes)
        # It worked this way, so asking about several at once was the difference.
        _one_device_at_a_time_until = time.time() + ONE_AT_A_TIME_SECONDS
    device_rooms = _device_rooms(manager, workers) if include_rooms else None
    return Devices(manager.device_map.values(), homes=[
        {"id": home.id, "name": home.name} for home in homes],
        home_ids=home_ids, device_rooms=device_rooms)


def get_devices(args):
    """Obtain devices, reusing a cached session when possible."""
    session = None if args.relogin else load_session(args.session)

    if session:
        try:
            return devices_from_session(session, args.session, include_rooms=False)
        except Exception as e:
            print(f"Saved session unusable ({e}). Re-authenticating…\n")

    session = qr_login(args.user_code, args.scheme, args.qr_png)
    save_session(args.session, session)
    return devices_from_session(session, args.session, include_rooms=False)


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def fmt_time(value):
    if value in (None, "", 0):
        return "-"
    try:
        ts = int(value)
    except (TypeError, ValueError):
        return str(value)
    if ts > 1_000_000_000_000:  # milliseconds
        ts //= 1000
    try:
        dt = datetime.fromtimestamp(ts, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return str(value)  # out-of-range timestamp: show it raw, don't 500 the list
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def g(device, attr, default=None):
    return getattr(device, attr, default)


# Single-value attributes of tuya_sharing.CustomerDevice, in display order. The
# SDK builds each device as a SimpleNamespace over Tuya's raw payload, so
# device_dict() also picks up whatever else Tuya returned for the account —
# these are only the ones we know how to order.
SCALAR_ATTRS = (
    "name", "id", "uuid", "local_key", "product_id", "product_name",
    "category", "model", "ip", "lat", "lon", "time_zone", "online", "sub",
    "support_local", "asset_id", "owner_id", "uid", "biz_type",
    "icon", "active_time", "create_time", "update_time",
)

# Bookkeeping the SDK keeps on a device for itself, not something Tuya reports.
# set_up only marks a device for push subscription (Home Assistant sets it per
# entity), so it would read "No" for every device here.
SDK_ONLY_ATTRS = ("set_up",)

# Timestamps (epoch seconds or milliseconds) that fmt_time() humanizes.
TIME_ATTRS = ("active_time", "create_time", "update_time")

# Per-device maps the SDK fills in after the device list call: current data
# point values, the command/status specifications, and the local dp id mapping.
SPEC_ATTRS = ("status", "function", "status_range", "local_strategy")


def _plain(value):
    """JSON-safe copy of an SDK value.

    DeviceFunction/DeviceStatusRange are namespaces, and local_strategy is keyed
    by int dp id, so neither survives json.dump/jsonify unhelped.
    """
    if isinstance(value, SimpleNamespace):
        value = vars(value)
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def device_dict(device):
    """Everything the SDK knows about a device, JSON-safe.

    Known scalars first (in SCALAR_ATTRS order), then any extra fields Tuya
    returned, then the nested spec/state maps.
    """
    data = {a: _plain(g(device, a)) for a in SCALAR_ATTRS if hasattr(device, a)}
    for key, value in sorted(vars(device).items()):
        if key not in data and key not in SPEC_ATTRS and key not in SDK_ONLY_ATTRS:
            data[key] = _plain(value)
    for attr in SPEC_ATTRS:
        value = g(device, attr)
        if value:
            data[attr] = _plain(value)
    return data


def web_dict(device):
    """device_dict() with timestamps humanized for the web UI.

    Raw epochs move to `epochs` so the UI can show both, and `online` is
    coerced to a real bool (Tuya sometimes reports 0/1).
    """
    data = device_dict(device)
    epochs = {k: data[k] for k in TIME_ATTRS if k in data}
    for key, epoch in epochs.items():
        data[key] = fmt_time(epoch)
    data["online"] = bool(data.get("online"))
    if epochs:
        data["epochs"] = epochs
    return data


# --------------------------------------------------------------------------- #
# Comparing two device lists
# --------------------------------------------------------------------------- #
def diff_devices(previous, current):
    """What changed between two web_dict() lists, keyed by device id.

    A rotated local_key gets its own bucket because it is the change that
    silently breaks anything holding the old one — LocalTuya, tinytuya,
    tuya-local all just stop decrypting. Renames are tracked alongside it only
    so a changed device is recognisable by the name you know it under.

    Key values never appear in the result, just the fact that one moved.
    """
    before = {d.get("id"): d for d in previous if d.get("id")}
    after = {d.get("id"): d for d in current if d.get("id")}
    changes = {"key_changed": [], "added": [], "removed": [], "renamed": []}

    for device_id, device in after.items():
        was = before.get(device_id)
        name = device.get("name") or ""
        if was is None:
            changes["added"].append({"id": device_id, "name": name})
            continue
        if was.get("local_key") != device.get("local_key"):
            changes["key_changed"].append({"id": device_id, "name": name})
        if (was.get("name") or "") != name:
            changes["renamed"].append(
                {"id": device_id, "name": name, "was": was.get("name") or ""}
            )

    for device_id, device in before.items():
        if device_id not in after:
            removed = {"id": device_id, "name": device.get("name") or ""}
            # Removed records no longer exist in the current list. Keep their
            # established filter metadata so removed notices remain in scope.
            if isinstance(device.get("home_ids"), list):
                removed["home_ids"] = list(device["home_ids"])
            for field in ("room_status", "room_id", "room_name", "room_display_order", "category", "online"):
                if field in device:
                    removed[field] = device[field]
            changes["removed"].append(removed)

    for entries in changes.values():
        entries.sort(key=lambda e: (e["name"].lower(), e["id"]))
    return changes


def _with_lan(device, lan):
    """device_dict(), plus the LAN scan's fields for it when there was a scan."""
    data = device_dict(device)
    if lan is not None:
        data.update(lan.get(data.get("id"), LAN_FIELDS_MISSING))
    return data


# What --scan adds to each device, and what a device the scan didn't reach gets.
LAN_FIELDS_MISSING = {"local_ip": "", "protocol_version": "", "device22": False, "lan_status": ""}


def print_devices(devices, lan=None):
    online = sum(1 for d in devices if g(d, "online"))
    print(f"Found {len(devices)} device(s): "
          f"{online} online, {len(devices) - online} offline\n")
    for i, d in enumerate(devices, 1):
        data = _with_lan(d, lan)
        title = data.get("name") or "(unnamed)"
        status = "online" if data.get("online") else "offline"
        print(f"[{i:>3}] {title} ({status})")
        for key, value in data.items():
            if isinstance(value, dict):  # status/function/status_range/…: --json has the detail
                count = len(value)
                value = f"{count} entr{'y' if count == 1 else 'ies'}"
            elif key in TIME_ATTRS:
                value = fmt_time(value)
            elif value is None or value == "":
                value = "-"
            print(f"      {key:<14}: {value}")
        print()


def export_csv(devices, path, lan=None):
    """One row per device, one column per flat field any device has."""
    import csv

    rows = [_with_lan(d, lan) for d in devices]
    columns = []
    for row in rows:
        for key, value in row.items():
            if key not in columns and not isinstance(value, (dict, list)):
                columns.append(key)  # the spec maps don't fit a cell
        for key in TIME_ATTRS:
            if key in row:
                row[key] = fmt_time(row[key])
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def scan_lan(devices, targets, routers=None):
    """Run lan_scan over `targets` for these devices: {device id: LAN fields}.

    `routers` are the addresses lan_scan.likely_routers() picked out: scanned,
    but not listed as refused. Progress and the summary go to stderr, so --json
    output stays clean. The CLI keeps no state, so every run is a first scan.
    """
    import lan_scan

    print(f"Scanning {len(targets)} address(es) on TCP port {lan_scan.PORT}…", file=sys.stderr)
    listed = [device_dict(d) for d in devices]
    outcome = lan_scan.scan(targets, listed, routers=routers)
    summary = outcome["summary"]
    by_id = {d.get("id"): d for d in listed}
    line = (f"Found {summary['matched']} of {summary['devices']} device(s) on the local "
            f"network in {summary['duration']} s.")
    if summary["refused"]:
        line += (f" {len(summary['refused'])} address(es) refused the connection on port "
                 f"{lan_scan.PORT}: {', '.join(summary['refused'])}. They may not be Tuya "
                 "devices at all, since any device that doesn't use that port refuses. A Tuya "
                 "device also refuses while another local client holds its only connection.")
    unnamed = summary.get("unnamed_gateways") or []
    if unnamed:
        found = ", ".join(
            f"{g['ip']} ({', '.join((by_id.get(i) or {}).get('name') or i for i in g['sub_devices'])})"
            for g in unnamed)
        line += (f" {len(unnamed)} gateway(s) answered to local keys Tuya lists on sub-devices: "
                 f"{found}. Tuya doesn't say which gateway has which key. Match each IP to a "
                 "gateway in your router's client list: its key is the one on the sub-devices "
                 "listed with that IP.")
    print(line + "\n", file=sys.stderr)
    lan = {}
    for dev_id, result in outcome["results"].items():
        lan[dev_id] = {
            "local_ip": result.get("ip") or "",
            "protocol_version": result.get("version") or "",
            "device22": bool(result.get("device22")),
            "lan_status": result.get("status") or "",
        }
        source = result.get("key_from")
        if source:
            # A gateway Tuya lists without a key answered to its sub-device's.
            lan[dev_id]["local_key"] = (by_id.get(source) or {}).get("local_key") or ""
            lan[dev_id]["local_key_from"] = source
        if result.get("gateway_id"):
            # A sub-device's IP and version are its gateway's, so name that gateway.
            lan[dev_id]["lan_gateway_id"] = result["gateway_id"]
        if "sub_online" in result:
            # Whether its gateway reports it online. The gateway answering doesn't say.
            lan[dev_id]["lan_sub_online"] = bool(result["sub_online"])
    return lan


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="List Smart Life devices via QR-code login (no developer account)."
    )
    p.add_argument("--user-code", help="Smart Life user code (else you'll be prompted)")
    p.add_argument("--scheme", default="smartlife", choices=["tuyaSmart", "smartlife"],
                   help="QR login scheme prefix (default: smartlife). The Smart Life app scans both.")
    p.add_argument("--session", default=DEFAULT_SESSION,
                   help=f"Session cache file (default: {DEFAULT_SESSION})")
    p.add_argument("--qr-png", default=DEFAULT_QR_PNG,
                   help=f"Where to save the QR PNG fallback (default: {DEFAULT_QR_PNG})")
    p.add_argument("--relogin", action="store_true",
                   help="Ignore the cached session and scan a new QR code")
    p.add_argument("--logout", action="store_true",
                   help="Delete the cached session, ask Tuya to end the login, and exit")
    p.add_argument("--json", action="store_true", help="Output raw JSON")
    p.add_argument("--csv", metavar="PATH", help="Also write results to a CSV file")
    p.add_argument("--scan", metavar="TARGETS",
                   help="Also find each device on the local network and its protocol "
                        "version, over TCP port 6668: your IoT VLAN or subnet, or device "
                        "IPs, comma-separated, e.g. 192.168.2.0/24")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    if args.logout:
        if os.path.isfile(args.session):
            session = load_session(args.session)
            # First, so Ctrl-C while Tuya is slow to answer still logs out here.
            os.remove(args.session)
            print(f"Removed {args.session}")
            if session:
                try:
                    ended = revoke_session(session)
                except Exception:
                    # The error text could carry a token.
                    ended = False
                print("Tuya ended this login." if ended else
                      "Tuya did not confirm that this login ended. It may stay valid at Tuya until it expires.")
        else:
            print("No cached session to remove.")
        return

    targets = routers = None
    if args.scan:
        import lan_scan

        try:
            targets = lan_scan.parse_targets(args.scan)
        except lan_scan.TargetError as e:
            sys.exit(f"--scan: {e}")
        routers = lan_scan.likely_routers(args.scan)

    devices = get_devices(args)
    lan = None
    if targets:
        # The scan is an extra: whatever goes wrong in it, the list still prints.
        try:
            lan = scan_lan(devices, targets, routers)
        except Exception as e:
            import lan_scan

            # Only our own messages are safe to print: another error's text
            # could carry a device's repr, key included.
            why = str(e) if isinstance(e, lan_scan.ScannerUnavailable) else type(e).__name__
            print(f"Skipping --scan: {why}. The device list below doesn't include "
                  "local IPs or protocol versions.\n", file=sys.stderr)

    if args.json:
        print(json.dumps([_with_lan(d, lan) for d in devices], indent=2, ensure_ascii=False))
    else:
        print_devices(devices, lan)

    if args.csv:
        export_csv(devices, args.csv, lan)
        print(f"Wrote {len(devices)} row(s) to {args.csv}")

    if not devices:
        print("No devices found in this account. Make sure your devices are "
              "paired in the Smart Life app under this account.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
