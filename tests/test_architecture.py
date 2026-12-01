"""The I/O rule of CONTRIBUTING.md, enforced in three tiers:

- ``system`` does the real disk, git and process work; ``env`` and ``cli``
  are the composition roots that pick the real environment, ``PATH`` lookups
  and defaults. They may do anything.
- The command modules wire a command's logic to its I/O: they may read,
  write and list files directly, but import no OS, process or archive
  module; processes and git go through ``system``.
- Every other module is logic: it takes readers, runners and probes as
  parameters and touches neither the disk nor the OS."""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "worklog"
ROOTS = {"system.py", "env.py", "cli.py"}
COMMAND_MODULES = {
    "item_cmds.py",
    "check_cmds.py",
    "hook_cmds.py",
    "setup_cmds.py",
    "layout_commands.py",
}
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


def _top_level(names: set[str]) -> list[Path]:
    return sorted(PACKAGE / name for name in names)


LOGIC_MODULES = sorted(
    p for p in PACKAGE.rglob("*.py") if p.parent != PACKAGE or p.name not in ROOTS | COMMAND_MODULES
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


def _nodes(path: Path) -> list[ast.AST]:
    return list(ast.walk(ast.parse(path.read_text(encoding="utf-8"))))


def _violations(path: Path) -> list[str]:
    return [found for node in _nodes(path) if (found := _banned_import(node) or _banned_call(node))]


def _import_violations(path: Path) -> list[str]:
    return [found for node in _nodes(path) if (found := _banned_import(node))]


def test_every_named_module_exists_and_the_logic_modules_are_the_rest():
    present = {p.name for p in PACKAGE.glob("*.py")}
    assert present >= ROOTS | COMMAND_MODULES
    assert {p.name for p in LOGIC_MODULES} >= {"items.py", "layout.py", "inventory.py"}
    assert not (ROOTS | COMMAND_MODULES) & {p.name for p in LOGIC_MODULES if p.parent == PACKAGE}


@pytest.mark.parametrize("path", LOGIC_MODULES, ids=lambda p: p.relative_to(PACKAGE).as_posix())
def test_logic_modules_do_no_disk_process_or_os_io(path):
    assert _violations(path) == []


@pytest.mark.parametrize("path", _top_level(COMMAND_MODULES), ids=lambda p: p.name)
def test_command_modules_leave_processes_and_the_os_to_system(path):
    assert _import_violations(path) == []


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
    assert _import_violations(bad) == ["import os", "from subprocess import run"]
