"""LabMon's version: the VERSION file, and the commit when the release has a REVISION file."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def version():
    try:
        return (ROOT / "VERSION").read_text().strip()
    except OSError:
        return "unknown"


def revision():
    try:
        return (ROOT / "REVISION").read_text().strip() or None
    except OSError:
        return None


def describe():
    """"0.4.0 (38d3766)" for a deployed release, "0.4.0" for a working copy."""
    return version() + (f" ({revision()})" if revision() else "")
