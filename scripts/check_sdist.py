#!/usr/bin/env python3
"""Build the sdist and fail when it holds a file that git does not track; run with uv run python."""
import argparse
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

GENERATED = {"PKG-INFO"}


def tracked_files(root):
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True, text=True).stdout
    return {name for name in out.split("\0") if name}


def sdist_files(root):
    with tempfile.TemporaryDirectory() as out:
        subprocess.run(["uv", "build", "--sdist", "--out-dir", out], cwd=root, check=True)
        archives = sorted(Path(out).glob("*.tar.gz"))
        if len(archives) != 1:
            raise SystemExit(f"Expected one sdist, found {len(archives)}")
        with tarfile.open(archives[0]) as archive:
            return {member.name.split("/", 1)[1] for member in archive.getmembers() if member.isfile() and "/" in member.name}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    root = parser.parse_args().root
    extra = sorted(sdist_files(root) - tracked_files(root) - GENERATED)
    if extra:
        print("The sdist holds files that git does not track:", file=sys.stderr)
        for name in extra:
            print(f"  {name}", file=sys.stderr)
        return 1
    print("The sdist holds only tracked files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
