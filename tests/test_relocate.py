import sys
from pathlib import Path

import pytest
from conftest import layout_data, native

from worklog.encoding import project_dir_name
from worklog.layout import parse_layout
from worklog.relocate import (
    LiveSession,
    MergeProject,
    MoveDir,
    MoveSession,
    PlanError,
    RepairWorktrees,
    RepointSymlinks,
    RewriteHistory,
    apply_plan,
    build_plan,
    check_plan,
    describe,
    merge_index,
    parse_worktree_list,
)

CLAUDE = Path("/c")
P = CLAUDE / "projects"


# relocate runs on Linux only (it reads /proc), and remap_path matches a
# moved folder's descendants at "/" boundaries, so a worktree nested in a
# moved folder is not remapped under Windows path spelling.
NESTED_REMAP = pytest.mark.skipif(
    sys.platform == "win32", reason="relocate is Linux only: nested paths remap at '/' boundaries"
)


def n(posix: str) -> str:
    """A rooted test path under the layout root as the product spells it here."""
    return str(native(posix))


def project(posix: str) -> str:
    """The Claude project dir name of a rooted test path on this platform."""
    return project_dir_name(n(posix))


class FakeProbe:
    """Strict: answers only for paths it was told about."""

    def __init__(self, existing=(), worktrees=None, mains=None, memory=None, prunable=()):
        self.existing = {Path(p) for p in existing}
        self.prunable = {Path(p) for p in prunable}
        self.worktrees = {Path(k): [Path(v) for v in vs] for k, vs in (worktrees or {}).items()}
        self.mains = {Path(k): (Path(v) if v else None) for k, v in (mains or {}).items()}
        self.memory = {Path(k): v for k, v in (memory or {}).items()}

    def exists(self, path):
        return path in self.existing

    def linked_worktrees(self, main):
        return [(p, p in self.prunable) for p in self.worktrees[main]]

    def worktree_main(self, worktree):
        return self.mains[worktree]

    def memory_files(self, memory_dir):
        return self.memory.get(memory_dir, {})


def _probe(**kwargs):
    defaults = {
        "existing": [
            P / project(n("/src/repos/app-manifests")),
            P / project(n("/src/microk8s")),
            n("/src/repos/app-manifests"),
            n("/src/repos/app-manifests-obs"),
            n("/src/k8s-admin"),
        ],
        "worktrees": {
            n("/src/repos/app-manifests"): [
                n("/src/repos/app-manifests-obs"),
                n("/src/repos/app-manifests/.claude/worktrees/agent-1"),
            ],
            n("/src/k8s-admin"): [],
        },
        "mains": {n("/src/repos/app-manifests-obs"): n("/src/repos/app-manifests")},
    }
    defaults.update(kwargs)
    return FakeProbe(**defaults)


@NESTED_REMAP
def test_build_plan_moves_repairs_and_merges_one_group():
    plan = build_plan(parse_layout(layout_data()), ["gitops"], CLAUDE, _probe())
    target = P / project(n("/src/gitops"))
    assert plan == [
        MoveDir(
            native("/src/repos/app-manifests-obs"),
            native("/src/gitops/worktrees/app-manifests--obs"),
        ),
        MoveDir(native("/src/repos/app-manifests"), native("/src/gitops/app-manifests")),
        MoveDir(native("/src/k8s-admin"), native("/src/gitops/k8s-admin")),
        RepairWorktrees(
            native("/src/gitops/app-manifests"),
            (
                native("/src/gitops/app-manifests/.claude/worktrees/agent-1"),
                native("/src/gitops/worktrees/app-manifests--obs"),
            ),
        ),
        MergeProject(
            native("/src/repos/app-manifests"), P / project(n("/src/repos/app-manifests")), target
        ),
        MergeProject(native("/src/microk8s"), P / project(n("/src/microk8s")), target),
        MoveSession("abc", P / project(n("/src")), target),
        RewriteHistory(
            CLAUDE / "history.jsonl",
            (
                (n("/src/repos/app-manifests-obs"), n("/src/gitops")),
                (n("/src/repos/app-manifests"), n("/src/gitops")),
                (n("/src/k8s-admin"), n("/src/gitops")),
            ),
            ((n("/src/microk8s"), n("/src/gitops")),),
        ),
        RepointSymlinks(
            CLAUDE / "skills",
            (
                (n("/src/repos/app-manifests-obs"), n("/src/gitops/worktrees/app-manifests--obs")),
                (n("/src/repos/app-manifests"), n("/src/gitops/app-manifests")),
                (n("/src/k8s-admin"), n("/src/gitops/k8s-admin")),
            ),
        ),
    ]


def test_moving_only_a_worktree_repairs_it_from_its_unmoved_main():
    data = layout_data()
    data["groups"]["tooling"]["worktrees"] = {"wt": "wt"}
    probe = FakeProbe(
        existing=[n("/src/wt"), n("/src/agent-skills")],
        worktrees={n("/src/agent-skills"): []},
        mains={n("/src/wt"): n("/src/main")},
    )
    plan = build_plan(parse_layout(data), ["tooling"], CLAUDE, probe)
    assert RepairWorktrees(native("/src/main"), (native("/src/tooling/worktrees/wt"),)) in plan


def test_archive_only_plan_moves_folders_and_repoints_without_history():
    probe = FakeProbe(existing=[n("/src/devops/ArgoCD")], worktrees={n("/src/devops/ArgoCD"): []})
    plan = build_plan(parse_layout(layout_data()), [], CLAUDE, probe, include_archive=True)
    assert plan == [
        MoveDir(native("/src/devops/ArgoCD"), native("/src/_archive/ArgoCD")),
        RepointSymlinks(CLAUDE / "skills", ((n("/src/devops/ArgoCD"), n("/src/_archive/ArgoCD")),)),
    ]


def test_empty_plan_has_no_actions():
    assert build_plan(parse_layout(layout_data()), [], CLAUDE, FakeProbe()) == []


def test_build_plan_rejects_unknown_groups_and_fake_worktrees():
    layout = parse_layout(layout_data())
    with pytest.raises(PlanError, match=r"unknown groups \['nope'\]"):
        build_plan(layout, ["nope"], CLAUDE, FakeProbe())
    probe = _probe(mains={n("/src/repos/app-manifests-obs"): None})
    with pytest.raises(PlanError, match="is listed as a worktree but is not one"):
        build_plan(layout, ["gitops"], CLAUDE, probe)


def test_check_plan_accepts_a_clean_plan():
    move = MoveDir(Path("/a"), Path("/b"))
    assert check_plan([move], FakeProbe(existing=["/a"]), []) == []


def test_check_plan_reports_every_problem():
    plan = [
        MoveDir(Path("/a"), Path("/b")),
        MoveDir(Path("/c"), Path("/d")),
        MergeProject(Path("/m"), P / "-m", P / "-g"),
        MoveSession("s1", P / "-x", P / "-g"),
        MoveSession("s2", P / "-x", P / "-g"),
    ]
    probe = FakeProbe(existing=["/c", "/d", P / "-x" / "s2.jsonl"])
    live = [
        LiveSession("busy", Path("/c/sub")),
        LiveSession("here", Path("/m")),
        LiveSession("s2", Path("/elsewhere")),
    ]
    assert check_plan(plan, probe, live) == [
        f"missing: {Path('/a')}",
        f"already exists: {Path('/d')}",
        f"session here is running in {Path('/m')}; exit it first",
        f"missing transcript: s1 in {P / '-x'}",
        "session s2 is running; exit it first",
    ]


def test_check_plan_finds_memory_conflicts_but_allows_identical_files_and_indexes():
    plan = [
        MergeProject(Path("/a"), P / "-a", P / "-g"),
        MergeProject(Path("/b"), P / "-b", P / "-g"),
    ]
    probe = FakeProbe(
        memory={
            P / "-g" / "memory": {"MEMORY.md": b"g", "same.md": b"1"},
            P / "-a" / "memory": {"MEMORY.md": b"a", "same.md": b"1", "x.md": b"a"},
            P / "-b" / "memory": {"MEMORY.md": b"b", "x.md": b"b"},
        }
    )
    assert check_plan(plan, probe, []) == [f"memory conflict: x.md in {P / '-b'} and {P / '-a'}"]


def test_describe_has_one_line_per_action_type():
    lines = [
        describe(MoveDir(Path("/a"), Path("/b"))),
        describe(RepairWorktrees(Path("/m"), (Path("/w1"), Path("/w2")))),
        describe(MergeProject(Path("/a"), P / "-a", P / "-g")),
        describe(MoveSession("s", P / "-a", P / "-g")),
        describe(RewriteHistory(Path("/h"), (("a", "b"),))),
        describe(RepointSymlinks(Path("/s"), (("a", "b"), ("c", "d")))),
    ]
    assert lines == [
        f"move      {Path('/a')} -> {Path('/b')}",
        f"repair    {Path('/m')}: {Path('/w1')} {Path('/w2')}",
        "sessions  -a -> -g",
        "session   s: -a -> -g",
        f"history   {Path('/h')} (1 project paths)",
        f"symlinks  {Path('/s')} (2 moved paths)",
    ]


class RecordingOps:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def _record(self, name, *args):
        if name == self.fail_on:
            raise OSError("disk full")
        self.calls.append((name, *args))

    def move_dir(self, src, dst):
        self._record("move_dir", src, dst)

    def repair_worktrees(self, main, worktrees):
        self._record("repair_worktrees", main, worktrees)

    def merge_project(self, src, dst):
        self._record("merge_project", src, dst)

    def move_session(self, session_id, src_dir, dst_dir):
        self._record("move_session", session_id, src_dir, dst_dir)

    def rewrite_history(self, file, moves, exact):
        self._record("rewrite_history", file, moves, exact)
        return 3

    def repoint_symlinks(self, directory, moves):
        self._record("repoint_symlinks", directory, moves)
        return 2


PLAN = [
    MoveDir(Path("/a"), Path("/b")),
    RepairWorktrees(Path("/b"), (Path("/w"),)),
    MergeProject(Path("/a"), P / "-a", P / "-g"),
    MoveSession("s", P / "-x", P / "-g"),
    RewriteHistory(Path("/h"), (("/a", "/g"),), (("/p", "/g"),)),
    RepointSymlinks(Path("/s"), (("/a", "/b"),)),
]


def test_apply_plan_runs_actions_in_order_and_reports_counts():
    ops, lines = RecordingOps(), []
    assert apply_plan(PLAN, ops, lines.append) is True
    assert ops.calls == [
        ("move_dir", Path("/a"), Path("/b")),
        ("repair_worktrees", Path("/b"), (Path("/w"),)),
        ("merge_project", P / "-a", P / "-g"),
        ("move_session", "s", P / "-x", P / "-g"),
        ("rewrite_history", Path("/h"), {"/a": "/g"}, {"/p": "/g"}),
        ("repoint_symlinks", Path("/s"), {"/a": "/b"}),
    ]
    assert lines[4:] == [
        f"history   {Path('/h')} (2 project paths): 3 entries rewritten",
        f"symlinks  {Path('/s')} (1 moved paths): 2 links repointed",
    ]
    assert lines[0] == f"move      {Path('/a')} -> {Path('/b')}"


def test_apply_plan_stops_at_the_first_failure():
    ops, lines = RecordingOps(fail_on="merge_project"), []
    assert apply_plan(PLAN, ops, lines.append) is False
    assert [c[0] for c in ops.calls] == ["move_dir", "repair_worktrees"]
    assert lines[-1] == "FAILED    sessions  -a -> -g: disk full"


def test_stale_worktree_entries_not_moved_by_the_plan_are_left_out_of_repairs():
    probe = _probe(prunable=["/tmp/scratch"])
    probe.worktrees[native("/src/k8s-admin")] = [Path("/tmp/scratch")]
    plan = build_plan(parse_layout(layout_data()), ["gitops"], CLAUDE, probe)
    repairs = [a for a in plan if isinstance(a, RepairWorktrees)]
    assert [r.main for r in repairs] == [native("/src/gitops/app-manifests")]


@NESTED_REMAP
def test_rerun_after_the_moves_plans_the_repairs_from_the_new_locations():
    probe = _probe(
        existing=[
            n("/src/gitops/app-manifests"),
            n("/src/gitops/worktrees/app-manifests--obs"),
            n("/src/gitops/k8s-admin"),
            n("/src/gitops/app-manifests/.claude/worktrees/agent-1"),
        ],
        worktrees={
            n("/src/gitops/app-manifests"): [
                n("/src/repos/app-manifests-obs"),
                n("/src/repos/app-manifests/.claude/worktrees/agent-1"),
            ],
            n("/src/gitops/k8s-admin"): [],
        },
        mains={n("/src/gitops/worktrees/app-manifests--obs"): n("/src/repos/app-manifests")},
        prunable=[
            n("/src/repos/app-manifests-obs"),
            n("/src/repos/app-manifests/.claude/worktrees/agent-1"),
        ],
    )
    plan = build_plan(parse_layout(layout_data()), ["gitops"], CLAUDE, probe)
    assert (
        RepairWorktrees(
            native("/src/gitops/app-manifests"),
            (
                native("/src/gitops/app-manifests/.claude/worktrees/agent-1"),
                native("/src/gitops/worktrees/app-manifests--obs"),
            ),
        )
        in plan
    )
    moves = [a for a in plan if isinstance(a, MoveDir)]
    assert check_plan(moves, probe, []) == []


def test_check_plan_accepts_a_session_that_already_moved():
    action = MoveSession("s1", P / "-x", P / "-g")
    assert check_plan([action], FakeProbe(existing=[P / "-g" / "s1.jsonl"]), []) == []


def test_check_plan_refuses_repairs_of_paths_that_will_not_exist():
    plan = [
        MoveDir(Path("/old/main"), Path("/new/main")),
        RepairWorktrees(Path("/new/main"), (Path("/new/main/.wt/a"), Path("/gone"))),
    ]
    probe = FakeProbe(existing=["/old/main", "/old/main/.wt/a"])
    assert check_plan(plan, probe, []) == [f"worktree to repair does not exist: {Path('/gone')}"]


def test_check_plan_names_any_process_working_inside_a_moved_folder():
    plan = [MoveDir(Path("/a"), Path("/b"))]
    live = [LiveSession("", Path("/a/x"), "process 42 (bash)")]
    assert check_plan(plan, FakeProbe(existing=["/a"]), live) == [
        f"process 42 (bash) is running in {Path('/a/x')}; exit it first"
    ]


@NESTED_REMAP
def test_a_stale_entry_listed_before_a_live_worktree_does_not_hide_the_live_one():
    probe = _probe(prunable=["/tmp/scratch"])
    probe.worktrees[native("/src/k8s-admin")] = [
        Path("/tmp/scratch"),
        native("/src/k8s-admin/.claude/worktrees/a"),
    ]
    plan = build_plan(parse_layout(layout_data()), ["gitops"], CLAUDE, probe)
    repairs = [a for a in plan if isinstance(a, RepairWorktrees)]
    assert repairs == [
        RepairWorktrees(
            native("/src/gitops/app-manifests"),
            (
                native("/src/gitops/app-manifests/.claude/worktrees/agent-1"),
                native("/src/gitops/worktrees/app-manifests--obs"),
            ),
        ),
        RepairWorktrees(
            native("/src/gitops/k8s-admin"), (native("/src/gitops/k8s-admin/.claude/worktrees/a"),)
        ),
    ]


def _two_group_probe():
    probe = _probe()
    probe.existing |= {native("/src/agent-skills"), native("/src/wt")}
    probe.worktrees[native("/src/agent-skills")] = []
    probe.mains[native("/src/wt")] = native("/src/main")
    return probe


def _two_group_layout():
    data = layout_data()
    data["groups"]["tooling"]["worktrees"] = {"wt": "wt"}
    data["groups"]["tooling"]["projects"] = ["tproj"]
    return parse_layout(data)


@NESTED_REMAP
def test_a_repo_entry_does_not_stop_the_repairs_of_worktrees_listed_after_it():
    plan = build_plan(_two_group_layout(), ["gitops", "tooling"], CLAUDE, _two_group_probe())
    repairs = [a for a in plan if isinstance(a, RepairWorktrees)]
    assert repairs == [
        RepairWorktrees(
            native("/src/gitops/app-manifests"),
            (
                native("/src/gitops/app-manifests/.claude/worktrees/agent-1"),
                native("/src/gitops/worktrees/app-manifests--obs"),
            ),
        ),
        RepairWorktrees(native("/src/main"), (native("/src/tooling/worktrees/wt"),)),
    ]


def test_history_rewrite_for_two_groups_holds_both_groups_moves_and_exact_entries():
    plan = build_plan(_two_group_layout(), ["gitops", "tooling"], CLAUDE, _two_group_probe())
    rewrites = [a for a in plan if isinstance(a, RewriteHistory)]
    assert rewrites == [
        RewriteHistory(
            CLAUDE / "history.jsonl",
            (
                (n("/src/repos/app-manifests-obs"), n("/src/gitops")),
                (n("/src/repos/app-manifests"), n("/src/gitops")),
                (n("/src/k8s-admin"), n("/src/gitops")),
                (n("/src/wt"), n("/src/tooling")),
                (n("/src/agent-skills"), n("/src/tooling")),
            ),
            ((n("/src/microk8s"), n("/src/gitops")), (n("/src/tproj"), n("/src/tooling"))),
        )
    ]


def test_including_the_archive_keeps_the_moves_of_the_requested_groups():
    probe = _probe()
    probe.existing.add(native("/src/devops/ArgoCD"))
    probe.worktrees[native("/src/devops/ArgoCD")] = []
    plan = build_plan(parse_layout(layout_data()), ["gitops"], CLAUDE, probe, include_archive=True)
    assert [a for a in plan if isinstance(a, MoveDir)] == [
        MoveDir(
            native("/src/repos/app-manifests-obs"),
            native("/src/gitops/worktrees/app-manifests--obs"),
        ),
        MoveDir(native("/src/repos/app-manifests"), native("/src/gitops/app-manifests")),
        MoveDir(native("/src/k8s-admin"), native("/src/gitops/k8s-admin")),
        MoveDir(native("/src/devops/ArgoCD"), native("/src/_archive/ArgoCD")),
    ]
    assert plan[-1] == RepointSymlinks(
        CLAUDE / "skills",
        (
            (n("/src/repos/app-manifests-obs"), n("/src/gitops/worktrees/app-manifests--obs")),
            (n("/src/repos/app-manifests"), n("/src/gitops/app-manifests")),
            (n("/src/k8s-admin"), n("/src/gitops/k8s-admin")),
            (n("/src/devops/ArgoCD"), n("/src/_archive/ArgoCD")),
        ),
    )


def test_check_plan_ignores_a_live_session_under_the_old_path_of_an_already_moved_dir():
    plan = [MoveDir(Path("/a"), Path("/b"))]
    live = [LiveSession("s", Path("/a/x"))]
    assert check_plan(plan, FakeProbe(existing=["/b"]), live) == []


def test_check_plan_does_not_report_a_repair_path_that_exists_now_but_not_at_its_old_place():
    plan = [
        MoveDir(Path("/old/main"), Path("/new/main")),
        RepairWorktrees(Path("/new/main"), (Path("/new/main/.wt/a"),)),
    ]
    probe = FakeProbe(existing=["/new/main", "/new/main/.wt/a"])
    assert check_plan(plan, probe, []) == []


def test_check_plan_keeps_checking_repairs_after_an_earlier_error():
    plan = [
        MoveDir(Path("/a"), Path("/b")),
        RepairWorktrees(Path("/m"), (Path("/w"),)),
    ]
    assert check_plan(plan, FakeProbe(existing=["/m"]), []) == [
        f"missing: {Path('/a')}",
        f"worktree to repair does not exist: {Path('/w')}",
    ]


def test_memory_conflicts_are_found_after_a_move_action_in_the_plan():
    plan = [
        MoveDir(Path("/x"), Path("/y")),
        MergeProject(Path("/a"), P / "-a", P / "-g"),
        MergeProject(Path("/b"), P / "-b", P / "-g"),
    ]
    probe = FakeProbe(
        existing=["/x"],
        memory={
            P / "-a" / "memory": {"x.md": b"a"},
            P / "-b" / "memory": {"x.md": b"b"},
        },
    )
    assert check_plan(plan, probe, []) == [f"memory conflict: x.md in {P / '-b'} and {P / '-a'}"]


def test_same_memory_file_name_with_different_content_is_fine_in_different_targets():
    plan = [
        MergeProject(Path("/a"), P / "-a", P / "-g1"),
        MergeProject(Path("/b"), P / "-b", P / "-g2"),
    ]
    probe = FakeProbe(
        memory={
            P / "-a" / "memory": {"x.md": b"a"},
            P / "-b" / "memory": {"x.md": b"b"},
        }
    )
    assert check_plan(plan, probe, []) == []


def test_memory_already_in_the_target_conflicts_with_a_different_source_file():
    plan = [MergeProject(Path("/a"), P / "-a", P / "-g")]
    probe = FakeProbe(
        memory={
            P / "-g" / "memory": {"x.md": b"in-target"},
            P / "-a" / "memory": {"x.md": b"from-source"},
        }
    )
    assert check_plan(plan, probe, []) == [f"memory conflict: x.md in {P / '-a'} and {P / '-g'}"]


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
