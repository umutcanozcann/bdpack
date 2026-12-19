"""Is there a newer bdpack release on GitHub?

One HTTPS request to the public GitHub API (releases/latest of the bdpack
repository); nothing about the user, the computer or any job is sent — only the
program name and version in the User-Agent, which GitHub requires. Nothing is
downloaded or installed: the user is told and can open the release page.
"""
from __future__ import annotations

import json
import re
import urllib.request

REPO = "umutcanozcann/bdpack"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES = f"https://github.com/{REPO}/releases"


def parse_version(s: str) -> tuple[int, ...]:
    """'v0.3.3' → (0, 3, 3); anything after the numbers is ignored."""
    m = re.match(r"\s*v?(\d+(?:\.\d+)*)", s or "")
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def is_newer(tag: str, current: str) -> bool:
    a, b = parse_version(tag), parse_version(current)
    if not a or not b:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def latest(timeout: float = 6.0, opener=None) -> dict:
    """The latest published release: tag, version, page url, notes and assets
    (name → download url). Raises OSError / ValueError when GitHub cannot be
    reached or answers something unexpected."""
    from . import __version__
    req = urllib.request.Request(API, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"bdpack/{__version__}",
    })
    open_ = opener or urllib.request.urlopen
    with open_(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    if not isinstance(data, dict) or not data.get("tag_name"):
        raise ValueError("unexpected answer from GitHub")
    return {
        "tag": data["tag_name"],
        "version": ".".join(map(str, parse_version(data["tag_name"]))),
        "url": data.get("html_url") or RELEASES,
        "notes": data.get("body") or "",
        "published": data.get("published_at") or "",
        "assets": {a.get("name", ""): a.get("browser_download_url", "")
                   for a in data.get("assets", []) if isinstance(a, dict)},
    }


def installer_url(info: dict, edition: str) -> str:
    """Download link of this edition's installer in the release (else the page)."""
    prefix = "bdpack-rescue-" if edition == "rescue" else "bdpack-"
    for name, url in info.get("assets", {}).items():
        if name.startswith(prefix) and name.endswith("-setup.exe") and (
                edition == "rescue" or not name.startswith("bdpack-rescue-")):
            return url
    return info.get("url") or RELEASES
