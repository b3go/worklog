"""The I/O rule of CONTRIBUTING.md, enforced: only ``system``, ``cli`` and
``layout_commands`` touch the disk, run processes or ask the OS; every other
module takes readers, runners and probes as parameters."""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "worklog"
WIRING = {"system.py", "cli.py", "layout_commands.py"}
BANNED_IMPORTS = {"os", "subprocess", "shutil", "tempfile", "tarfile", "socket", "keyring"}
BANNED_CALLS = {
    "read_text",
    "read_bytes",
    "write_text",
    "write_bytes",
    "open",
    "glob",
    "rglob",
    "iterdir",
    "exists",
    "is_dir",
    "is_file",
    "is_symlink",
    "mkdir",
    "unlink",
    "rmdir",
    "rename",
    "readlink",
    "symlink_to",
    "touch",
    "chmod",
    "stat",
    "home",
    "cwd",
    "expanduser",
    "resolve",
}
LOGIC_MODULES = sorted(
    p for p in PACKAGE.rglob("*.py") if p.name not in WIRING or p.parent != PACKAGE
)


# Objects the logic modules receive as parameters; calling them is the point.
INJECTED = {"probe", "ops"}


def _banned_import(node: ast.AST) -> str:
    if isinstance(node, ast.Import):
        names = [a.name for a in node.names]
        return next((f"import {n}" for n in names if n.split(".")[0] in BANNED_IMPORTS), "")
    if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in BANNED_IMPORTS:
        return f"from {node.module} import {', '.join(a.name for a in node.names)}"
    return ""


def _banned_call(node: ast.AST) -> str:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return ""
    receiver = node.func.value
    if node.func.attr not in BANNED_CALLS or getattr(receiver, "id", "") in INJECTED:
        return ""
    return f"line {node.lineno}: .{node.func.attr}()"


def _violations(path: Path) -> list[str]:
    nodes = ast.walk(ast.parse(path.read_text(encoding="utf-8")))
    return [found for node in nodes if (found := _banned_import(node) or _banned_call(node))]


def test_the_package_has_logic_modules_to_check():
    assert {p.name for p in LOGIC_MODULES} >= {"items.py", "layout.py", "inventory.py"}
    assert not WIRING & {p.name for p in LOGIC_MODULES if p.parent == PACKAGE}


@pytest.mark.parametrize("path", LOGIC_MODULES, ids=lambda p: p.relative_to(PACKAGE).as_posix())
def test_logic_modules_do_no_disk_process_or_os_io(path):
    assert _violations(path) == []


def test_the_checker_finds_the_calls_and_imports_it_bans(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text(
        "import os\nfrom subprocess import run\nPath('x').read_text()\nprobe.exists(p)\n"
    )
    assert _violations(bad) == [
        "import os",
        "from subprocess import run",
        "line 3: .read_text()",
    ]
