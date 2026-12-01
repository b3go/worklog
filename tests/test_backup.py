import datetime as dt
from pathlib import Path

import pytest

from worklog.backup import (
    BackupError,
    archive_name,
    check_keep,
    resolve_dest,
    to_prune,
)


def test_archive_name_is_the_sortable_timestamp():
    assert archive_name(dt.datetime(2026, 1, 2, 3, 4, 5)) == "worklog-20260102-030405.tar.gz"


def test_to_prune_returns_everything_beyond_the_newest_n_newest_first():
    names = [f"worklog-2026010{d}-000000.tar.gz" for d in (3, 1, 4, 2)]
    assert to_prune(names, 2) == [
        "worklog-20260102-000000.tar.gz",
        "worklog-20260101-000000.tar.gz",
    ]


def test_to_prune_with_no_more_than_n_archives_prunes_nothing():
    assert to_prune(["worklog-20260101-000000.tar.gz"], 1) == []
    assert to_prune([], 1) == []


def test_to_prune_never_touches_other_files():
    names = [
        "notes.txt",
        "worklog-20260101-000000.tar.gz.part",
        "xworklog-20260101-000000.tar.gz",
        "worklog-2026-000000.tar.gz",
        "worklog-20260101-000000.tar.gz",
    ]
    assert to_prune(names, 1) == []


def test_resolve_dest_prefers_the_argument_over_the_environment():
    assert resolve_dest("/a", {"WORKLOG_BACKUP_DIR": "/b"}) == Path("/a")


def test_resolve_dest_falls_back_to_the_environment():
    assert resolve_dest(None, {"WORKLOG_BACKUP_DIR": "/b"}) == Path("/b")
    assert resolve_dest("", {"WORKLOG_BACKUP_DIR": "/b"}) == Path("/b")


@pytest.mark.parametrize("environ", [{}, {"WORKLOG_BACKUP_DIR": ""}])
def test_resolve_dest_without_any_destination_fails_closed(environ):
    with pytest.raises(BackupError) as exc:
        resolve_dest(None, environ)
    assert str(exc.value) == "no backup destination: pass --dest DIR or set WORKLOG_BACKUP_DIR"


def test_check_keep_accepts_one_and_rejects_zero_and_negatives():
    assert check_keep(1) == 1
    for bad in (0, -3):
        with pytest.raises(BackupError) as exc:
            check_keep(bad)
        assert str(exc.value) == f"--keep must be at least 1, got {bad}"
