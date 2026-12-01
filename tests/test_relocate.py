from pathlib import Path

import pytest
from conftest import layout_data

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
)

CLAUDE = Path("/c")
P = CLAUDE / "projects"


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
            P / "-src-repos-app-manifests",
            P / "-src-microk8s",
            "/src/repos/app-manifests",
            "/src/repos/app-manifests-obs",
            "/src/k8s-admin",
        ],
        "worktrees": {
            "/src/repos/app-manifests": [
                "/src/repos/app-manifests-obs",
                "/src/repos/app-manifests/.claude/worktrees/agent-1",
            ],
            "/src/k8s-admin": [],
        },
        "mains": {"/src/repos/app-manifests-obs": "/src/repos/app-manifests"},
    }
    defaults.update(kwargs)
    return FakeProbe(**defaults)


def test_build_plan_moves_repairs_and_merges_one_group():
    plan = build_plan(parse_layout(layout_data()), ["gitops"], CLAUDE, _probe())
    target = P / "-src-gitops"
    assert plan == [
        MoveDir(
            Path("/src/repos/app-manifests-obs"), Path("/src/gitops/worktrees/app-manifests--obs")
        ),
        MoveDir(Path("/src/repos/app-manifests"), Path("/src/gitops/app-manifests")),
        MoveDir(Path("/src/k8s-admin"), Path("/src/gitops/k8s-admin")),
        RepairWorktrees(
            Path("/src/gitops/app-manifests"),
            (
                Path("/src/gitops/app-manifests/.claude/worktrees/agent-1"),
                Path("/src/gitops/worktrees/app-manifests--obs"),
            ),
        ),
        MergeProject(Path("/src/repos/app-manifests"), P / "-src-repos-app-manifests", target),
        MergeProject(Path("/src/microk8s"), P / "-src-microk8s", target),
        MoveSession("abc", P / "-src", target),
        RewriteHistory(
            CLAUDE / "history.jsonl",
            (
                ("/src/repos/app-manifests-obs", "/src/gitops"),
                ("/src/repos/app-manifests", "/src/gitops"),
                ("/src/k8s-admin", "/src/gitops"),
            ),
            (("/src/microk8s", "/src/gitops"),),
        ),
        RepointSymlinks(
            CLAUDE / "skills",
            (
                ("/src/repos/app-manifests-obs", "/src/gitops/worktrees/app-manifests--obs"),
                ("/src/repos/app-manifests", "/src/gitops/app-manifests"),
                ("/src/k8s-admin", "/src/gitops/k8s-admin"),
            ),
        ),
    ]


def test_moving_only_a_worktree_repairs_it_from_its_unmoved_main():
    data = layout_data()
    data["groups"]["tooling"]["worktrees"] = {"wt": "wt"}
    probe = FakeProbe(
        existing=["/src/wt", "/src/agent-skills"],
        worktrees={"/src/agent-skills": []},
        mains={"/src/wt": "/src/main"},
    )
    plan = build_plan(parse_layout(data), ["tooling"], CLAUDE, probe)
    assert RepairWorktrees(Path("/src/main"), (Path("/src/tooling/worktrees/wt"),)) in plan


def test_archive_only_plan_moves_folders_and_repoints_without_history():
    probe = FakeProbe(existing=["/src/devops/ArgoCD"], worktrees={"/src/devops/ArgoCD": []})
    plan = build_plan(parse_layout(layout_data()), [], CLAUDE, probe, include_archive=True)
    assert plan == [
        MoveDir(Path("/src/devops/ArgoCD"), Path("/src/_archive/ArgoCD")),
        RepointSymlinks(CLAUDE / "skills", (("/src/devops/ArgoCD", "/src/_archive/ArgoCD"),)),
    ]


def test_empty_plan_has_no_actions():
    assert build_plan(parse_layout(layout_data()), [], CLAUDE, FakeProbe()) == []


def test_build_plan_rejects_unknown_groups_and_fake_worktrees():
    layout = parse_layout(layout_data())
    with pytest.raises(PlanError, match=r"unknown groups \['nope'\]"):
        build_plan(layout, ["nope"], CLAUDE, FakeProbe())
    probe = _probe(mains={"/src/repos/app-manifests-obs": None})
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
        "missing: /a",
        "already exists: /d",
        "session here is running in /m; exit it first",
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
        "move      /a -> /b",
        "repair    /m: /w1 /w2",
        "sessions  -a -> -g",
        "session   s: -a -> -g",
        "history   /h (1 project paths)",
        "symlinks  /s (2 moved paths)",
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
        "history   /h (2 project paths): 3 entries rewritten",
        "symlinks  /s (1 moved paths): 2 links repointed",
    ]
    assert lines[0] == "move      /a -> /b"


def test_apply_plan_stops_at_the_first_failure():
    ops, lines = RecordingOps(fail_on="merge_project"), []
    assert apply_plan(PLAN, ops, lines.append) is False
    assert [c[0] for c in ops.calls] == ["move_dir", "repair_worktrees"]
    assert lines[-1] == "FAILED    sessions  -a -> -g: disk full"


def test_stale_worktree_entries_not_moved_by_the_plan_are_left_out_of_repairs():
    probe = _probe(prunable=["/tmp/scratch"])
    probe.worktrees[Path("/src/k8s-admin")] = [Path("/tmp/scratch")]
    plan = build_plan(parse_layout(layout_data()), ["gitops"], CLAUDE, probe)
    repairs = [a for a in plan if isinstance(a, RepairWorktrees)]
    assert [r.main for r in repairs] == [Path("/src/gitops/app-manifests")]


def test_rerun_after_the_moves_plans_the_repairs_from_the_new_locations():
    probe = _probe(
        existing=[
            "/src/gitops/app-manifests",
            "/src/gitops/worktrees/app-manifests--obs",
            "/src/gitops/k8s-admin",
            "/src/gitops/app-manifests/.claude/worktrees/agent-1",
        ],
        worktrees={
            "/src/gitops/app-manifests": [
                "/src/repos/app-manifests-obs",
                "/src/repos/app-manifests/.claude/worktrees/agent-1",
            ],
            "/src/gitops/k8s-admin": [],
        },
        mains={"/src/gitops/worktrees/app-manifests--obs": "/src/repos/app-manifests"},
        prunable=[
            "/src/repos/app-manifests-obs",
            "/src/repos/app-manifests/.claude/worktrees/agent-1",
        ],
    )
    plan = build_plan(parse_layout(layout_data()), ["gitops"], CLAUDE, probe)
    assert (
        RepairWorktrees(
            Path("/src/gitops/app-manifests"),
            (
                Path("/src/gitops/app-manifests/.claude/worktrees/agent-1"),
                Path("/src/gitops/worktrees/app-manifests--obs"),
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
    assert check_plan(plan, probe, []) == ["worktree to repair does not exist: /gone"]


def test_check_plan_names_any_process_working_inside_a_moved_folder():
    plan = [MoveDir(Path("/a"), Path("/b"))]
    live = [LiveSession("", Path("/a/x"), "process 42 (bash)")]
    assert check_plan(plan, FakeProbe(existing=["/a"]), live) == [
        "process 42 (bash) is running in /a/x; exit it first"
    ]


def test_a_stale_entry_listed_before_a_live_worktree_does_not_hide_the_live_one():
    probe = _probe(prunable=["/tmp/scratch"])
    probe.worktrees[Path("/src/k8s-admin")] = [
        Path("/tmp/scratch"),
        Path("/src/k8s-admin/.claude/worktrees/a"),
    ]
    plan = build_plan(parse_layout(layout_data()), ["gitops"], CLAUDE, probe)
    repairs = [a for a in plan if isinstance(a, RepairWorktrees)]
    assert repairs == [
        RepairWorktrees(
            Path("/src/gitops/app-manifests"),
            (
                Path("/src/gitops/app-manifests/.claude/worktrees/agent-1"),
                Path("/src/gitops/worktrees/app-manifests--obs"),
            ),
        ),
        RepairWorktrees(
            Path("/src/gitops/k8s-admin"), (Path("/src/gitops/k8s-admin/.claude/worktrees/a"),)
        ),
    ]


def _two_group_probe():
    probe = _probe()
    probe.existing |= {Path("/src/agent-skills"), Path("/src/wt")}
    probe.worktrees[Path("/src/agent-skills")] = []
    probe.mains[Path("/src/wt")] = Path("/src/main")
    return probe


def _two_group_layout():
    data = layout_data()
    data["groups"]["tooling"]["worktrees"] = {"wt": "wt"}
    data["groups"]["tooling"]["projects"] = ["tproj"]
    return parse_layout(data)


def test_a_repo_entry_does_not_stop_the_repairs_of_worktrees_listed_after_it():
    plan = build_plan(_two_group_layout(), ["gitops", "tooling"], CLAUDE, _two_group_probe())
    repairs = [a for a in plan if isinstance(a, RepairWorktrees)]
    assert repairs == [
        RepairWorktrees(
            Path("/src/gitops/app-manifests"),
            (
                Path("/src/gitops/app-manifests/.claude/worktrees/agent-1"),
                Path("/src/gitops/worktrees/app-manifests--obs"),
            ),
        ),
        RepairWorktrees(Path("/src/main"), (Path("/src/tooling/worktrees/wt"),)),
    ]


def test_history_rewrite_for_two_groups_holds_both_groups_moves_and_exact_entries():
    plan = build_plan(_two_group_layout(), ["gitops", "tooling"], CLAUDE, _two_group_probe())
    rewrites = [a for a in plan if isinstance(a, RewriteHistory)]
    assert rewrites == [
        RewriteHistory(
            CLAUDE / "history.jsonl",
            (
                ("/src/repos/app-manifests-obs", "/src/gitops"),
                ("/src/repos/app-manifests", "/src/gitops"),
                ("/src/k8s-admin", "/src/gitops"),
                ("/src/wt", "/src/tooling"),
                ("/src/agent-skills", "/src/tooling"),
            ),
            (("/src/microk8s", "/src/gitops"), ("/src/tproj", "/src/tooling")),
        )
    ]


def test_including_the_archive_keeps_the_moves_of_the_requested_groups():
    probe = _probe()
    probe.existing.add(Path("/src/devops/ArgoCD"))
    probe.worktrees[Path("/src/devops/ArgoCD")] = []
    plan = build_plan(parse_layout(layout_data()), ["gitops"], CLAUDE, probe, include_archive=True)
    assert [a for a in plan if isinstance(a, MoveDir)] == [
        MoveDir(
            Path("/src/repos/app-manifests-obs"), Path("/src/gitops/worktrees/app-manifests--obs")
        ),
        MoveDir(Path("/src/repos/app-manifests"), Path("/src/gitops/app-manifests")),
        MoveDir(Path("/src/k8s-admin"), Path("/src/gitops/k8s-admin")),
        MoveDir(Path("/src/devops/ArgoCD"), Path("/src/_archive/ArgoCD")),
    ]
    assert plan[-1] == RepointSymlinks(
        CLAUDE / "skills",
        (
            ("/src/repos/app-manifests-obs", "/src/gitops/worktrees/app-manifests--obs"),
            ("/src/repos/app-manifests", "/src/gitops/app-manifests"),
            ("/src/k8s-admin", "/src/gitops/k8s-admin"),
            ("/src/devops/ArgoCD", "/src/_archive/ArgoCD"),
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
        "missing: /a",
        "worktree to repair does not exist: /w",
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
