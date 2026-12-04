"""The UI tests' screenshot gallery: one screenshot per test, and an index.html over them.

A local convenience only: CI runners set CI, and skip the whole thing.

The tests can run in several processes at once (pytest -n). Each process that
runs UI tests saves its screenshots and lists them in a manifest of its own.
Nothing is deleted while tests run. The process that started the run builds
the index from every manifest once all tests are done, in collection order,
and only then removes the files of earlier runs. Some tests save extra
screenshots beside the gallery's, and those stay too.
"""

import html
import json
import os
import time
import uuid
from pathlib import Path
from urllib.parse import quote

SHOTS_DIR = Path(os.environ.get(
    "UI_SHOTS_DIR", Path(__file__).resolve().parents[1] / "test-results" / "ui"))
ENABLED = not os.environ.get("CI")
# When this run started, in nanoseconds. It names the run's manifests, and
# every worker process inherits it.
RUN_VARIABLE = "UI_SHOTS_RUN"
# A file's time can lag the clock by a timer tick. A whole run takes longer.
EARLIER_RUN_MARGIN_NS = 2_000_000_000

GALLERY_CSS = """
  :root { color-scheme: light dark; --bg:#f6f7f9; --card:#fff; --fg:#1c2530;
          --muted:#6b7684; --border:#e3e7ec; --ok:#1a9d51; --bad:#b03a3a; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#12161c; --card:#1b2129; --fg:#e6eaef; --muted:#9aa5b1;
            --border:#2b333d; --ok:#38c172; --bad:#e06666; }
  }
  * { box-sizing: border-box; }
  body { margin:0; padding:28px; background:var(--bg); color:var(--fg);
         font:15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
  h1 { font-size:19px; margin:0 0 4px; }
  .summary { color:var(--muted); font-size:13.5px; margin-bottom:22px; }
  .grid { display:grid; gap:18px; grid-template-columns:repeat(auto-fill, minmax(420px, 1fr)); }
  figure { margin:0; background:var(--card); border:1px solid var(--border); border-radius:12px;
           overflow:hidden; }
  figcaption { display:flex; align-items:center; gap:9px; padding:11px 13px;
               border-bottom:1px solid var(--border); font-size:13px; }
  .name { font-family:ui-monospace, SFMono-Regular, Menlo, monospace; overflow-wrap:anywhere; }
  .badge { flex:0 0 auto; font-size:11px; font-weight:700; letter-spacing:.04em;
           padding:2px 8px; border-radius:999px; text-transform:uppercase; }
  .pass { color:var(--ok); background:color-mix(in srgb, var(--ok) 14%, transparent); }
  .fail { color:var(--bad); background:color-mix(in srgb, var(--bad) 14%, transparent); }
  a.shot { display:block; }
  img { display:block; width:100%; height:auto; }
  figure.failed { border-color:var(--bad); }
"""


def start_run():
    """In the process that starts the run, before it starts any worker."""
    os.environ[RUN_VARIABLE] = str(time.time_ns())


def save_manifest(shots):
    """List one process's screenshots for build_index(). A process can run UI tests more than once."""
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    name = f"shots-{os.environ[RUN_VARIABLE]}-{worker}-{uuid.uuid4().hex[:8]}.json"
    (SHOTS_DIR / name).write_text(json.dumps(shots), encoding="utf-8")


def build_index():
    """Index this run's screenshots and remove earlier runs' files.

    Returns the index's path, or None when no UI test ran, which leaves the
    last gallery as it was.
    """
    run = os.environ.get(RUN_VARIABLE)
    manifests = sorted(SHOTS_DIR.glob(f"shots-{run}-*.json")) if run and SHOTS_DIR.is_dir() else []
    if not manifests:
        return None
    shots = sorted((shot for manifest in manifests
                    for shot in json.loads(manifest.read_text(encoding="utf-8"))),
                   key=lambda shot: shot["order"])
    earlier = int(run) - EARLIER_RUN_MARGIN_NS
    for path in SHOTS_DIR.iterdir():
        manifest = path.name.startswith("shots-") and path.suffix == ".json"
        # Stale shots are worse than none, and this run's manifests are read.
        if path.is_file() and (manifest or path.stat().st_mtime_ns < earlier):
            path.unlink()
    failed = [shot for shot in shots if shot["status"] == "fail"]
    cards = "\n".join(
        f'<figure class="{"failed" if shot["status"] == "fail" else ""}">'
        f'<figcaption><span class="badge {shot["status"]}">{shot["status"]}</span>'
        f'<span class="name">{html.escape(shot["name"])}</span></figcaption>'
        f'<a class="shot" href="{quote(shot["file"], safe="")}" target="_blank">'
        f'<img src="{quote(shot["file"], safe="")}" alt="{html.escape(shot["name"])}" loading="lazy"></a>'
        f"</figure>"
        for shot in shots
    )
    index = SHOTS_DIR / "index.html"
    index.write_text(
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<title>UI test screenshots</title>"
        f"<style>{GALLERY_CSS}</style></head><body>"
        f"<h1>UI test screenshots</h1>"
        f'<div class="summary">{len(shots)} test(s) · {len(shots) - len(failed)} passed · '
        f"{len(failed)} failed · newest run</div>"
        f'<div class="grid">{cards}</div></body></html>',
        encoding="utf-8",
    )
    return index
