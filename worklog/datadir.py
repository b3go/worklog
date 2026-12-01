"""Where the worklog data lives: ``$WORKLOG_DATA``, ``data_dir`` or ``~/worklog``."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from .defaults import CLI, DEFAULT_DATA_DIR
from .errors import WorklogError

DATA_ENV = "WORKLOG_DATA"
ITEMS_DIR = "items"


class DataDirError(WorklogError):
    """The worklog data directory is missing or is not a worklog."""


def data_dir_candidate(
    environ: Mapping[str, str], configured: Path | None, home: Path
) -> tuple[Path, str]:
    """The data directory and how it was chosen: ``$WORKLOG_DATA``, else
    ``data_dir`` from the config file, else ``~/worklog``."""
    from_env = environ.get(DATA_ENV)
    if from_env:
        return Path(from_env), f"{DATA_ENV}={from_env}"
    if configured is not None:
        return configured, f"data_dir {configured}"
    default = home / DEFAULT_DATA_DIR
    return default, f"the default data dir {default}"


def resolve_data_dir(
    environ: Mapping[str, str],
    is_data_dir: Callable[[Path], bool],
    configured: Path | None,
    home: Path,
) -> Path:
    """The data directory, which must hold ``items/``; fails closed otherwise."""
    data, name = data_dir_candidate(environ, configured, home)
    if not is_data_dir(data):
        raise DataDirError(f"{name} has no {ITEMS_DIR}/ folder; run `{CLI} init` to create it")
    return data
