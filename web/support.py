"""Support reports (see support_report): one device's details and scan results, to attach to an issue."""

import copy
import logging

from flask import Blueprint, jsonify, request

import support_report
from web import caches, common, lan, state

blueprint = Blueprint("support", __name__)
log = logging.getLogger("app")   # Flask's app.logger


@blueprint.post("/api/support-report")
def download_support_report():
    if request.content_length is not None and request.content_length > 4096:
        return jsonify({"error": "request_too_large"}), 413
    data = common.json_object()
    device_id = data.get("device_id")
    if not isinstance(device_id, str) or not device_id or len(device_id) > 256:
        return jsonify({"error": "invalid_device"}), 400
    with state.account_lock:
        session, session_key, error = common.scan_account(data)
        if error:
            return error
        generation = state.account_generation
        with state.devices_cache_lock:
            cache = caches.devices_cache_for_session(session)
            if not cache:
                return jsonify({"error": "no_devices"}), 409
            devices = copy.deepcopy([d for d in cache["body"].get("devices", []) if isinstance(d, dict)])
            snapshot_at = cache.get("cached_at")
        current = {device.get("id"): device for device in devices}
        if device_id not in current:
            return jsonify({"error": "unknown_device"}), 404
        with state.lan_lock:
            stored = caches.lan_body_for(session_key) or caches.empty_lan_body()
            evidence = stored.get("key_evidence") or {}
            results = {dev_id: dict(copy.deepcopy(result),
                                   key_current=lan.lan_key_current(result, evidence.get(dev_id), current))
                       for dev_id, result in (stored.get("results") or {}).items()}
            job = (copy.deepcopy(lan.job_view(state.lan_job))
                   if state.lan_job and state.lan_job["session_key"] == session_key else None)
    try:
        report = support_report.build(devices, results, device_id, snapshot_at, job=job, session=session)
    except Exception as error:
        log.warning("Support report unavailable: %s", type(error).__name__)
        return jsonify({"error": "report_unavailable"}), 502
    with state.account_lock:
        current_session, current_key = common.lan_session()
        if not current_session or current_key != session_key or generation != state.account_generation:
            return jsonify({"error": "account_changed"}), 409
        return common.devices_response({"report": report}, current_session)
