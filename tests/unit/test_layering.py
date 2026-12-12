"""Package layering and the core/ move stay as documented in docs/architecture.md."""
import ast
from pathlib import Path

import wechat_bridge

PACKAGE = Path(wechat_bridge.__file__).parent
FOUNDATION = {"core"}
# Packages a package may import at module level (docs/architecture.md, "Dependency direction").
ALLOWED = {
    "core": set(),
    "source": {"core"},
    "adapters": {"core", "source"},
    "attachments": {"core", "source", "adapters"},
    "search": {"core", "source", "adapters", "attachments"},
    "mcp": {"core", "source", "adapters", "attachments", "search", "environment"},
    "setup": {"core", "source"},
    "send": {"core", "source", "adapters"},
}
# Documented function-local exceptions: (importing module, imported package or module).
LOCAL_EXCEPTIONS = {
    ("adapters/wechat_4_1.py", "attachments"), ("mcp/server.py", "send"),
    ("send/recipient.py", "search"),
}
# Top-level modules: what each may import at module level, and what more it may import inside a function.
TOP_LEVEL = {
    "environment": ({"core", "source", "setup"}, set()),
    "macos_ax": (set(), set()),
    "offspace": ({"core"}, {"macos_ax"}),
    "legacy_archive": ({"core"}, set()),
    "proof": ({"core", "adapters", "attachments"}, set()),
    "ui_automation": ({"core"}, {"search", "send", "offspace", "ax_fetch"}),
    "ax_fetch": ({"core", "offspace"}, {"attachments", "search", "send", "mcp"}),
}
TOP_NAMES = {*TOP_LEVEL, "cli"}


def imports(path):
    """Yield (top-level target package or module, is_function_local) for each import in a file."""
    rel = path.relative_to(PACKAGE).parts[:-1]
    tree = ast.parse(path.read_text(encoding="utf-8"))
    local = {id(n) for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
             for n in ast.walk(f) if isinstance(n, (ast.Import, ast.ImportFrom))}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            base = list(rel[: len(rel) - (node.level - 1)]) if node.level > 1 else list(rel)
            parts = base + (node.module.split(".") if node.module else [])
            if not parts:  # `from . import x` / `from .. import x` at package root
                parts = [a.name for a in node.names][:1]
            yield parts[0], id(node) in local
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "wechat_bridge":
            yield (node.module.split(".") + [a.name for a in node.names])[1], id(node) in local
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "wechat_bridge" and "." in alias.name:
                    yield alias.name.split(".")[1], id(node) in local


def sources():
    for path in sorted(PACKAGE.rglob("*.py")):
        if path.parent != PACKAGE and path.name != "lldb_capture.py":
            yield path, path.relative_to(PACKAGE).parts[0], path.relative_to(PACKAGE).as_posix()


def test_module_level_imports_follow_the_documented_layering():
    violations = []
    for path, package, rel in sources():
        for target, is_local in imports(path):
            if is_local or target == package or target not in (*ALLOWED, *TOP_NAMES):
                continue
            if target not in ALLOWED[package]:
                violations.append(f"{rel} -> {target}")
    assert violations == []


def test_function_local_upward_imports_are_only_the_documented_exceptions():
    seen = set()
    for path, package, rel in sources():
        for target, is_local in imports(path):
            if is_local and target != package and target not in ALLOWED[package] and target in (*ALLOWED, *TOP_NAMES):
                seen.add((rel, target))
    assert seen <= LOCAL_EXCEPTIONS, sorted(seen - LOCAL_EXCEPTIONS)


def top_level_modules():
    for name in sorted(TOP_LEVEL):
        yield name, PACKAGE / f"{name}.py"


def test_top_level_modules_follow_their_import_rules():
    violations = []
    for name, path in top_level_modules():
        module_level, function_local = TOP_LEVEL[name]
        for target, is_local in imports(path):
            if target == name or target in module_level or (is_local and target in function_local):
                continue
            violations.append(f"{name}.py -> {target}{' (function-local)' if is_local else ''}")
    assert violations == []


def test_top_level_module_table_lists_every_top_level_module():
    assert {p.stem for p in PACKAGE.glob("*.py")} - {"__init__"} == TOP_NAMES


def test_packages_import_no_top_level_module_except_environment():
    violations = []
    for path, package, rel in sources():
        for target, _ in imports(path):
            if target in TOP_NAMES and not (target == "environment" and package == "mcp"):
                violations.append(f"{rel} -> {target}")
    assert violations == []


def test_top_level_modules_have_no_import_cycle():
    graph = {name: {t for t, _ in imports(path) if t in TOP_LEVEL and t != name} for name, path in top_level_modules()}
    visiting, done = [], set()

    def visit(node):
        assert node not in visiting, f"import cycle: {' -> '.join([*visiting, node])}"
        if node in done:
            return
        visiting.append(node)
        for nxt in sorted(graph[node]):
            visit(nxt)
        visiting.pop()
        done.add(node)

    for node in graph:
        visit(node)


def test_foundation_imports_nothing_above_it():
    for path in (PACKAGE / "core").glob("*.py"):
        assert not {t for t, _ in imports(path)} - FOUNDATION - {path.parent.name}, path.name


def test_foundation_modules_live_only_under_core():
    names = {"config", "errors", "limits", "serialize", "validate", "clock"}
    assert {p.stem for p in PACKAGE.glob("*.py")} & names == set()
    assert {p.stem for p in (PACKAGE / "core").glob("*.py")} >= names | {"__init__"}


def test_lldb_capture_stays_standard_library_only():
    tree = ast.parse((PACKAGE / "setup/lldb_capture.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] != "wechat_bridge"
        elif isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] != "wechat_bridge" for a in node.names)
