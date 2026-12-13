"""Build src/wechat_bridge/send/confusables.txt from the Unicode confusables data (UTS #39).

Usage: python scripts/build_confusables.py path/to/confusables.txt

The input is https://www.unicode.org/Public/security/latest/confusables.txt, downloaded by hand. The output keeps
one line for each mapping whose source is not ASCII: the source code point, a semicolon and the code points of its
prototype, all in hex. ASCII sources (for example the digit 1, capital I and the letter m) are left out: the name
keys of send/names.py handle them with their own entries. The script prints the SHA-256 of the output; send/names.py
holds that value and refuses a file with another one.
"""
import hashlib
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "wechat_bridge" / "send" / "confusables.txt"
LINE = re.compile(r"^([0-9A-F]{4,6}) ;\t((?:[0-9A-F]{4,6} ?)+);\tMA\b")


def main(source: Path) -> int:
    text = source.read_text(encoding="utf-8-sig")
    version = re.search(r"^# Version: (\S+)", text, re.M).group(1)
    date = re.search(r"^# Date: (\d{4}-\d{2}-\d{2})", text, re.M).group(1)
    rows = []
    for line in text.splitlines():
        match = LINE.match(line)
        if match and int(match.group(1), 16) > 0x7F:
            rows.append(f"{match.group(1)};{match.group(2).strip()}")
    rows.sort(key=lambda row: int(row.split(";")[0], 16))
    header = (
        "# Look-alike characters and their prototypes, from the Unicode confusables data (UTS #39).\n"
        f"# Source: https://www.unicode.org/Public/security/latest/confusables.txt (version {version}, {date}).\n"
        "# Copyright (c) Unicode, Inc. Unicode License V3: third_party/licenses/unicode-license-v3.txt.\n"
        "# Built by scripts/build_confusables.py; do not edit by hand. Mappings with an ASCII source are left out.\n"
        "# Format: source code point; prototype code points (hex).\n")
    OUT.write_text(header + "\n".join(rows) + "\n", encoding="ascii")
    print(f"{len(rows)} mappings, version {version}, {OUT.stat().st_size} bytes")
    print(f"SHA-256 {hashlib.sha256(OUT.read_bytes()).hexdigest()}: put this value in _DATA_SHA256 of send/names.py")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
