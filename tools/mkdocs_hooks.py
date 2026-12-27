"""Turns docs/ into the website without changing its pages, because people also read them on GitHub.

MkDocs runs this for every build (hooks: in mkdocs.yml). It adds the app's icon and changelog, gives each page a title and a
description for search engines, makes the screenshots follow the site's own light and dark switch and puts them beside the text
or in a row, and points links to files outside docs/ at GitHub. Whatever it can't do is a warning, which stops a build with
--strict.
"""

import re
import struct
from pathlib import Path

from mkdocs.plugins import get_plugin_logger
from mkdocs.structure.files import File

ROOT = Path(__file__).resolve().parents[1]
ICON = ROOT / "tuya_local_key" / "icon.png"
CHANGELOG = ROOT / "tuya_local_key" / "CHANGELOG.md"

# The title and the description that search engines and shared links show. GitHub shows front matter as a table, so they're here.
PAGES = {
    "installation.md": (
        "Install on Home Assistant or Docker",
        "Install Tuya Local Key as a Home Assistant app, with Docker or Docker Compose, or from source with Python 3.10 or newer."),
    "usage.md": (
        "Get your local keys with a QR-code login",
        "Where to find your Smart Life user code, how to log in with the QR code, and how to copy the settings for tuya-local, localtuya and tinytuya."),
    "cli.md": (
        "Local keys on the command line",
        "Log in with a QR code in your terminal, and list your Tuya devices with their local keys as text, JSON or CSV."),
    "network-scanning.md": (
        "Find local IPs and protocol versions",
        "Scan your network for the local IP address and protocol version of each Tuya device, also across VLANs, and fix connections that fail."),
    "caching-and-changes.md": (
        "Changed keys and change history",
        "How the app saves your device list, shows changed keys, IP addresses and protocol versions, and keeps an encrypted change history."),
    "configuration.md": (
        "Environment variables and security",
        "Every environment variable of Tuya Local Key with its default, and how to protect the web UI with a username and password."),
    "troubleshooting.md": (
        "Login, key and connection problems",
        "What to do when the QR code will not scan, the login expires, a local key is missing or a device stops answering."),
    "screenshots.md": (
        "Screenshots in light and dark",
        "Tuya Local Key in pictures: login, device list, network scan, setup values, current values and change history."),
    "changelog.md": (
        "What's new in each version",
        "What changed in each version of Tuya Local Key, from the newest to the first."),
    "frontend-structure.md": (
        "Frontend structure",
        "For contributors: how the templates, stylesheets and JavaScript modules of the web UI fit together, and how to test them."),
}

GALLERY = "screenshots.md"      # shows every picture whole, one below the other
# Pictures that are empty in large parts. A guide shows only this part of them: its left, top, width and height.
PARTS = {"login": (451, 96, 538, 491), "qr-login": (451, 96, 538, 766), "filter": (0, 0, 1440, 690)}

PICTURE = re.compile(r"<picture>.*?</picture>", re.S)
PICTURES = re.compile(r"(?:^<picture>.*?</picture>\n?)+", re.S | re.M)       # one, or several without an empty line between them
HEADING = re.compile(r"^(```|~~~).*?^\1|^(#+ [^\n]*\n)", re.S | re.M)       # the second group, because code can have lines with # too
OUTSIDE = re.compile(r"\]\(\.\./([^)#]+)")
COMPARE = re.compile(r"(?<=: )(https://github\.com/\S+/compare/(\S+))$", re.M)

log = get_plugin_logger("mkdocs_hooks")


def on_files(files, config):
    """Add the two files that the app keeps elsewhere."""
    files.append(File.generated(config, "images/icon.png", abs_src_path=str(ICON)))

    text = CHANGELOG.read_text(encoding="utf-8").replace("# Changelog", "# What's new", 1)
    text = re.sub(r"^## (\d[\d.]*)$", r"## \1 { #v\1 }", text, flags=re.M)     # /changelog/#v4.4, not #44
    text = COMPARE.sub(r"[\2](\1)", text)       # GitHub makes a link of a bare address by itself
    changelog = File.generated(config, "changelog.md", content=text)
    changelog.edit_uri = "../tuya_local_key/CHANGELOG.md"
    files.append(changelog)
    return files


def on_page_markdown(markdown, page, config, files):
    name = page.file.src_uri
    if name in PAGES:
        page.meta["title"], page.meta["description"] = PAGES[name]
    elif not page.meta.get("description"):
        log.warning(f"'{name}' has no title and description for search engines. Add them to PAGES in tools/mkdocs_hooks.py.")

    for block in reversed(list(PICTURES.finditer(markdown))):       # the last one first, so that the places of the others stay right
        start, end = block.span()
        figures, beside = as_figures(PICTURE.findall(block[0]), page, files)
        if beside:      # the text of its section flows around it, so it has to come before that
            headings = [heading for heading in HEADING.finditer(markdown) if heading[2]]
            top = max((heading.end() for heading in headings if heading.end() <= start), default=0)
            bottom = min((heading.start() for heading in headings if heading.start() >= end), default=len(markdown))
            text = markdown[top:start] + markdown[end:bottom]
            start, end, figures = top, bottom, f'<div class="with-picture" markdown>\n\n{figures}\n\n{text.strip()}\n\n</div>\n'
        markdown = f"{markdown[:start]}\n{figures}\n{markdown[end:]}"
    if re.search(r"<(picture|source|img)\b|!\[[^]]*\]\(\.\./", markdown):
        log.warning(f"'{name}' has a picture in HTML or from outside docs/, which would be missing on the site.")

    def on_github(match):
        if not (ROOT / match[1]).exists():
            log.warning(f"'{name}' links to '../{match[1]}', which doesn't exist.")
        return f"]({config.repo_url}/blob/main/{match[1]}"
    return OUTSIDE.sub(on_github, markdown)


def as_figures(pictures, page, files):
    """One or several <picture> with a light and a dark source as Markdown, and whether it goes beside the text.

    MkDocs corrects and checks the paths of pictures in Markdown, and the theme shows the one that fits the switch in the header.
    """
    figures, tallest, beside = [], 0, False
    for html in pictures:
        alt = re.search(r'\balt="([^"]*)"', html)
        sources = {scheme: re.search(rf'prefers-color-scheme: {scheme}\)" srcset="([^"]+)"', html) for scheme in ("light", "dark")}
        if not alt or not all(sources.values()):
            log.warning(f"'{page.file.src_uri}' has a <picture> without a text or without a light and a dark source.")
            return "\n".join(pictures), False
        file = files.get_file_from_path(sources["light"][1])
        # Without a file, MkDocs says so. With its size, the page doesn't jump while the picture loads.
        width, height = struct.unpack(">II", file.content_bytes[16:24]) if file else (0, 0)
        gallery = page.file.src_uri == GALLERY
        part = None if gallery else PARTS.get(Path(sources["light"][1]).stem.removesuffix("-light"))
        narrow = (part[2] if part else width) < 600
        beside = narrow and not gallery and len(pictures) == 1
        tallest = max(tallest, height)
        kind = ("panel" if narrow else "window") + " beside" * beside + " part" * bool(part)
        style = f"width: {width}px" if narrow and gallery else ""
        if part:        # it's enlarged until the part fills the frame, and what sticks out on each side is cut off
            left, top, wide, high = part
            style = f"--zoom: {width / wide:.2%}; --cut: {-top / wide:.2%} 0 {(top + high - height) / wide:.2%} {-left / wide:.2%}"
        both = "\n".join(f"![{alt[1]}]({source[1]}#only-{scheme}){{ width={width} height={height} loading=lazy }}" for scheme, source in sources.items())
        figures.append(f'<figure class="{kind}" style="{style}" markdown>\n\n{both}\n\n</figure>')
    if len(figures) == 1:
        return figures[0], beside
    return f'<div class="panels" style="--tallest: 440 / {tallest}" markdown>\n' + "\n".join(figures) + "\n</div>", False
