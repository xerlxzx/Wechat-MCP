#!/usr/bin/env python3
"""Build the sdist and the wheel and fail when one holds a file that git does not track; run with uv run python."""
import argparse
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile

GENERATED = {"PKG-INFO"}


def tracked_files(root):
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True, text=True).stdout
    return {name for name in out.split("\0") if name}


def one(folder, pattern):
    archives = sorted(Path(folder).glob(pattern))
    if len(archives) != 1:
        raise SystemExit(f"Expected one {pattern} archive, found {len(archives)}")
    return archives[0]


def sdist_members(path):
    """Return the files of an sdist without its top folder, and the members that are not plain files or folders."""
    files, odd = set(), []
    with tarfile.open(path) as archive:
        for member in archive.getmembers():
            name = member.name.split("/", 1)[1] if "/" in member.name else member.name
            if member.isfile():
                files.add(name)
            elif not member.isdir():
                odd.append(name)
    return files, odd


def wheel_sources(path, forced):
    """Return each wheel file as the checkout path it was built from; the dist-info folder is generated."""
    names = set()
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if name.endswith("/") or name.split("/", 1)[0].endswith(".dist-info"):
                continue
            names.add(forced.get(name, f"src/{name}"))
    return names


def build(root):
    with tempfile.TemporaryDirectory() as out:
        subprocess.run(["uv", "build", "--sdist", "--wheel", "--out-dir", out], cwd=root, check=True)
        project = tomllib.loads((root / "pyproject.toml").read_text())
        include = project["tool"]["hatch"]["build"]["targets"].get("wheel", {}).get("force-include", {})
        forced = {target: source for source, target in include.items()}
        files, odd = sdist_members(one(out, "*.tar.gz"))
        return files, odd, wheel_sources(one(out, "*.whl"), forced)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    root = parser.parse_args().root
    tracked = tracked_files(root)
    sdist, odd, wheel = build(root)
    failed = False
    for label, extra in (("sdist", sorted(sdist - tracked - GENERATED)), ("wheel", sorted(wheel - tracked))):
        if extra:
            failed = True
            print(f"The {label} holds files that git does not track:", file=sys.stderr)
            for name in extra:
                print(f"  {name}", file=sys.stderr)
    if odd:
        failed = True
        print("The sdist holds members that are not plain files:", file=sys.stderr)
        for name in sorted(odd):
            print(f"  {name}", file=sys.stderr)
    if failed:
        return 1
    print("The sdist and the wheel hold only tracked files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
