"""Installed WeChat release: the supported build table and the Info.plist reader."""
from pathlib import Path
import plistlib
from xml.parsers.expat import ExpatError

from ..core.errors import BridgeError

# 270135 (auto-update, 14 Oct 2026) was accepted on evidence that every required
# table and column is identical to 270102. 4.2.0 build 270348 is accepted
# provisionally: its required schemas match after 4.2.0 wrote to them, but
# original images, files and setup are unverified; see docs/compatibility.md.
# Each build is bound to its exact version string, and a mixed pair is rejected.
SUPPORTED_RELEASES = {"270102": "4.1.15", "270135": "4.1.15", "270348": "4.2.0"}
INFO_PLIST = Path("/Applications/WeChat.app/Contents/Info.plist")


def read_installed_release(path: Path):
    """Return (build, version) from an app's Info.plist; either may be a non-string value or None.

    Raises source_version_unavailable when the file cannot be read, is not a
    well-formed plist, or its root is not a dictionary.
    """
    try:
        with Path(path).open("rb") as stream:
            info = plistlib.load(stream)
    # InvalidFileException is a ValueError; a malformed XML value also raises ValueError.
    except (OSError, ValueError, ExpatError):
        raise BridgeError("source_version_unavailable") from None
    if not isinstance(info, dict):
        raise BridgeError("source_version_unavailable")
    return info.get("CFBundleVersion"), info.get("CFBundleShortVersionString")
