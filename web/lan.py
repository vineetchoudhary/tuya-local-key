"""Network scans (see lan_scan): local IPs and protocol versions, and reading a device's current values."""

import base64
import hashlib
import logging
import os
import threading
import time

from flask import Blueprint, jsonify

import change_history
import device_preferences
import device_values
import lan_scan
import tuya_devices as core
from web import caches, common, history, settings, state

blueprint = Blueprint("lan", __name__)
log = logging.getLogger("app")   # Flask's app.logger


def _key_digest(local_key):
    return hashlib.sha256(str(local_key or "").encode("utf-8")).hexdigest()


def _device_link(device):
    """The cloud relationship used when checking a sub-device or lending a key.

    Saved scan evidence stores this, so a new field here would invalidate every
    saved result after an upgrade. Check other fields per scan, like device_uuids.
    """
    return {field: device.get(field) for field in ("gateway_id", "node_id", "sub", "category")}


def _lan_key_evidence(job, dev_id, result, results, current):
    """Private evidence tying a successful result to its scan's keys and links.

    A child's result proves only its gateway connection. It inherits the
    gateway's key dependencies, including the sub-device lending a key to a
    keyless gateway. Protocol 3.1 still only identifies a plaintext reply;
    unchanged key evidence must never be presented as key authentication there.
    """
    if result.get("status") not in (lan_scan.OK, lan_scan.VIA_GATEWAY) or not result.get("ip"):
        return None
    dependencies = {dev_id}
    connection = result
    connection_id = dev_id
    if result.get("status") == lan_scan.VIA_GATEWAY:
        gateway_id = result.get("gateway_id")
        if gateway_id in current:
            connection = results.get(gateway_id) or {}
            if (connection.get("status") != lan_scan.OK
                    or connection.get("ip") != result.get("ip")
                    or connection.get("version") != result.get("version")):
                return None
            dependencies.add(gateway_id)
            connection_id = gateway_id
    if connection.get("key_from"):
        dependencies.add(connection["key_from"])
    key_id = connection.get("key_from") or connection_id
    if not (current.get(key_id) or {}).get("local_key"):
        return None
    keys, links = job["key_digests"], job["device_links"]
    if any(dep not in keys or dep not in links for dep in dependencies):
        return None
    return {
        "key_digests": {dep: keys[dep] for dep in dependencies},
        "device_links": {dep: links[dep] for dep in dependencies},
        "gateway_id": result.get("gateway_id"),
        "key_from": result.get("key_from"),
    }


def lan_key_current(result, evidence, current):
    """Whether this saved connection used the keys and relationships listed now."""
    if not evidence or result.get("status") not in (lan_scan.OK, lan_scan.VIA_GATEWAY):
        return False
    if any(result.get(field) != evidence.get(field) for field in ("gateway_id", "key_from")):
        return False
    keys, links = evidence.get("key_digests") or {}, evidence.get("device_links") or {}
    return bool(keys) and all(
        dev_id in current
        and digest == _key_digest(current[dev_id].get("local_key"))
        and links.get(dev_id) == _device_link(current[dev_id])
        for dev_id, digest in keys.items()
    )


def job_view(job):
    if not job:
        return None
    view = {k: job.get(k) for k in (
        "id", "kind", "state", "device_id", "targets", "started_at",
        "finished_at", "summary", "result", "error", "also",
    )}
    view["progress"] = dict(job.get("progress") or {})
    # Cancelled, but the checks already under way still finishing.
    view["cancelling"] = job.get("state") == "running" and job["cancel"].is_set()
    return view


def _lent_key(result, current):
    """The sub-device key a keyless gateway's result says it answered to."""
    source = (result or {}).get("key_from")
    return (current.get(source) or {}).get("local_key") if source else None


def _hand_over_gateway_keys(merged, results, current):
    """A sub-device key is one gateway's. A gateway that just answered to one
    takes it from any other gateway stored with it, and sub-devices stored as
    reached through it under another key lose that link. Both come from a
    check that took one gateway for another, which the next check undoes."""
    fresh = {}   # key -> the gateway that just answered to it
    for dev_id, result in results.items():
        key = _lent_key(result, current)
        if key and result.get("status") == lan_scan.OK:
            fresh[key] = dev_id
    keys = {gateway_id: key for key, gateway_id in fresh.items()}
    for dev_id, result in list(merged.items()):
        if dev_id in results:
            continue
        device = current.get(dev_id) or {}
        key = _lent_key(result, current)
        if key and fresh.get(key, dev_id) != dev_id:
            del merged[dev_id]
        elif (result.get("status") == lan_scan.VIA_GATEWAY and result.get("gateway_id") in keys
              and not device.get("gateway_id")
              and device.get("local_key") != keys[result["gateway_id"]]):
            merged[dev_id] = dict(result, gateway_id=None)


def _remembered(stored):
    """What a scan starts from: each device's last address and version, and
    for a keyless gateway, the sub-device key it answered to."""
    remembered = {}
    for dev_id, r in stored.items():
        if r.get("status") == lan_scan.VIA_GATEWAY:
            continue
        entry = {"ip": r["ip"], "version": r.get("version"),
                 "device22": r.get("device22", False)} if r.get("ip") else {}
        if r.get("key_from"):
            # Kept even when its last result has no address.
            entry["key_from"] = r["key_from"]
        if entry:
            remembered[dev_id] = entry
    return remembered


def _gateways_left(devices, stored):
    """(gateway id, ip) for each keyless gateway a check just left with only
    one key it can have, and the address where that key answered last. Its
    own check could only confirm that, so it runs without being asked."""
    lent, _ = lan_scan.lend_keys(devices, _remembered(stored))
    left = []
    for gateway_id, source in lent.items():
        if (stored.get(gateway_id) or {}).get("key_from"):
            continue   # found before, whatever it answered since
        ip = (stored.get(source) or {}).get("ip")
        if ip:
            left.append((gateway_id, ip))
    return left


def _merge_lan(job, outcome, current):
    """Fold a finished scan into the stored results. Hold state.lan_lock."""
    key = job["session_key"]
    stored = caches.lan_body_for(key) or caches.empty_lan_body()
    body = dict(stored)
    previous = stored.get("results") or {}

    if job["kind"] == "device":
        # A device found is news wherever it was found. A failure only says
        # something about the address the device was known at: one at an
        # address typed in by hand (a typo, a guess) must not replace what is
        # stored. The job's own result still reports it.
        checked = outcome["results"].get(job["device_id"]) or {}
        known_ip = (previous.get(job["device_id"]) or {}).get("ip")
        if checked.get("status") != lan_scan.OK and checked.get("ip") != known_ip:
            return

    results = {}
    for dev_id, result in outcome["results"].items():
        device = current.get(dev_id)
        if device is None:
            continue   # gone from the device list while the scan ran
        if job["key_digests"].get(dev_id) != _key_digest(device.get("local_key")):
            continue   # a Refresh changed its key mid-scan; this result proves nothing
        source = result.get("key_from")
        if source and job["key_digests"].get(source) != _key_digest(
                (current.get(source) or {}).get("local_key")):
            continue   # the same, for the sub-device key a keyless gateway answered to
        results[dev_id] = result

    names = {dev_id: d.get("name") or "" for dev_id, d in current.items()}
    changes = lan_scan.diff_results(previous, results, names)
    gateways = lan_scan.gateway_ids(current.values())
    merged = {dev_id: r for dev_id, r in previous.items()
              if dev_id in current
              and not (dev_id in gateways and r.get("status") == lan_scan.VIA_GATEWAY)}
    merged.update(results)
    _hand_over_gateway_keys(merged, results, current)
    body["results"] = merged
    evidence = {dev_id: proof for dev_id, proof in (stored.get("key_evidence") or {}).items()
                if dev_id in merged}
    for dev_id, result in results.items():
        proof = _lan_key_evidence(job, dev_id, result, results, current)
        if proof:
            evidence[dev_id] = proof
        else:
            evidence.pop(dev_id, None)
    # This map stays inside the encrypted cache. API consumers receive only a
    # boolean, so key fingerprints never enter JSON responses or CSV exports.
    body["key_evidence"] = evidence

    now = time.time()
    whole = job["kind"] == "scan" and not outcome["summary"]["cancelled"]
    if job["kind"] == "scan":
        body["summary"] = outcome["summary"]
        body["targets"] = job["targets"]
    if whole:
        # A full scan speaks for every device, like a Refresh does for the list.
        body["changes"] = changes if any(changes.values()) else None
        body["changes_at"] = now if body["changes"] else None
    else:
        # A single check or a cancelled scan only speaks for what it reached:
        # what it found replaces that device's entry of the same kind, and a
        # device that answers to its key again no longer counts as failing.
        existing = body.get("changes") or {}
        combined = {}
        for kind, entries in changes.items():
            fresh = {e["id"] for e in entries}
            kept = [
                e for e in existing.get(kind, [])
                if e["id"] not in fresh and not (
                    kind == "local_key_failed"
                    and (results.get(e["id"]) or {}).get("status") == lan_scan.OK)
            ]
            combined[kind] = sorted(kept + entries, key=lambda e: (e["name"].lower(), e["id"]))
        if not any(combined.values()):
            body["changes"] = body["changes_at"] = None
        else:
            body["changes"] = combined
            if any(changes.values()) or not body.get("changes_at"):
                body["changes_at"] = now   # something new: show the notice again
    caches.save_lan(key, body)
    # The results are saved, so a history failure must not fail the scan.
    try:
        # History accepts only the part of this outcome that is supported by the
        # same keys, relationships and actual scan coverage at commit time.
        accepted = {}
        coverage = outcome.get("coverage", {})
        for dev_id, result in results.items():
            dependencies = {dev_id}
            gateway = result.get("gateway_id") or (current.get(dev_id) or {}).get("gateway_id")
            if gateway:
                dependencies.add(gateway)
            source = result.get("key_from") or (merged.get(gateway) or {}).get("key_from")
            if source:
                dependencies.add(source)
            if any(dep not in current
                   or job["key_digests"].get(dep) != _key_digest(current[dep].get("local_key"))
                   or job["device_links"].get(dep) != _device_link(current[dep])
                   # A re-paired device keeps its key but not its identity.
                   or job["device_uuids"].get(dep) != current[dep].get("uuid")
                   for dep in dependencies):
                continue
            positive = result.get("status") == lan_scan.OK
            child_report = result.get("status") == lan_scan.VIA_GATEWAY and type(result.get("sub_online")) is bool
            if not positive and not child_report:
                ip = result.get("ip")
                if (outcome["summary"].get("cancelled") or not coverage.get(dev_id)
                        or not ip or ip != (previous.get(dev_id) or {}).get("ip")):
                    continue
            accepted[dev_id] = result
        session = core.load_session(settings.SESSION_FILE)
        account = device_preferences.account_id(session)
        # On upgrade, the displayed reachable result may predate LAN history.
        # Import its original observation only when its saved key/relationship
        # evidence still matches. Use the cache from before this outcome, not
        # the new failure that has just replaced it in the displayed results.
        prior_evidence = stored.get("key_evidence") or {}
        trusted = {dev_id: result for dev_id, result in previous.items()
                   if lan_key_current(result, prior_evidence.get(dev_id), current)}
        state.history_store.seed_lan_cache(account, trusted, list(current.values()),
                                           epoch=job.get("history_epoch"))
        state.history_store.observe_lan(account, accepted, list(current.values()),
                                        "lan:" + job["id"] + ":" + (job.get("device_id") or "scan"),
                                        epoch=job.get("history_epoch"))
    except (change_history.HistoryError, device_preferences.AccountIdentityError, OSError):
        history.history_not_saved()
    except Exception as error:
        history.history_unexpected(error)


def _run_lan_job(job, targets, devices, known, only, routers):
    def progress(snapshot):
        with state.lan_lock:
            job["progress"] = snapshot

    # Anything tinytuya does wrong ends here, in this job. The device list and
    # the stored results are never touched by a scan that didn't finish.
    try:
        outcome = lan_scan.scan(targets, devices, known, progress=progress,
                                cancel=job["cancel"], only=only, routers=routers)
    except lan_scan.ScannerUnavailable as e:
        log.warning("LAN scan unavailable: %s", e)
        with state.lan_lock:
            job.update(state="failed", error="scanner_unavailable", finished_at=time.time())
        return
    except Exception as e:
        # The type only: a message could carry a device's repr, which has its key.
        log.warning("LAN scan failed: %s", type(e).__name__)
        with state.lan_lock:
            job.update(state="failed", error="scan_failed", finished_at=time.time())
        return

    try:
        result = outcome["results"].get(job["device_id"]) if job["device_id"] else None
        if not _save_lan_outcome(job, outcome):
            return
        also = []
        if job["kind"] == "device" and (result or {}).get("key_from") and result["status"] == lan_scan.OK:
            also = _check_gateways_left(job, devices)
        with state.lan_lock:
            if state.lan_job is job and job["state"] == "running":
                job.update(
                    state="cancelled" if outcome["summary"]["cancelled"] else "done",
                    finished_at=time.time(),
                    summary=outcome["summary"],
                    result=result,
                    also=also,
                )
    except Exception as e:
        # A job left "running" would refuse every later scan until a logout.
        log.warning("LAN scan results not saved: %s", type(e).__name__)
        with state.lan_lock:
            job.update(state="failed", error="scan_failed", finished_at=time.time())


def _save_lan_outcome(job, outcome, device_id=None):
    """Merge an outcome into the stored results, unless the session it belongs
    to is gone. Returns False, and marks the job discarded, if it is. With
    device_id, it is merged as a check of that device."""
    with state.account_lock:
        session, session_key = common.lan_session()
        current = {d.get("id"): d for d in (caches.session_devices(session) or [])} if session else {}
        with state.lan_lock:
            if state.lan_job is not job or session_key != job["session_key"]:
                # Logged out or reauthenticated while it ran.
                job.update(state="discarded", finished_at=time.time())
                return False
            _merge_lan(dict(job, device_id=device_id) if device_id else job, outcome, current)
    return True


def _check_gateways_left(job, devices):
    """A check that named a keyless gateway can leave one key for another
    gateway: check that one too, where its key answered last. Returns
    [{"device_id", "result"}] for the job's view."""
    with state.lan_lock:
        stored = (caches.lan_body_for(job["session_key"]) or caches.empty_lan_body()).get("results") or {}
    also = []
    for gateway_id, ip in _gateways_left(devices, stored):
        if job["cancel"].is_set():
            break
        known = _remembered(stored)
        known[gateway_id] = dict(known.get(gateway_id, {}), ip=ip)
        try:
            outcome = lan_scan.scan([ip], devices, known, cancel=job["cancel"], only=[gateway_id])
        except Exception as e:
            log.warning("Gateway check after a check failed: %s", type(e).__name__)
            break
        # Merged like a check of that gateway: a failure isn't saved.
        if not _save_lan_outcome(job, outcome, device_id=gateway_id):
            break
        also.append({"device_id": gateway_id, "result": outcome["results"].get(gateway_id)})
    return also


@blueprint.get("/api/lan")
def lan_state():
    session, session_key = common.lan_session()
    if not session:
        return jsonify({"error": "not_logged_in"}), 401
    with state.devices_cache_lock:
        caches.load_persisted_cache()  # also drops a stored LAN file when DEVICE_CACHE=off
    current = {d.get("id"): d for d in (caches.session_devices(session) or [])}
    with state.lan_lock:
        body = caches.lan_body_for(session_key) or caches.empty_lan_body()
        job = state.lan_job if state.lan_job and state.lan_job["session_key"] == session_key else None
        evidence = body.get("key_evidence") or {}
        results = {dev_id: dict(result, key_current=lan_key_current(result, evidence.get(dev_id), current))
                   for dev_id, result in (body.get("results") or {}).items()}
        return common.devices_response({
            "results": results,
            "summary": body.get("summary"),
            "changes": body.get("changes"),
            "changes_at": body.get("changes_at"),
            "targets": body.get("targets") or settings.LAN_SUBNET,
            "job": job_view(job),
        }, session)


def _bad_targets(message):
    return jsonify({"error": "bad_targets", "message": message}), 400


@blueprint.post("/api/lan/scan")
def lan_scan_start():
    data = common.json_object()
    with state.account_lock:
        session, session_key, error = common.scan_account(data)
        if error:
            return error

    # Keys come from the device list already loaded: a scan never calls Tuya.
    devices = caches.session_devices(session)
    if not devices:
        return jsonify({"error": "no_devices"}), 409
    with state.lan_lock:
        stored = (caches.lan_body_for(session_key) or caches.empty_lan_body()).get("results") or {}
    remembered = _remembered(stored)

    device_id = str(data.get("device_id") or "").strip()
    if device_id:
        device = next((d for d in devices if d.get("id") == device_id), None)
        if device is None:
            return jsonify({"error": "unknown_device"}), 404
        # A sub-device is checked through its gateway. A device with no key of
        # its own can't be checked, unless it is a gateway whose key Tuya lists
        # on its sub-devices. Bluetooth-only devices have none at all.
        refusal = lan_scan.check_refusal(devices, device_id, remembered)
        if refusal:
            return jsonify({"error": refusal}), 400
        text = str(data.get("ip") or "").strip() or remembered.get(device_id, {}).get("ip", "")
        try:
            targets = lan_scan.parse_targets(text)
        except lan_scan.TargetError as e:
            return _bad_targets(str(e))
        if len(targets) != 1:
            return _bad_targets("Enter one IP address.")
        # What the other devices answered to before goes along too: it tells
        # which sub-device keys other gateways already took.
        known = dict(remembered)
        known[device_id] = dict(remembered.get(device_id, {}), ip=targets[0])
        # The whole list goes along, so a gateway is known as one, but only this
        # device (and its sub-devices) is looked for. An IP typed for one device
        # is wanted, so it is never taken for the router.
        kind, text, only, routers = "device", targets[0], [device_id], None
    else:
        text = str(data.get("targets") or "").strip()
        try:
            targets = lan_scan.parse_targets(text)
        except lan_scan.TargetError as e:
            return _bad_targets(str(e))
        known, kind, only = remembered, "scan", None
        routers = lan_scan.likely_routers(text)

    try:
        lan_scan.require_scanner()
    except lan_scan.ScannerUnavailable as e:
        log.warning("LAN scan unavailable: %s", e)
        return jsonify({"error": "scanner_unavailable"}), 503

    job = {
        "id": base64.urlsafe_b64encode(os.urandom(9)).decode(),
        "kind": kind,
        "state": "running",
        "device_id": device_id or None,
        "targets": text,
        "started_at": time.time(),
        "finished_at": None,
        "progress": {},
        "summary": None,
        "result": None,
        "error": None,
        "session_key": session_key,
        "history_epoch": history.history_epoch(session),
        "key_digests": {d.get("id"): _key_digest(d.get("local_key")) for d in devices},
        "device_links": {d.get("id"): _device_link(d) for d in devices},
        "device_uuids": {d.get("id"): d.get("uuid") for d in devices},
        "cancel": threading.Event(),
    }
    with state.account_lock:
        current, current_key = common.lan_session()
        if not current:
            return jsonify({"error": "not_logged_in"}), 401
        if current_key != session_key:
            return jsonify({"error": "account_changed"}), 409
        with state.lan_lock:
            if state.lan_read_lock.locked():
                return jsonify({"error": "read_running"}), 409
            if state.lan_job is not None and state.lan_job["state"] == "running":
                return jsonify({"error": "scan_running"}), 409
            state.lan_job = job
            view = job_view(job)
    # Its own thread, so a scan doesn't hold one of waitress's request threads.
    thread = threading.Thread(
        target=_run_lan_job, args=(job, targets, devices, known, only, routers),
        name="lan-scan", daemon=True,
    )
    try:
        thread.start()
    except RuntimeError:   # no thread to be had: don't leave the job "running"
        log.warning("LAN scan could not start a thread")
        with state.lan_lock:
            job.update(state="failed", error="scan_failed", finished_at=time.time())
        return jsonify({"error": "scan_failed"}), 503
    return common.devices_response({"job": view}, session), 202


@blueprint.post("/api/lan/read")
def lan_read():
    data = common.json_object()
    device_id = str(data.get("device_id") or "").strip()
    with state.account_lock:
        session, session_key, error = common.scan_account(data)
        if error:
            return error
        generation = state.account_generation
        devices = caches.session_devices(session)
        if not devices:
            return jsonify({"error": "no_devices"}), 409
        with state.lan_lock:
            results = (caches.lan_body_for(session_key) or caches.empty_lan_body())["results"]
            try:
                context = device_values.connection(devices, results, device_id)
            except device_values.ReadUnavailable as e:
                code = str(e)
                return jsonify({"error": code}), 404 if code == "unknown_device" else 400
            if (state.lan_job and state.lan_job["state"] == "running"):
                return jsonify({"error": "scan_running"}), 409
            if not state.lan_read_lock.acquire(blocking=False):
                return jsonify({"error": "read_running"}), 409
    try:
        try:
            result = device_values.read(context)
        except lan_scan.ScannerUnavailable:
            return jsonify({"error": "scanner_unavailable"}), 503
        except Exception:
            return jsonify({"error": "read_failed"}), 502
        with state.account_lock:
            current, current_key = common.lan_session()
            if not current or current_key != session_key or generation != state.account_generation:
                return jsonify({"error": "account_changed"}), 409
            current_devices = caches.session_devices(current) or []
            with state.lan_lock:
                results = (caches.lan_body_for(session_key) or caches.empty_lan_body())["results"]
                try:
                    latest = device_values.connection(current_devices, results, device_id)
                except device_values.ReadUnavailable:
                    latest = None
                if latest != context:
                    return jsonify({"error": "device_changed"}), 409
            return common.devices_response(dict(result, device_id=device_id), current)
    finally:
        state.lan_read_lock.release()


@blueprint.get("/api/lan/scan")
def lan_scan_progress():
    session, session_key = common.lan_session()
    if not session:
        return jsonify({"error": "not_logged_in"}), 401
    with state.lan_lock:
        job = state.lan_job if state.lan_job and state.lan_job["session_key"] == session_key else None
        return common.devices_response({"job": job_view(job)}, session)


@blueprint.delete("/api/lan/scan")
def lan_scan_cancel():
    data = common.json_object()
    with state.account_lock:
        session, session_key, error = common.scan_account(data)
        if error:
            return error
        with state.lan_lock:
            if state.lan_job and state.lan_job["session_key"] == session_key and state.lan_job["state"] == "running":
                state.lan_job["cancel"].set()
        return common.devices_response({"ok": True}, session)
