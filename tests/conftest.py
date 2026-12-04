import sys
from pathlib import Path

import pytest

import ui_gallery


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _starts_the_run(config):
    """The process that started pytest, not one of the workers pytest -n starts."""
    return not hasattr(config, "workerinput")


def pytest_configure(config):
    if _starts_the_run(config):
        ui_gallery.start_run()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """Stash each phase's result on the item so fixtures can see the outcome.

    tests/test_ui.py uses it to label its screenshots pass or fail.
    """
    report = yield
    setattr(item, f"rep_{report.when}", report)
    return report


def pytest_sessionfinish(session):
    """Index the UI screenshots every process took, once all of them are done."""
    if not (_starts_the_run(session.config) and ui_gallery.ENABLED):
        return
    index = ui_gallery.build_index()
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if index and reporter:
        reporter.write_line(f"UI screenshots: {index}")
