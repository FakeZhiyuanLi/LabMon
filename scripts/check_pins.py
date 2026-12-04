#!/usr/bin/env python3
"""Check the collector's pinned packages against the advisories PyPI publishes.

For maintainers, before a release and after changing agent/glances-requirements.in::

    python3 scripts/check_pins.py

It asks pypi.org about every pin in agent/glances-requirements.txt and lists
the ones with a known vulnerability or a yanked release. Pins that apply only
to Python 3.9 are reported separately: no fixed Glances exists for it, which is
why prepare_node.py prefers a newer interpreter and warns when there is none.
Exit status 1 means a pin for Python 3.10 or newer needs a new version.
Standard library only; the only script in LabMon that contacts pypi.org.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request

REQUIREMENTS = Path(__file__).resolve().parents[1] / "agent" / "glances-requirements.txt"
PIN = re.compile(r"^([A-Za-z0-9_.-]+)==([A-Za-z0-9_.!+-]+)\s*(?:;\s*(.*?))?\s*\\?$")
OLD_PYTHON_ONLY = re.compile(r"python_full_version\s*<\s*'3\.10'")


def pins(text):
    """[(name, version, marker)] for every requirement line (hash lines are skipped)."""
    found = []
    for line in text.splitlines():
        match = PIN.match(line.strip())
        if match:
            found.append((match[1], match[2], match[3] or ""))
    return found


def advisories(name, version, opener=urllib.request.urlopen):
    """(sorted advisory ids, yanked) for one release, from PyPI's JSON API."""
    with opener(f"https://pypi.org/pypi/{name}/{version}/json", timeout=20) as response:
        document = json.load(response)
    ids = sorted({(entry.get("aliases") or [entry.get("id")])[0] for entry in document.get("vulnerabilities") or []})
    return ids, any(file.get("yanked") for file in document.get("urls") or [])


def main(argv=None):
    path = Path(argv[0]) if argv else REQUIREMENTS
    current, old, failed = [], [], []
    found = pins(path.read_text())
    for name, version, marker in found:
        try:
            ids, yanked = advisories(name, version)
        except (OSError, ValueError, urllib.error.URLError) as error:
            failed.append(f"{name}=={version}: {type(error).__name__}")
            continue
        if ids or yanked:
            line = f"{name}=={version}" + (f" ({marker})" if marker else "") + ": " + (", ".join(ids) or "yanked")
            (old if OLD_PYTHON_ONLY.search(marker) else current).append(line)
    print(f"Checked {len(found) - len(failed)} of {len(found)} pins in {path.name}.")
    if old:
        print("\nPython 3.9 only (no fixed release supports it; prepare_node.py warns):")
        print("\n".join("  " + line for line in old))
    if failed:
        print("\nCould not check:")
        print("\n".join("  " + line for line in failed))
    if current:
        print("\nNeed a new version:")
        print("\n".join("  " + line for line in current))
        return 1
    if failed:
        return 2
    print("\nNo known advisories for Python 3.10 and newer.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
