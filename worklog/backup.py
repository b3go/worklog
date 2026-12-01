"""Local backup of the worklog: archive names, which archives to prune and
where the destination comes from. Pure: the environment is a parameter."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from pathlib import Path

from .errors import WorklogError

DEST_ENV = "WORKLOG_BACKUP_DIR"
DEFAULT_KEEP = 7
ARCHIVE_FORMAT = "worklog-%Y%m%d-%H%M%S.tar.gz"
ARCHIVE_NAME = re.compile(r"worklog-\d{8}-\d{6}\.tar\.gz")


class BackupError(WorklogError):
    pass


def archive_name(now: dt.datetime) -> str:
    return now.strftime(ARCHIVE_FORMAT)


def to_prune(names: list[str], keep: int) -> list[str]:
    """The backup archives in ``names`` beyond the ``keep`` newest, newest
    first; other files are never pruned."""
    archives = sorted((n for n in names if ARCHIVE_NAME.fullmatch(n)), reverse=True)
    return archives[keep:]


def resolve_dest(arg: str | None, environ: Mapping[str, str]) -> Path:
    """``--dest`` wins over ``WORKLOG_BACKUP_DIR``; neither set is an error."""
    value = arg or environ.get(DEST_ENV)
    if not value:
        raise BackupError(f"no backup destination: pass --dest DIR or set {DEST_ENV}")
    return Path(value)


def check_keep(keep: int) -> int:
    if keep < 1:
        raise BackupError(f"--keep must be at least 1, got {keep}")
    return keep
