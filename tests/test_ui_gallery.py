"""The screenshot gallery that tests/test_ui.py fills, when several processes run the tests."""

import json
import os

import pytest

import ui_gallery


@pytest.fixture()
def shots(tmp_path, monkeypatch):
    monkeypatch.setattr(ui_gallery, "SHOTS_DIR", tmp_path)
    monkeypatch.delenv(ui_gallery.RUN_VARIABLE, raising=False)
    return tmp_path


def _taken(folder, name):
    (folder / name).write_bytes(b"png")
    return name


def test_the_index_joins_every_process_in_collection_order_and_drops_earlier_runs(shots, monkeypatch):
    earlier = _taken(shots, "0007-pass-test_from_an_earlier_run.png")
    long_ago = 1_600_000_000
    os.utime(shots / earlier, (long_ago, long_ago))
    ui_gallery.start_run()

    for worker, taken in (("gw1", [(2, "fail"), (0, "pass")]), ("gw0", [(1, "pass")])):
        monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
        ui_gallery.save_manifest([{"name": f"test_{order}", "status": status, "order": order,
                                   "file": _taken(shots, f"{order + 1:04d}-{status}-test_{order}.png")}
                                  for order, status in taken])
    extra = _taken(shots, "change-history-390-dark.png")   # a test's own screenshot

    index = ui_gallery.build_index()

    page = index.read_text(encoding="utf-8")
    assert [page.index(f">test_{order}<") for order in range(3)] == sorted(
        page.index(f">test_{order}<") for order in range(3)), "in collection order"
    assert "3 test(s) · 2 passed · 1 failed" in page
    assert sorted(path.name for path in shots.iterdir()) == sorted([
        "0001-pass-test_0.png", "0002-pass-test_1.png", "0003-fail-test_2.png", extra, "index.html"])


def test_a_run_without_ui_tests_leaves_the_last_gallery(shots):
    last = _taken(shots, "0001-pass-test_last_time.png")
    (shots / "index.html").write_text("last gallery")
    ui_gallery.start_run()

    assert ui_gallery.build_index() is None
    assert (shots / last).exists() and (shots / "index.html").read_text() == "last gallery"


def test_only_this_runs_manifests_are_indexed(shots):
    ui_gallery.start_run()
    (shots / "shots-1-gw0-deadbeef.json").write_text(json.dumps([
        {"name": "test_interrupted", "status": "pass", "order": 0, "file": "0001-pass-test_interrupted.png"}]))

    assert ui_gallery.build_index() is None, "a manifest from another run is not this run's"
