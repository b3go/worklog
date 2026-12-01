import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import jsonl, tree

from worklog import system
from worklog.drift import BranchFacts
from worklog.errors import GitError, WorklogError
from worklog.relocate import LiveSession
from worklog.system import (
    DiskOps,
    DiskProbe,
    DriftProbe,
    bridge_session_id,
    commit_paths,
    git_checked,
    live_sessions,
    make_git,
    merge_index,
    move_item,
    parse_worktree_list,
    pid_alive,
    process_cwds,
    read_gitdir_file,
    rewrite_history_lines,
    run_git_retrying,
    symlink_updates,
    write_atomic,
)


def done(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class FakeGit:
    """Strict: raises on any (cwd, args) it was not told to expect."""

    def __init__(self, expected):
        self.expected = {(Path(c), tuple(a)): r for (c, a), r in expected.items()}
        self.calls = []

    def __call__(self, cwd, args):
        key = (Path(cwd), tuple(args))
        if key not in self.expected:
            raise AssertionError(f"unexpected git call: {key}")
        self.calls.append(key)
        return self.expected[key]


class NoGit:
    def __call__(self, cwd, args):
        raise AssertionError(f"git must not run: {cwd} {list(args)}")


# ---------------------------------------------------------------- make_git


def test_make_git_runs_git_in_the_directory_without_raising_on_exit_codes(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"], seen["kwargs"] = cmd, kwargs
        return done(returncode=128, stderr="fatal")

    monkeypatch.setattr(system.subprocess, "run", fake_run)
    result = make_git("/usr/bin/git")(Path("/w/repo"), ["status", "--porcelain"])
    assert seen == {
        "cmd": ["/usr/bin/git", "-C", str(Path("/w/repo")), "status", "--porcelain"],
        "kwargs": {"capture_output": True, "text": True, "check": False, "timeout": 60},
    }
    assert result.returncode == 128


@pytest.mark.skipif(shutil.which("git") is None, reason="git required")
def test_make_git_with_real_git_reports_failure_in_a_non_repo(tmp_path):
    git = make_git(shutil.which("git"))
    ok = git(tmp_path, ["--version"])
    failed = git(tmp_path, ["rev-parse", "--git-dir"])
    assert (ok.returncode, ok.stdout.startswith("git version")) == (0, True)
    assert failed.returncode != 0


# ------------------------------------------------------ parse_worktree_list


def test_parse_worktree_list_returns_paths_main_first_and_flags_prunable_ones():
    porcelain = (
        "worktree /src/main\nHEAD abc\nbranch refs/heads/main\n\n"
        "worktree /src/wt one\nHEAD def\ndetached\n\n"
        "worktree /tmp/gone\nHEAD 123\nprunable gitdir file points to non-existent location\n"
    )
    assert parse_worktree_list(porcelain) == [
        (Path("/src/main"), False),
        (Path("/src/wt one"), False),
        (Path("/tmp/gone"), True),
    ]


def test_parse_worktree_list_ignores_a_prunable_line_before_any_worktree():
    assert parse_worktree_list("prunable x\nworktree /a\n") == [(Path("/a"), False)]


def test_parse_worktree_list_of_empty_output_is_empty():
    assert parse_worktree_list("") == []


def test_parse_worktree_list_ignores_lines_that_only_mention_worktree():
    assert parse_worktree_list("HEAD worktree\nbranch refs/heads/worktree /x\n") == []


# -------------------------------------------------------- read_gitdir_file


def test_read_gitdir_file_returns_the_main_repo_of_a_linked_worktree(tmp_path):
    dot_git = tmp_path / ".git"
    dot_git.write_text("gitdir: /src/main/.git/worktrees/wt1\n")
    assert read_gitdir_file(dot_git) == Path("/src/main")


def test_read_gitdir_file_without_gitdir_prefix_is_none(tmp_path):
    dot_git = tmp_path / ".git"
    dot_git.write_text("something else\n")
    assert read_gitdir_file(dot_git) is None


def test_read_gitdir_file_of_a_submodule_is_none(tmp_path):
    dot_git = tmp_path / ".git"
    dot_git.write_text("gitdir: ../.git/modules/sub\n")
    assert read_gitdir_file(dot_git) is None


def test_read_gitdir_file_needs_worktrees_below_a_dot_git_dir(tmp_path):
    dot_git = tmp_path / ".git"
    dot_git.write_text("gitdir: /src/main/gitdata/worktrees/wt1\n")
    assert read_gitdir_file(dot_git) is None


def test_read_gitdir_file_of_an_empty_file_is_none(tmp_path):
    dot_git = tmp_path / ".git"
    dot_git.write_text("")
    assert read_gitdir_file(dot_git) is None


# --------------------------------------------------------------- DiskProbe


def test_probe_exists_for_file_dir_missing_and_broken_symlink(tmp_path):
    (tmp_path / "f").write_text("x")
    (tmp_path / "d").mkdir()
    (tmp_path / "broken").symlink_to(tmp_path / "gone")
    probe = DiskProbe(NoGit())
    assert {name: probe.exists(tmp_path / name) for name in ("f", "d", "missing", "broken")} == {
        "f": True,
        "d": True,
        "missing": False,
        "broken": True,
    }


def test_linked_worktrees_without_a_git_dir_is_empty_and_runs_no_git(tmp_path):
    assert DiskProbe(NoGit()).linked_worktrees(tmp_path) == []


def test_linked_worktrees_of_a_linked_worktree_checkout_is_empty(tmp_path):
    (tmp_path / ".git").write_text("gitdir: /m/.git/worktrees/x\n")
    assert DiskProbe(NoGit()).linked_worktrees(tmp_path) == []


def test_linked_worktrees_lists_everything_after_the_main_one(tmp_path):
    (tmp_path / ".git").mkdir()
    git = FakeGit(
        {
            (
                tmp_path,
                (
                    "worktree",
                    "list",
                    "--porcelain",
                ),
            ): done(stdout=f"worktree {tmp_path}\nHEAD a\n\nworktree /x/wt1\n\nworktree /x/wt2\n")
        }
    )
    assert DiskProbe(git).linked_worktrees(tmp_path) == [
        (Path("/x/wt1"), False),
        (Path("/x/wt2"), False),
    ]


def test_linked_worktrees_of_a_repo_without_linked_ones_is_empty(tmp_path):
    (tmp_path / ".git").mkdir()
    git = FakeGit(
        {
            (
                tmp_path,
                (
                    "worktree",
                    "list",
                    "--porcelain",
                ),
            ): done(stdout=f"worktree {tmp_path}\n")
        }
    )
    assert DiskProbe(git).linked_worktrees(tmp_path) == []


def test_linked_worktrees_raises_with_git_stderr_on_failure(tmp_path):
    (tmp_path / ".git").mkdir()
    git = FakeGit(
        {
            (
                tmp_path,
                (
                    "worktree",
                    "list",
                    "--porcelain",
                ),
            ): done(128, stderr=" fatal: boom \n")
        }
    )
    with pytest.raises(WorklogError) as exc:
        DiskProbe(git).linked_worktrees(tmp_path)
    assert str(exc.value) == f"git worktree list failed in {tmp_path}: fatal: boom"


def test_worktree_main_is_none_without_a_dot_git(tmp_path):
    assert DiskProbe(NoGit()).worktree_main(tmp_path) is None


def test_worktree_main_is_none_for_a_clone_with_a_git_dir(tmp_path):
    (tmp_path / ".git").mkdir()
    assert DiskProbe(NoGit()).worktree_main(tmp_path) is None


def test_worktree_main_reads_the_gitdir_file(tmp_path):
    (tmp_path / ".git").write_text("gitdir: /m/.git/worktrees/x\n")
    assert DiskProbe(NoGit()).worktree_main(tmp_path) == Path("/m")


def test_memory_files_of_a_missing_dir_is_empty(tmp_path):
    assert DiskProbe(NoGit()).memory_files(tmp_path / "memory") == {}


def test_memory_files_returns_file_bytes_and_skips_subdirectories(tmp_path):
    memory = tmp_path / "memory"
    (memory / "sub").mkdir(parents=True)
    (memory / "a.md").write_bytes(b"A")
    (memory / "MEMORY.md").write_bytes(b"- a\n")
    assert DiskProbe(NoGit()).memory_files(memory) == {"a.md": b"A", "MEMORY.md": b"- a\n"}


# ------------------------------------------------------------- merge_index


def test_merge_index_appends_only_missing_bullet_lines():
    target = "# Memory\n- [a](a.md)\n"
    source = "# Memory\n- [a](a.md)\n- [b](b.md)\nfree text\n"
    assert merge_index(target, source) == "# Memory\n- [a](a.md)\n- [b](b.md)\n"


def test_merge_index_returns_target_untouched_when_nothing_is_new():
    target = "- a"  # no trailing newline must be preserved when nothing is added
    assert merge_index(target, "- a\nnot a bullet\n") == "- a"


def test_merge_index_adds_the_missing_newline_before_appending():
    assert merge_index("- a", "- b\n") == "- a\n- b\n"


def test_merge_index_into_an_empty_target_takes_all_bullets():
    assert merge_index("", "# T\n- a\n- b\n") == "- a\n- b\n"


def test_merge_index_of_an_empty_source_changes_nothing():
    assert merge_index("- a\n", "") == "- a\n"


def test_merge_index_ignores_indented_bullets_and_keeps_source_order():
    assert merge_index("", "  - nested\n- z\n- a\n") == "- z\n- a\n"


def test_merge_index_dedupes_repeated_source_lines_only_against_the_target():
    # lines repeated inside the source are all appended: only the target is consulted
    assert merge_index("", "- a\n- a\n") == "- a\n- a\n"


# --------------------------------------------------------- DiskOps.move_dir


def test_move_dir_renames_and_creates_missing_parents(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "f").write_text("x")
    DiskOps(NoGit()).move_dir(tmp_path / "src", tmp_path / "a" / "b" / "dst")
    assert tree(tmp_path) == {"a": None, "a/b": None, "a/b/dst": None, "a/b/dst/f": "x"}


def test_move_dir_refuses_an_existing_destination_and_changes_nothing(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "dst").mkdir()
    before = tree(tmp_path)
    with pytest.raises(FileExistsError):
        DiskOps(NoGit()).move_dir(tmp_path / "src", tmp_path / "dst")
    assert tree(tmp_path) == before


def test_move_dir_of_a_missing_source_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        DiskOps(NoGit()).move_dir(tmp_path / "nope", tmp_path / "dst")


# -------------------------------------------------- DiskOps.repair_worktrees


def test_repair_worktrees_repairs_then_verifies_each_worktree():
    main, wt1, wt2 = Path("/m"), Path("/w/1"), Path("/w/2")
    git = FakeGit(
        {
            (
                main,
                (
                    "worktree",
                    "repair",
                    str(Path("/w/1")),
                    str(Path("/w/2")),
                ),
            ): done(),
            (
                wt1,
                (
                    "rev-parse",
                    "--git-dir",
                ),
            ): done(stdout=".git"),
            (
                wt2,
                (
                    "rev-parse",
                    "--git-dir",
                ),
            ): done(stdout=".git"),
        }
    )
    DiskOps(git).repair_worktrees(main, (wt1, wt2))
    assert git.calls == [
        (main, ("worktree", "repair", str(wt1), str(wt2))),
        (wt1, ("rev-parse", "--git-dir")),
        (wt2, ("rev-parse", "--git-dir")),
    ]


def test_repair_worktrees_raises_when_git_repair_fails():
    git = FakeGit(
        {
            (
                Path("/m"),
                (
                    "worktree",
                    "repair",
                    str(Path("/w/1")),
                ),
            ): done(1, stderr="bad\n")
        }
    )
    with pytest.raises(WorklogError) as exc:
        DiskOps(git).repair_worktrees(Path("/m"), (Path("/w/1"),))
    assert str(exc.value) == f"git worktree repair failed in {Path('/m')}: bad"


def test_repair_worktrees_raises_when_a_worktree_is_still_broken_after_repair():
    git = FakeGit(
        {
            (
                Path("/m"),
                (
                    "worktree",
                    "repair",
                    str(Path("/w/1")),
                ),
            ): done(),
            (
                Path("/w/1"),
                (
                    "rev-parse",
                    "--git-dir",
                ),
            ): done(128, stderr="not a repo\n"),
        }
    )
    with pytest.raises(WorklogError) as exc:
        DiskOps(git).repair_worktrees(Path("/m"), (Path("/w/1"),))
    assert str(exc.value) == (
        f"{Path('/w/1')} still broken: git rev-parse failed in {Path('/w/1')}: not a repo"
    )


GIT = shutil.which("git")


def _git(cwd, *args):
    return subprocess.run(
        [GIT, "-C", str(cwd), "-c", "user.name=T", "-c", "user.email=t@example.com",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip


@pytest.fixture
def repo_with_worktree(tmp_path):
    main = tmp_path / "old" / "main"
    main.mkdir(parents=True)
    _git(main, "init", "-q")
    (main / "f.txt").write_text("hello")
    _git(main, "add", "f.txt")
    _git(main, "commit", "-q", "--no-verify", "-m", "chore: init")
    wt = tmp_path / "old" / "wt"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "feature")
    return tmp_path, main, wt


@pytest.mark.skipif(GIT is None, reason="git required")
def test_repair_worktrees_fixes_links_after_moving_main_and_worktree(repo_with_worktree):
    tmp_path, main, wt = repo_with_worktree
    new_main, new_wt = tmp_path / "new" / "main", tmp_path / "new2" / "wt"
    new_main.parent.mkdir()
    new_wt.parent.mkdir()
    os.rename(main, new_main)
    os.rename(wt, new_wt)
    DiskOps(make_git(GIT)).repair_worktrees(new_main, (new_wt,))
    status = _git(new_wt, "status", "--porcelain")
    listing = _git(new_main, "worktree", "list", "--porcelain").stdout
    assert status.stdout == ""
    assert parse_worktree_list(listing) == [(new_main.resolve(), False), (new_wt.resolve(), False)]


@pytest.mark.skipif(GIT is None, reason="git required")
def test_repair_worktrees_of_a_path_that_is_not_a_worktree_raises(repo_with_worktree):
    tmp_path, main, _ = repo_with_worktree
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(WorklogError):
        DiskOps(make_git(GIT)).repair_worktrees(main, (plain,))


# ---------------------------------------------------- DiskOps.merge_memory


def test_merge_memory_moves_new_files_and_merges_the_index_then_removes_the_source(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "new.md").write_text("new")
    (src / "MEMORY.md").write_text("- [new](new.md)\n- [old](old.md)\n")
    (dst / "old.md").write_text("old")
    (dst / "MEMORY.md").write_text("- [old](old.md)\n")
    DiskOps(NoGit()).merge_memory(src, dst)
    assert tree(tmp_path) == {
        "dst": None,
        "dst/MEMORY.md": "- [old](old.md)\n- [new](new.md)\n",
        "dst/new.md": "new",
        "dst/old.md": "old",
    }


def test_merge_memory_drops_a_source_file_identical_to_the_target(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "same.md").write_text("same")
    (dst / "same.md").write_text("same")
    DiskOps(NoGit()).merge_memory(src, dst)
    assert tree(tmp_path) == {"dst": None, "dst/same.md": "same"}


def test_merge_memory_refuses_to_overwrite_an_existing_file_with_different_content(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "a.md").write_text("mine")
    (dst / "a.md").write_text("theirs")
    with pytest.raises(FileExistsError, match="memory conflict"):
        DiskOps(NoGit()).merge_memory(src, dst)
    assert tree(tmp_path) == {"src": None, "src/a.md": "mine", "dst": None, "dst/a.md": "theirs"}


def test_merge_memory_creates_the_target_index_when_only_the_source_has_one(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    (src / "MEMORY.md").write_text("- a\n")
    DiskOps(NoGit()).merge_memory(src, dst)
    assert tree(tmp_path) == {"dst": None, "dst/MEMORY.md": "- a\n"}


def test_merge_memory_keeps_the_target_index_when_the_source_has_none(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "n.md").write_text("n")
    (dst / "MEMORY.md").write_text("- keep\n")
    DiskOps(NoGit()).merge_memory(src, dst)
    assert tree(tmp_path) == {"dst": None, "dst/MEMORY.md": "- keep\n", "dst/n.md": "n"}


def test_merge_memory_of_an_empty_source_creates_the_target_and_removes_the_source(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    DiskOps(NoGit()).merge_memory(src, tmp_path / "dst")
    assert tree(tmp_path) == {"dst": None}


# --------------------------------------------------- DiskOps.merge_project


def test_merge_project_moves_transcripts_and_merges_memory_then_removes_the_source(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "memory").mkdir(parents=True)
    (dst / "memory").mkdir(parents=True)
    (src / "s1.jsonl").write_text("t1")
    (src / "s1").mkdir()
    (src / "s1" / "sub.txt").write_text("sub")
    (src / "memory" / "m.md").write_text("m")
    (src / "memory" / "MEMORY.md").write_text("- m\n")
    (dst / "memory" / "MEMORY.md").write_text("- x\n")
    DiskOps(NoGit()).merge_project(src, dst)
    assert tree(tmp_path) == {
        "dst": None,
        "dst/memory": None,
        "dst/memory/MEMORY.md": "- x\n- m\n",
        "dst/memory/m.md": "m",
        "dst/s1": None,
        "dst/s1/sub.txt": "sub",
        "dst/s1.jsonl": "t1",
    }


def test_merge_project_creates_the_target_when_it_does_not_exist(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "s.jsonl").write_text("t")
    DiskOps(NoGit()).merge_project(src, tmp_path / "dst")
    assert tree(tmp_path) == {"dst": None, "dst/s.jsonl": "t"}


def test_merge_project_refuses_a_transcript_that_already_exists_in_the_target(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "s.jsonl").write_text("mine")
    (dst / "s.jsonl").write_text("theirs")
    with pytest.raises(FileExistsError):
        DiskOps(NoGit()).merge_project(src, dst)
    assert tree(tmp_path) == {
        "src": None,
        "src/s.jsonl": "mine",
        "dst": None,
        "dst/s.jsonl": "theirs",
    }


def test_merge_project_refuses_even_an_identical_transcript(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "s.jsonl").write_text("same")
    (dst / "s.jsonl").write_text("same")
    with pytest.raises(FileExistsError):
        DiskOps(NoGit()).merge_project(src, dst)


def test_merge_project_propagates_a_memory_conflict(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "memory").mkdir(parents=True)
    (dst / "memory").mkdir(parents=True)
    (src / "memory" / "a.md").write_text("mine")
    (dst / "memory" / "a.md").write_text("theirs")
    with pytest.raises(FileExistsError, match="memory conflict"):
        DiskOps(NoGit()).merge_project(src, dst)


# --------------------------------------------------- DiskOps.move_session


def test_move_session_moves_the_transcript_and_its_directory(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "abc").mkdir(parents=True)
    (src / "abc" / "x").write_text("x")
    (src / "abc.jsonl").write_text("t")
    (src / "other.jsonl").write_text("o")
    DiskOps(NoGit()).move_session("abc", src, dst)
    assert tree(tmp_path) == {
        "src": None,
        "src/other.jsonl": "o",
        "dst": None,
        "dst/abc": None,
        "dst/abc/x": "x",
        "dst/abc.jsonl": "t",
    }


def test_move_session_with_only_a_transcript_moves_just_that(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    (src / "abc.jsonl").write_text("t")
    DiskOps(NoGit()).move_session("abc", src, dst)
    assert tree(tmp_path) == {"src": None, "dst": None, "dst/abc.jsonl": "t"}


def test_move_session_with_nothing_to_move_only_creates_the_target(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    DiskOps(NoGit()).move_session("abc", src, tmp_path / "dst")
    assert tree(tmp_path) == {"src": None, "dst": None}


def test_move_session_refuses_to_overwrite_a_transcript_in_the_target(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "abc.jsonl").write_text("mine")
    (dst / "abc.jsonl").write_text("theirs")
    with pytest.raises(FileExistsError):
        DiskOps(NoGit()).move_session("abc", src, dst)
    assert tree(tmp_path) == {
        "src": None,
        "src/abc.jsonl": "mine",
        "dst": None,
        "dst/abc.jsonl": "theirs",
    }


# ----------------------------------------------- rewrite_history(_lines)


def test_rewrite_history_lines_remaps_project_and_keeps_other_lines_verbatim():
    lines = [
        *jsonl(
            {"display": "a", "project": "/src/old/r1/sub"},
            {"display": "b", "project": "/elsewhere"},
            {"display": "c"},
        ),
        "not json",
        "",
        "[1, 2]",
        "null",
    ]
    result, changed = rewrite_history_lines(lines, {"/src/old/r1": "/src/g"})
    assert (result, changed) == (
        [
            '{"display":"a","project":"/src/g"}',
            lines[1],
            lines[2],
            "not json",
            "",
            "[1, 2]",
            "null",
        ],
        1,
    )


def test_rewrite_history_lines_leaves_a_non_string_project_alone():
    lines = [json.dumps({"project": 5})]
    assert rewrite_history_lines(lines, {"5": "6"}) == (lines, 0)


def test_rewrite_history_lines_does_not_escape_unicode():
    result, changed = rewrite_history_lines(
        [json.dumps({"project": "/a/ü"}, ensure_ascii=False)], {"/a": "/b"}
    )
    assert (result, changed) == (['{"project":"/b"}'], 1)


def test_rewrite_history_lines_of_nothing_is_nothing():
    assert rewrite_history_lines([], {"/a": "/b"}) == ([], 0)


def test_rewrite_history_of_a_missing_file_is_zero_and_creates_nothing(tmp_path):
    assert DiskOps(NoGit()).rewrite_history(tmp_path / "history.jsonl", {"/a": "/b"}, {}) == 0
    assert tree(tmp_path) == {}


def test_rewrite_history_rewrites_the_file_in_place(tmp_path):
    file = tmp_path / "history.jsonl"
    file.write_text("\n".join(jsonl({"project": "/a/x"}, {"project": "/z"})))
    assert DiskOps(NoGit()).rewrite_history(file, {"/a": "/b"}, {}) == 1
    assert tree(tmp_path) == {"history.jsonl": '{"project":"/b"}\n{"project": "/z"}\n'}


def test_rewrite_history_without_matches_does_not_touch_the_file(tmp_path):
    file = tmp_path / "history.jsonl"
    original = '{"project": "/z"}'  # no trailing newline, odd spacing: must survive
    file.write_text(original)
    assert DiskOps(NoGit()).rewrite_history(file, {"/a": "/b"}, {}) == 0
    assert tree(tmp_path) == {"history.jsonl": original}


# -------------------------------------------------- symlinks


def test_symlink_updates_lists_links_whose_target_moves_in_name_order(tmp_path):
    (tmp_path / "b").symlink_to("/src/old/r1")
    (tmp_path / "a").symlink_to("/src/old/r1/skills/")
    (tmp_path / "keep").symlink_to("/elsewhere")
    (tmp_path / "plain.txt").write_text("x")
    (tmp_path / "dir").mkdir()
    moves = {"/src/old/r1": "/src/g/r1"}
    assert symlink_updates(tmp_path, moves) == [
        (tmp_path / "a", "/src/g/r1/skills/"),
        (tmp_path / "b", "/src/g/r1"),
    ]


def test_symlink_updates_of_a_missing_directory_is_empty(tmp_path):
    assert symlink_updates(tmp_path / "nope", {"/a": "/b"}) == []


def test_symlink_updates_handles_a_root_target(tmp_path):
    (tmp_path / "root").symlink_to("/")
    assert symlink_updates(tmp_path, {"/a": "/b"}) == []


def test_symlink_updates_does_not_follow_the_link(tmp_path):
    (tmp_path / "broken").symlink_to("/src/old/gone")
    assert symlink_updates(tmp_path, {"/src/old": "/src/new"}) == [
        (tmp_path / "broken", "/src/new/gone")
    ]


def test_repoint_symlinks_replaces_links_and_counts_them(tmp_path):
    (tmp_path / "a").symlink_to("/src/old/x")
    (tmp_path / "b").symlink_to("/other")
    assert DiskOps(NoGit()).repoint_symlinks(tmp_path, {"/src/old": "/src/new"}) == 1
    assert tree(tmp_path) == {"a": "-> /src/new/x", "b": "-> /other"}


def test_repoint_symlinks_of_a_missing_directory_is_zero(tmp_path):
    assert DiskOps(NoGit()).repoint_symlinks(tmp_path / "nope", {"/a": "/b"}) == 0


# ------------------------------------------------------ sessions dir


def _session(directory, name, **data):
    directory.mkdir(exist_ok=True)
    (directory / name).write_text(json.dumps(data))


def test_live_sessions_returns_alive_sessions_sorted_by_file_name(tmp_path):
    _session(tmp_path, "2.json", pid=2, cwd="/w/b", sessionId="s2")
    _session(tmp_path, "1.json", pid=1, cwd="/w/a", sessionId="s1")
    _session(tmp_path, "3.json", pid=3, cwd="/w/c", sessionId="s3")
    assert live_sessions(tmp_path, lambda pid: pid != 3) == [
        LiveSession("s1", Path("/w/a")),
        LiveSession("s2", Path("/w/b")),
    ]


def test_live_sessions_skips_unreadable_and_incomplete_files(tmp_path):
    (tmp_path / "bad.json").write_text("{nope")
    (tmp_path / "ignored.txt").write_text("{}")
    _session(tmp_path, "nopid.json", cwd="/w", sessionId="s")
    _session(tmp_path, "strpid.json", pid="7", cwd="/w", sessionId="s")
    _session(tmp_path, "nocwd.json", pid=7, sessionId="s")
    _session(tmp_path, "nosid.json", pid=7, cwd="/w")
    (tmp_path / "dir.json").mkdir()
    assert live_sessions(tmp_path, lambda pid: True) == []


def test_live_sessions_of_a_missing_directory_is_empty(tmp_path):
    assert live_sessions(tmp_path / "nope", lambda pid: True) == []


def test_live_sessions_asks_is_alive_only_for_complete_records(tmp_path):
    _session(tmp_path, "a.json", pid=5, cwd="/w", sessionId="s")
    asked = []
    live_sessions(tmp_path, lambda pid: asked.append(pid) or False)
    assert asked == [5]


def test_live_sessions_skips_a_file_holding_a_json_list(tmp_path):
    (tmp_path / "list.json").write_text("[]")
    _session(tmp_path, "ok.json", pid=1, cwd="/w", sessionId="s")
    assert live_sessions(tmp_path, lambda pid: True) == [LiveSession("s", Path("/w"))]


def test_bridge_session_id_finds_the_id_of_the_matching_session(tmp_path):
    _session(tmp_path, "a.json", sessionId="s1", bridgeSessionId="rc-1")
    _session(tmp_path, "b.json", sessionId="s2", bridgeSessionId="rc-2")
    assert bridge_session_id(tmp_path, "s2") == "rc-2"


def test_bridge_session_id_is_empty_without_a_match_or_a_bridge(tmp_path):
    _session(tmp_path, "a.json", sessionId="s1")
    _session(tmp_path, "b.json", sessionId="s2", bridgeSessionId=None)
    (tmp_path / "bad.json").write_text("{")
    assert [bridge_session_id(tmp_path, s) for s in ("s1", "s2", "none")] == ["", "", ""]


def test_bridge_session_id_of_a_missing_directory_is_empty(tmp_path):
    assert bridge_session_id(tmp_path / "nope", "s") == ""


def test_bridge_session_id_takes_the_first_file_in_name_order(tmp_path):
    _session(tmp_path, "b.json", sessionId="s", bridgeSessionId="second")
    _session(tmp_path, "a.json", sessionId="s", bridgeSessionId="first")
    assert bridge_session_id(tmp_path, "s") == "first"


def test_bridge_session_id_skips_a_file_holding_a_json_list(tmp_path):
    (tmp_path / "a.json").write_text("[]")
    _session(tmp_path, "b.json", sessionId="s", bridgeSessionId="rc")
    assert bridge_session_id(tmp_path, "s") == "rc"


def test_pid_alive_is_true_only_for_a_pid_the_process_table_lists(tmp_path):
    (tmp_path / "42").mkdir()
    assert (pid_alive(tmp_path, 42), pid_alive(tmp_path, 43)) == (True, False)


def test_move_dir_that_already_happened_is_a_no_op(tmp_path):
    (tmp_path / "dst").mkdir()
    DiskOps(FakeGit({})).move_dir(tmp_path / "src", tmp_path / "dst")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dst"]


def test_process_cwds_reads_every_numeric_proc_entry_except_own_pids(tmp_path):
    for pid, cwd, comm in (("10", "/a", "bash"), ("11", "/b", "code"), ("12", "/c", "me")):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "cwd").symlink_to(cwd)
        (tmp_path / pid / "comm").write_text(comm + "\n")
    (tmp_path / "13").mkdir()  # vanished process: no cwd link
    (tmp_path / "self").mkdir()
    assert process_cwds(tmp_path, {12}) == [
        LiveSession("", Path("/a"), "process 10 (bash)"),
        LiveSession("", Path("/b"), "process 11 (code)"),
    ]


def test_rewrite_history_lines_maps_project_dirs_exactly_and_repos_by_prefix():
    lines = [
        json.dumps({"project": "/s/repos"}),
        json.dumps({"project": "/s/repos/acme/container-images"}),
        json.dumps({"project": "/s/repos/app/apps/n8n"}),
        json.dumps({"project": "/s/repos/other"}),
    ]
    result, changed = rewrite_history_lines(
        lines, {"/s/repos/app": "/s/gitops"}, {"/s/repos": "/s/devportal"}
    )
    assert changed == 2
    assert [json.loads(line)["project"] for line in result] == [
        "/s/devportal",
        "/s/repos/acme/container-images",
        "/s/gitops",
        "/s/repos/other",
    ]


# ------------------------------------------- mutation-hardening additions


def test_move_dir_refusal_names_the_destination(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "dst").mkdir()
    with pytest.raises(FileExistsError) as excinfo:
        DiskOps(NoGit()).move_dir(tmp_path / "src", tmp_path / "dst")
    assert excinfo.value.args == (tmp_path / "dst",)


def test_move_dir_into_an_existing_parent_works(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "parent").mkdir()
    DiskOps(NoGit()).move_dir(tmp_path / "src", tmp_path / "parent" / "dst")
    assert tree(tmp_path) == {"parent": None, "parent/dst": None}


def test_merge_memory_creates_a_target_whose_parent_does_not_exist(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.md").write_text("a")
    DiskOps(NoGit()).merge_memory(src, tmp_path / "x" / "y" / "memory")
    assert tree(tmp_path) == {"x": None, "x/y": None, "x/y/memory": None, "x/y/memory/a.md": "a"}


def test_merge_memory_moves_files_after_an_identical_one_and_after_the_index(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "MEMORY.md").write_text("- [n](notes.md)\n")
    (src / "a-same.md").write_text("same")
    (src / "notes.md").write_text("notes")
    (dst / "a-same.md").write_text("same")
    DiskOps(NoGit()).merge_memory(src, dst)
    assert tree(tmp_path) == {
        "dst": None,
        "dst/MEMORY.md": "- [n](notes.md)\n",
        "dst/a-same.md": "same",
        "dst/notes.md": "notes",
    }


def test_merge_memory_conflict_names_the_target_file(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "a.md").write_text("mine")
    (dst / "a.md").write_text("theirs")
    with pytest.raises(FileExistsError, match=f"^{re.escape(f'memory conflict: {dst / "a.md"}')}$"):
        DiskOps(NoGit()).merge_memory(src, dst)


def test_merge_project_creates_a_target_whose_parent_does_not_exist(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "s.jsonl").write_text("t")
    DiskOps(NoGit()).merge_project(src, tmp_path / "x" / "y" / "dst")
    assert tree(tmp_path) == {"x": None, "x/y": None, "x/y/dst": None, "x/y/dst/s.jsonl": "t"}


def test_merge_project_refusal_names_the_existing_target_file(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "s.jsonl").write_text("mine")
    (dst / "s.jsonl").write_text("theirs")
    with pytest.raises(FileExistsError) as excinfo:
        DiskOps(NoGit()).merge_project(src, dst)
    assert excinfo.value.args == (dst / "s.jsonl",)


def test_move_session_creates_a_target_whose_parent_does_not_exist(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "abc.jsonl").write_text("t")
    DiskOps(NoGit()).move_session("abc", src, tmp_path / "x" / "dst")
    assert tree(tmp_path) == {"src": None, "x": None, "x/dst": None, "x/dst/abc.jsonl": "t"}


def test_move_session_into_an_existing_target_dir_keeps_what_is_there(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "abc.jsonl").write_text("t")
    (dst / "other.jsonl").write_text("o")
    DiskOps(NoGit()).move_session("abc", src, dst)
    assert tree(tmp_path) == {
        "src": None,
        "dst": None,
        "dst/abc.jsonl": "t",
        "dst/other.jsonl": "o",
    }


def test_move_session_moves_the_directory_when_the_transcript_is_absent(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "abc").mkdir(parents=True)
    (src / "abc" / "x").write_text("x")
    DiskOps(NoGit()).move_session("abc", src, dst)
    assert tree(tmp_path) == {"src": None, "dst": None, "dst/abc": None, "dst/abc/x": "x"}


def test_move_session_refusal_names_the_existing_target_entry(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "abc").mkdir(parents=True)
    (dst / "abc").mkdir(parents=True)
    with pytest.raises(FileExistsError) as excinfo:
        DiskOps(NoGit()).move_session("abc", src, dst)
    assert excinfo.value.args == (dst / "abc",)


def test_rewrite_history_applies_an_exact_only_mapping(tmp_path):
    file = tmp_path / "history.jsonl"
    file.write_text("\n".join(jsonl({"project": "/p"}, {"project": "/p/sub"})))
    assert DiskOps(NoGit()).rewrite_history(file, {}, {"/p": "/g"}) == 1
    assert tree(tmp_path) == {"history.jsonl": '{"project":"/g"}\n{"project": "/p/sub"}\n'}


def test_rewrite_history_writes_non_ascii_text_back_as_raw_utf8(tmp_path):
    file = tmp_path / "history.jsonl"
    file.write_text(
        json.dumps({"project": "/a/x", "display": "grüß"}, ensure_ascii=False), encoding="utf-8"
    )
    assert DiskOps(NoGit()).rewrite_history(file, {"/a": "/b"}, {}) == 1
    assert file.read_bytes() == '{"project":"/b","display":"grüß"}\n'.encode()


def test_rewrite_history_lines_keeps_going_after_a_line_that_is_not_json():
    lines = ["not json", json.dumps({"project": "/a/x"}), json.dumps({"project": "/a/y"})]
    assert rewrite_history_lines(lines, {"/a": "/b"}) == (
        ["not json", '{"project":"/b"}', '{"project":"/b"}'],
        2,
    )


def test_rewrite_history_lines_keeps_going_after_an_unchanged_line():
    lines = [json.dumps({"project": "/z"}), json.dumps({"project": "/a/x"})]
    assert rewrite_history_lines(lines, {"/a": "/b"}) == ([lines[0], '{"project":"/b"}'], 1)


def test_repoint_symlinks_counts_every_repointed_link(tmp_path):
    (tmp_path / "a").symlink_to("/src/old/x")
    (tmp_path / "b").symlink_to("/src/old/y")
    assert DiskOps(NoGit()).repoint_symlinks(tmp_path, {"/src/old": "/src/new"}) == 2
    assert tree(tmp_path) == {"a": "-> /src/new/x", "b": "-> /src/new/y"}


def test_symlink_updates_skips_a_regular_file_that_sorts_before_a_link(tmp_path):
    (tmp_path / "0-plain.txt").write_text("x")
    (tmp_path / "1-link").symlink_to("/src/old/x")
    assert symlink_updates(tmp_path, {"/src/old": "/src/new"}) == [
        (tmp_path / "1-link", "/src/new/x")
    ]


def test_symlink_updates_keeps_the_trailing_slash_of_a_target(tmp_path):
    (tmp_path / "a").symlink_to("/src/old/")
    assert symlink_updates(tmp_path, {"/src/old": "/src/new"}) == [(tmp_path / "a", "/src/new/")]


def test_live_sessions_reads_a_valid_file_that_sorts_after_an_invalid_one(tmp_path):
    (tmp_path / "a.json").write_text("{nope")
    _session(tmp_path, "b.json", pid=2, cwd="/w", sessionId="s")
    assert live_sessions(tmp_path, lambda pid: True) == [LiveSession("s", Path("/w"))]


def test_bridge_session_id_reads_a_valid_file_that_sorts_after_an_invalid_one(tmp_path):
    (tmp_path / "a.json").write_text("{nope")
    _session(tmp_path, "b.json", sessionId="s1", bridgeSessionId="rc-1")
    assert bridge_session_id(tmp_path, "s1") == "rc-1"


def _proc(root, pid, cwd=None, comm="x"):
    (root / pid).mkdir()
    if cwd is not None:
        (root / pid / "cwd").symlink_to(cwd)
        (root / pid / "comm").write_text(comm + "\n")


def test_process_cwds_goes_on_after_an_own_pid_that_sorts_first(tmp_path):
    _proc(tmp_path, "10", "/a", "mine")
    _proc(tmp_path, "11", "/b", "code")
    _proc(tmp_path, "12", "/c", "bash")
    assert process_cwds(tmp_path, {10, 11}) == [LiveSession("", Path("/c"), "process 12 (bash)")]


def test_process_cwds_goes_on_after_an_unreadable_entry_that_sorts_first(tmp_path):
    _proc(tmp_path, "10")
    _proc(tmp_path, "11", "/b", "code")
    assert process_cwds(tmp_path, set()) == [LiveSession("", Path("/b"), "process 11 (code)")]


# -------------------------------------------------------- run_git_retrying

LOCKED = done(128, stderr="fatal: Unable to create '/w/.git/index.lock': File exists.\n")


class ScriptedGit:
    """Strict: returns its results in order and fails on a call beyond them."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, cwd, args):
        self.calls.append((Path(cwd), tuple(args)))
        if not self.results:
            raise AssertionError(f"unexpected git call: {args}")
        return self.results.pop(0)


def test_run_git_retrying_returns_a_success_without_sleeping():
    git, naps = ScriptedGit(done()), []
    assert run_git_retrying(git, naps.append, Path("/w"), ["add"]) == done()
    assert (git.calls, naps) == ([(Path("/w"), ("add",))], [])


def test_run_git_retrying_retries_while_the_index_is_locked_and_then_succeeds():
    git, naps = ScriptedGit(LOCKED, LOCKED, done(0, "ok")), []
    assert run_git_retrying(git, naps.append, Path("/w"), ["add"]) == done(0, "ok")
    assert (len(git.calls), naps) == (3, [0.1, 0.2])


def test_run_git_retrying_gives_up_after_five_attempts_with_the_last_failure():
    git, naps = ScriptedGit(*[LOCKED] * 5), []
    assert run_git_retrying(git, naps.append, Path("/w"), ["add"]) == LOCKED
    assert (len(git.calls), naps) == (5, [0.1, 0.2, 0.4, 0.8])


@pytest.mark.parametrize(
    "stderr",
    [
        "fatal: not a git repository\n",
        "fatal: Unable to create '/w/.git/HEAD.lock': File exists.\n",
        "error: index.lock: Permission denied\n",
    ],
)
def test_run_git_retrying_does_not_retry_other_failures(stderr):
    failure = done(128, stderr=stderr)
    git, naps = ScriptedGit(failure), []
    assert run_git_retrying(git, naps.append, Path("/w"), ["add"]) == failure
    assert (len(git.calls), naps) == (1, [])


# ------------------------------------------------------------ commit_paths


def test_commit_paths_adds_then_commits_with_a_pathspec():
    git = ScriptedGit(done(), done())
    assert commit_paths(git, lambda _: None, Path("/w"), ["items/g/a.md"], "chore(g/a): x") == ""
    assert git.calls == [
        (Path("/w"), ("add", "--", "items/g/a.md")),
        (Path("/w"), ("commit", "-m", "chore(g/a): x", "--", "items/g/a.md")),
    ]


def test_commit_paths_retries_a_locked_commit_and_reports_a_hard_failure():
    git = ScriptedGit(LOCKED, done(), done(1, "On branch main\n", "nothing to commit\n"))
    naps = []
    assert commit_paths(git, naps.append, Path("/w"), ["p"], "h") == (
        "git commit failed:\nOn branch main\nnothing to commit"
    )
    assert naps == [0.1]


def test_commit_paths_stops_at_a_failed_add():
    git = ScriptedGit(done(128, stderr="fatal: not a git repository\n"))
    assert commit_paths(git, lambda _: None, Path("/w"), ["p"], "h") == (
        "git add failed:\nfatal: not a git repository"
    )
    assert len(git.calls) == 1


# ------------------------------------------------------------ write_atomic


def test_write_atomic_replaces_the_file_and_leaves_no_temp_file(tmp_path):
    target = tmp_path / "a.md"
    target.write_text("old")
    write_atomic(target, "new")
    assert tree(tmp_path) == {"a.md": "new"}


def test_write_atomic_keeps_the_old_file_and_cleans_up_when_the_replace_fails(
    tmp_path, monkeypatch
):
    target = tmp_path / "a.md"
    target.write_text("old")

    def boom(src, dst):
        raise OSError("disk gone")

    monkeypatch.setattr(system, "replace_retrying", boom)
    with pytest.raises(OSError, match="disk gone"):
        write_atomic(target, "new")
    assert tree(tmp_path) == {"a.md": "old"}


def test_run_git_retrying_returns_a_success_that_mentions_the_lock_without_retrying():
    success = done(0, stderr="hint: removed stale index.lock: File exists\n")
    git, naps = ScriptedGit(success), []
    assert run_git_retrying(git, naps.append, Path("/w"), ["add"]) == success
    assert (len(git.calls), naps) == (1, [])


def test_write_atomic_propagates_a_failed_write_when_no_temp_file_exists(tmp_path, monkeypatch):
    def boom(self, text, encoding=None, newline=None):
        raise OSError("no space")

    monkeypatch.setattr(Path, "write_text", boom)
    with pytest.raises(OSError, match="no space"):
        write_atomic(tmp_path / "a.md", "new")
    assert tree(tmp_path) == {}


def test_read_from_returns_the_bytes_after_the_offset(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_bytes(b"0123456789")
    assert system.read_from(path, 4) == (b"456789", 4)
    assert system.read_from(path, 10) == (b"", 10)


def test_read_from_starts_over_when_the_file_is_shorter_than_the_offset(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_bytes(b"0123")
    assert system.read_from(path, 5) == (b"0123", 0)


def test_read_from_a_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        system.read_from(tmp_path / "gone", 0)


def test_read_lines_of_a_missing_file_is_empty_and_bad_bytes_are_replaced(tmp_path):
    assert system.read_lines(tmp_path / "gone") == []
    path = tmp_path / "f"
    path.write_bytes(b"a\n\xff\n")
    assert system.read_lines(path) == ["a", "�"]


def test_append_text_creates_the_folder_and_appends(tmp_path):
    path = tmp_path / ".state" / "x.jsonl"
    system.append_text(path, "one\n")
    system.append_text(path, "two\n")
    assert path.read_text() == "one\ntwo\n"


def test_append_text_needs_the_folders_parent(tmp_path):
    with pytest.raises(FileNotFoundError):
        system.append_text(tmp_path / "a" / "b" / "x", "one\n")


# ---------------------------------------------------------------- move_item


def _item_tree(tmp_path, with_folder=True):
    src = tmp_path / "items" / "g" / "s.md"
    src.parent.mkdir(parents=True)
    src.write_text("item")
    if with_folder:
        (src.parent / "s").mkdir()
        (src.parent / "s" / "n.md").write_text("n")
    return src, tmp_path / "items" / "_done" / "g" / "s.md"


def test_move_item_moves_file_and_folder_and_creates_the_parents(tmp_path):
    src, dst = _item_tree(tmp_path)
    move_item(src, dst)
    assert tree(tmp_path / "items") == {
        "_done": None,
        "_done/g": None,
        "_done/g/s": None,
        "_done/g/s/n.md": "n",
        "_done/g/s.md": "item",
        "g": None,
    }


def test_move_item_without_a_folder_moves_only_the_file(tmp_path):
    src, dst = _item_tree(tmp_path, with_folder=False)
    move_item(src, dst)
    assert dst.read_text() == "item"
    assert not src.exists()


def test_move_item_refuses_an_existing_target_file(tmp_path):
    src, dst = _item_tree(tmp_path)
    dst.parent.mkdir(parents=True)
    dst.write_text("other")
    with pytest.raises(FileExistsError):
        move_item(src, dst)
    assert src.read_text() == "item"


def test_move_item_refuses_when_both_folders_exist_and_moves_nothing(tmp_path):
    src, dst = _item_tree(tmp_path)
    (dst.parent / "s").mkdir(parents=True)
    with pytest.raises(FileExistsError):
        move_item(src, dst)
    assert src.exists()
    assert (src.parent / "s" / "n.md").exists()


def test_move_item_finishes_a_crashed_move_whose_folder_already_went(tmp_path):
    src, dst = _item_tree(tmp_path)
    (dst.parent / "s").mkdir(parents=True)
    (src.parent / "s" / "n.md").rename(dst.parent / "s" / "n.md")
    (src.parent / "s").rmdir()
    move_item(src, dst)
    assert dst.read_text() == "item"
    assert (dst.parent / "s" / "n.md").read_text() == "n"


# ---------------------------------------------------------------- backup


@pytest.fixture
def data_repo(tmp_path):
    repo = tmp_path / "worklog"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "layout.yaml").write_text("root: /src\n")
    _git(repo, "add", "layout.yaml")
    _git(repo, "commit", "-q", "--no-verify", "-m", "chore: init")
    _git(repo, "branch", "side")
    return repo


def _members(archive):
    with system.tarfile.open(archive) as tar:
        return sorted(m.name for m in tar.getmembers())


@pytest.mark.skipif(GIT is None, reason="git required")
def test_backup_archive_holds_a_clonable_bundle_of_all_refs_and_the_state(data_repo, tmp_path):
    state = data_repo / ".state"
    (state / "reminded").mkdir(parents=True)
    (state / "ledger.jsonl").write_text("{}\n")
    target = tmp_path / "backups" / "b.tar.gz"
    target.parent.mkdir()
    system.build_backup_archive(make_git(GIT), data_repo, state, target)
    assert _members(target) == [
        "state", "state/ledger.jsonl", "state/reminded", "worklog.bundle",
    ]  # fmt: skip
    assert os.listdir(target.parent) == ["b.tar.gz"]
    out = tmp_path / "out"
    out.mkdir()
    with system.tarfile.open(target) as tar:
        tar.extractall(out, filter="data")
    restored = tmp_path / "restored"
    _git(tmp_path, "clone", "-q", "-b", "main", str(out / "worklog.bundle"), str(restored))
    branches = _git(restored, "for-each-ref", "--format=%(refname)", "refs/remotes").stdout
    assert ((restored / "layout.yaml").read_text(), branches.split()) == (
        "root: /src\n",
        ["refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/side"],
    )


@pytest.mark.skipif(GIT is None, reason="git required")
@pytest.mark.skipif(os.name != "posix", reason="mode bits are POSIX; Windows files use ACLs")
def test_backup_archive_is_readable_and_writable_by_its_owner_only(data_repo, tmp_path):
    target = tmp_path / "b.tar.gz"
    system.build_backup_archive(make_git(GIT), data_repo, data_repo / ".state", target)
    assert target.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(GIT is None, reason="git required")
def test_backup_archive_without_a_state_dir_holds_only_the_bundle(data_repo, tmp_path):
    target = tmp_path / "b.tar.gz"
    system.build_backup_archive(make_git(GIT), data_repo, data_repo / ".state", target)
    assert _members(target) == ["worklog.bundle"]


def _failing_git(fail_step):
    seen, homes = [], []

    def git(cwd, args):
        # The bundle is built next to the target, so the final rename stays on one filesystem.
        seen.append((cwd, args[:2], args[3:]))
        homes.append(Path(args[2]).parent.parent)
        if args[1] == "create":
            Path(args[2]).write_text("bundle")
        failed = args[1] == fail_step
        return done(returncode=128 if failed else 0, stderr="fatal: nope\n")

    git.homes = homes
    return git, seen


def test_backup_archive_fails_on_a_git_error_and_leaves_nothing(tmp_path):
    target = tmp_path / "b.tar.gz"
    git, seen = _failing_git("create")
    with pytest.raises(WorklogError) as exc:
        system.build_backup_archive(git, tmp_path, tmp_path / ".state", target)
    assert str(exc.value) == f"git bundle create failed in {tmp_path}: fatal: nope"
    assert (seen, os.listdir(tmp_path)) == ([(tmp_path, ["bundle", "create"], ["--all"])], [])


def test_backup_archive_refuses_a_bundle_that_does_not_verify(tmp_path):
    target = tmp_path / "b.tar.gz"
    git, seen = _failing_git("verify")
    with pytest.raises(WorklogError) as exc:
        system.build_backup_archive(git, tmp_path, tmp_path / ".state", target)
    assert str(exc.value) == f"git bundle verify failed in {tmp_path}: fatal: nope"
    assert [step[1] for step in seen] == [["bundle", "create"], ["bundle", "verify"]]
    assert git.homes == [tmp_path, tmp_path]
    assert os.listdir(tmp_path) == []


def test_backup_archive_into_a_missing_folder_fails_without_creating_it(tmp_path):
    target = tmp_path / "unmounted" / "b.tar.gz"
    git, _ = _failing_git("never")
    with pytest.raises(FileNotFoundError):
        system.build_backup_archive(git, tmp_path, tmp_path / ".state", target)
    assert os.listdir(tmp_path) == []


def test_file_names_lists_files_only_sorted(tmp_path):
    (tmp_path / "b").write_text("")
    (tmp_path / "a").write_text("")
    (tmp_path / "dir").mkdir()
    assert system.file_names(tmp_path) == ["a", "b"]


def test_remove_files_tolerates_files_already_gone(tmp_path):
    (tmp_path / "a").write_text("")
    (tmp_path / "keep").write_text("")
    system.remove_files(tmp_path, ["a", "gone"])
    assert os.listdir(tmp_path) == ["keep"]


# ---------------------------------------------------------------- DriftProbe

DRIFT_DAY = dt.date(2026, 11, 20)
BOUNDARY = int(dt.datetime(2026, 11, 21, tzinfo=dt.UTC).timestamp())


def _drift_group(tmp_path, worktrees=()):
    group = tmp_path / "gitops"
    (group / "app" / ".git").mkdir(parents=True)
    for name in worktrees:
        (group / "worktrees" / name).mkdir(parents=True)
    return group


def _verify(group, branch, code=0):
    return (
        (group / "app", ("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")),
        done(code, "sha\n" if code == 0 else ""),
    )


def _log(group, branch, *stamps):
    args = (
        "log",
        f"refs/heads/{branch}",
        f"--since={BOUNDARY}",
        "--max-count=1000",
        "--format=%at",
        "--",
    )
    return (group / "app", args), done(stdout="".join(f"{s}\n" for s in stamps))


def _head(path, branch):
    return (path, ("rev-parse", "--abbrev-ref", "HEAD")), done(stdout=f"{branch}\n")


def _status(path, text):
    args = ("--no-optional-locks", "status", "--porcelain", "--untracked-files=no")
    return (path, args), done(stdout=text)


def _fake(*pairs):
    return FakeGit(dict(pairs))


def test_make_git_passes_its_timeout_to_subprocess(monkeypatch):
    seen = {}

    def fake_run(command, **kwargs):
        seen.update(kwargs)
        return done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    make_git("git", 2.5)(Path("/r"), ["status"])
    assert seen["timeout"] == 2.5


def test_make_git_turns_a_timeout_into_a_git_error_naming_the_command_and_folder(monkeypatch):
    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(GitError) as exc:
        make_git("git", 2.5)(Path("/r"), ["fetch", "--all"])
    assert str(exc.value) == f"git fetch timed out after 2.5 s in {Path('/r')}"


def test_git_checked_returns_the_result_of_a_successful_call():
    git = FakeGit({(Path("/r"), ("status",)): done(0, stdout="clean\n")})
    assert git_checked(git, Path("/r"), ["status"]).stdout == "clean\n"


def test_git_checked_names_the_subcommand_or_the_given_name_and_git_complaint():
    git = FakeGit({(Path("/r"), ("worktree", "list")): done(1, stderr="boom\n")})
    with pytest.raises(GitError) as exc:
        git_checked(git, Path("/r"), ["worktree", "list"])
    assert str(exc.value) == f"git worktree failed in {Path('/r')}: boom"
    with pytest.raises(GitError) as exc:
        git_checked(git, Path("/r"), ["worktree", "list"], "worktree list")
    assert str(exc.value) == f"git worktree list failed in {Path('/r')}: boom"


def test_drift_probe_counts_commits_after_the_snapshot_day_and_notes_a_dirty_checkout(tmp_path):
    group = _drift_group(tmp_path, ["app--x", "other--y"])
    git = _fake(
        _verify(group, "feat/x"),
        _log(group, "feat/x", BOUNDARY + 9, BOUNDARY, BOUNDARY - 1),
        _head(group / "app", "main"),
        _head(group / "worktrees" / "app--x", "feat/x"),
        _status(group / "worktrees" / "app--x", " M f.py\n"),
    )
    facts = DriftProbe(git).facts(group, "app@feat/x", DRIFT_DAY)
    assert facts == BranchFacts("app", "feat/x", (BOUNDARY + 9, BOUNDARY), True)


def test_drift_probe_is_clean_when_the_branch_checkout_has_no_changes(tmp_path):
    group = _drift_group(tmp_path)
    git = _fake(
        _verify(group, "feat/x"),
        _log(group, "feat/x", BOUNDARY),
        _head(group / "app", "feat/x"),
        _status(group / "app", ""),
    )
    facts = DriftProbe(git).facts(group, "app@feat/x", DRIFT_DAY)
    assert facts == BranchFacts("app", "feat/x", (BOUNDARY,), False)


def test_drift_probe_skips_status_for_checkouts_whose_head_cannot_be_read(tmp_path):
    group = _drift_group(tmp_path)
    git = _fake(
        _verify(group, "feat/x"),
        _log(group, "feat/x", BOUNDARY),
        ((group / "app", ("rev-parse", "--abbrev-ref", "HEAD")), done(128)),
    )
    assert DriftProbe(git).facts(group, "app@feat/x", DRIFT_DAY).dirty is False


def test_drift_probe_asks_nothing_about_changes_when_there_are_no_new_commits(tmp_path):
    group = _drift_group(tmp_path)
    git = _fake(_verify(group, "feat/x"), _log(group, "feat/x"))
    facts = DriftProbe(git).facts(group, "app@feat/x", DRIFT_DAY)
    assert facts == BranchFacts("app", "feat/x", (), False)


def test_drift_probe_resolves_a_plain_repo_to_main_then_master(tmp_path):
    group = _drift_group(tmp_path)
    git = _fake(
        _verify(group, "main", 1),
        _verify(group, "master"),
        _log(group, "master", BOUNDARY + 1),
        _head(group / "app", "feature"),
    )
    facts = DriftProbe(git).facts(group, "app", DRIFT_DAY)
    assert facts == BranchFacts("app", "master", (BOUNDARY + 1,), False)


def test_drift_probe_gives_no_signal_without_a_checkout_or_a_branch(tmp_path):
    group = _drift_group(tmp_path)
    probe = DriftProbe(
        _fake(_verify(group, "gone", 1), _verify(group, "main", 1), _verify(group, "master", 1))
    )
    assert [
        DriftProbe(NoGit()).facts(group, "missing@x", DRIFT_DAY),
        probe.facts(group, "app@gone", DRIFT_DAY),
        probe.facts(group, "app", DRIFT_DAY),
    ] == [None, None, None]


def test_drift_probe_gives_no_signal_when_git_log_fails(tmp_path):
    group = _drift_group(tmp_path)
    git = _fake(_verify(group, "feat/x"), ((group / "app", _log(group, "feat/x")[0][1]), done(128)))
    assert DriftProbe(git).facts(group, "app@feat/x", DRIFT_DAY) is None


@pytest.mark.parametrize("error", [GitError("git timed out"), FileNotFoundError("git")])
def test_drift_probe_stops_asking_git_after_a_timeout_or_os_error(tmp_path, error):
    group = _drift_group(tmp_path)
    calls = []

    def git(cwd, args):
        calls.append(args)
        raise error

    probe = DriftProbe(git)
    assert [probe.facts(group, "app@a", DRIFT_DAY), probe.facts(group, "app@b", DRIFT_DAY)] == [
        None,
        None,
    ]
    assert len(calls) == 1
    assert probe.calls == 1


def test_drift_probe_stops_once_its_call_budget_is_used(tmp_path):
    group = _drift_group(tmp_path)
    git = _fake(_verify(group, "feat/x"))
    probe = DriftProbe(git, limit=1)
    assert probe.facts(group, "app@feat/x", DRIFT_DAY) is None
    assert probe.facts(group, "app@feat/x", DRIFT_DAY) is None
    assert probe.calls == 1
    assert len(git.calls) == 1


def test_drift_probe_counts_every_call_against_its_budget(tmp_path):
    group = _drift_group(tmp_path)
    git = _fake(_verify(group, "feat/x"), _log(group, "feat/x", BOUNDARY))
    probe = DriftProbe(git, limit=2)
    assert probe.facts(group, "app@feat/x", DRIFT_DAY) == BranchFacts(
        "app", "feat/x", (BOUNDARY,), False
    )
    assert probe.calls == 2


# ------------------------------------------------- config and auth helpers


def test_read_optional_returns_the_text_or_none_when_missing(tmp_path):
    path = tmp_path / "c.toml"
    missing = system.read_optional(path)
    path.write_text("wip_limit = 2\n", encoding="utf-8")
    assert (missing, system.read_optional(path)) == (None, "wip_limit = 2\n")


def test_read_optional_lets_other_read_errors_through(tmp_path):
    # Linux and macOS raise IsADirectoryError, Windows PermissionError.
    with pytest.raises((IsADirectoryError, PermissionError)):
        system.read_optional(tmp_path)


def test_command_stdout_runs_the_argv_without_a_shell_and_returns_stdout(monkeypatch):
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"], seen["kwargs"] = command, kwargs
        return done(stdout="secret\n")

    monkeypatch.setattr(system.subprocess, "run", fake_run)
    assert system.command_stdout(("pass", "ado")) == "secret\n"
    assert seen == {
        "command": ["pass", "ado"],
        "kwargs": {"capture_output": True, "text": True, "timeout": 30, "check": False},
    }


def test_command_stdout_reports_a_failure_by_exit_code_never_by_output(monkeypatch):
    monkeypatch.setattr(
        system.subprocess, "run", lambda c, **k: done(returncode=3, stdout="tok", stderr="tok")
    )
    with pytest.raises(WorklogError) as exc:
        system.command_stdout(["pass", "ado"])
    assert str(exc.value) == "pass exited with 3"


def test_command_stdout_reports_a_timeout(monkeypatch):
    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(system.subprocess, "run", slow)
    with pytest.raises(WorklogError) as exc:
        system.command_stdout(["pass"], 2.5)
    assert str(exc.value) == "pass timed out after 2.5 s"


def test_command_stdout_runs_a_real_command():
    assert system.command_stdout([sys.executable, "-c", "print('tok')"]) == "tok\n"


class _KeyringError(Exception):
    pass


def _fake_keyring(monkeypatch, get_password):
    errors = SimpleNamespace(KeyringError=_KeyringError)
    module = SimpleNamespace(get_password=get_password, errors=errors)
    monkeypatch.setitem(sys.modules, "keyring", module)
    monkeypatch.setitem(sys.modules, "keyring.errors", errors)


def test_keyring_password_asks_the_keyring_for_service_and_user(monkeypatch):
    asked = []

    def get_password(service, user):
        asked.append((service, user))
        return "secret"

    _fake_keyring(monkeypatch, get_password)
    assert system.keyring_password("ado", "me") == "secret"
    assert asked == [("ado", "me")]


def test_keyring_password_reports_a_keyring_failure(monkeypatch):
    def locked(service, user):
        raise _KeyringError("locked")

    _fake_keyring(monkeypatch, locked)
    with pytest.raises(WorklogError) as exc:
        system.keyring_password("ado", "me")
    assert str(exc.value) == "keyring lookup for 'ado' failed: locked"


def test_keyring_password_without_the_package_says_so(monkeypatch):
    monkeypatch.setitem(sys.modules, "keyring", None)
    with pytest.raises(WorklogError) as exc:
        system.keyring_password("ado", "me")
    assert str(exc.value) == (
        "keyring auth needs the keyring package: import of keyring halted; None in sys.modules"
    )


def test_write_atomic_writes_unix_line_endings_on_every_platform(tmp_path, monkeypatch):
    seen = []
    real = Path.write_text

    def spy(self, text, encoding=None, newline=None):
        seen.append((encoding, newline))
        return real(self, text, encoding=encoding, newline=newline)

    monkeypatch.setattr(Path, "write_text", spy)
    write_atomic(tmp_path / "a.md", "x\ny\n")
    assert (seen, (tmp_path / "a.md").read_bytes()) == ([("utf-8", "\n")], b"x\ny\n")


def test_append_text_writes_unix_line_endings_on_every_platform(tmp_path, monkeypatch):
    seen = []
    real = Path.open

    def spy(self, mode="r", *args, **kwargs):
        seen.append((mode, kwargs))
        return real(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy)
    system.append_text(tmp_path / "s" / "a.tsv", "x\n")
    assert seen == [("a", {"encoding": "utf-8", "newline": "\n"})]


class _Replacer:
    """Fails with ``PermissionError`` the first ``failures`` times, then replaces."""

    def __init__(self, failures, error=PermissionError):
        self.failures, self.error, self.calls = failures, error, []

    def __call__(self, src, dst):
        self.calls.append((src, dst))
        if len(self.calls) <= self.failures:
            raise self.error("in use")


def test_replace_retrying_waits_out_a_reader_with_a_growing_pause():
    replace, naps = _Replacer(2), []
    system.replace_retrying(Path("/t"), Path("/d"), replace, naps.append)
    assert (replace.calls, naps) == ([(Path("/t"), Path("/d"))] * 3, [0.05, 0.1])


def test_replace_retrying_gives_up_after_five_attempts_and_raises():
    replace, naps = _Replacer(5), []
    with pytest.raises(PermissionError, match="in use"):
        system.replace_retrying(Path("/t"), Path("/d"), replace, naps.append)
    assert (len(replace.calls), naps) == (5, pytest.approx([0.05, 0.1, 0.15, 0.2]))


def test_replace_retrying_succeeds_on_the_last_attempt():
    replace, naps = _Replacer(4), []
    system.replace_retrying(Path("/t"), Path("/d"), replace, naps.append)
    assert (replace.calls, len(naps)) == ([(Path("/t"), Path("/d"))] * 5, 4)


def test_replace_retrying_raises_other_errors_at_once():
    replace, naps = _Replacer(1, FileNotFoundError), []
    with pytest.raises(FileNotFoundError):
        system.replace_retrying(Path("/t"), Path("/d"), replace, naps.append)
    assert (len(replace.calls), naps) == (1, [])


def test_replace_retrying_replaces_the_file_with_its_defaults(tmp_path):
    (tmp_path / "a").write_text("x")
    system.replace_retrying(tmp_path / "a", tmp_path / "b")
    assert tree(tmp_path) == {"b": "x"}
