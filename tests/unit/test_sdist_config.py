from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[2]


def sdist_table():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    return data["tool"]["hatch"]["build"]["targets"]["sdist"]


def test_sdist_uses_an_explicit_allowlist():
    only = sdist_table().get("only-include")
    assert only, "the sdist needs an explicit only-include list so untracked files stay out"
    for name in ("src", "tests", "LICENSE", "README.md", "THIRD_PARTY_NOTICES.md", "third_party", "pyproject.toml", "uv.lock"):
        assert name in only


def test_sdist_allowlist_names_exist():
    for name in sdist_table()["only-include"]:
        assert (ROOT / name).exists(), name


def test_sdist_does_not_ship_research_notes():
    assert "docs/research" in sdist_table().get("exclude", [])
