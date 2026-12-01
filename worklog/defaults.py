"""What the worklog does without a config file: a fresh setup with no
tracker, no turn holds and the data in ``~/worklog``.

Kept apart so that every module can use them without importing ``config``."""

from __future__ import annotations

from pathlib import Path

# The default tracker of a setup without trackers: none.
NO_TRACKER = ""
# The data directory without ``WORKLOG_DATA`` or ``data_dir``, below the home folder.
DEFAULT_DATA_DIR = Path("worklog")
# Finished states of a tracker in a config file that names none: ADO's own.
STANDARD_FINISHED_STATES = frozenset({"Done", "Closed", "Removed", "Resolved"})
# What hook texts and findings tell an agent to run: the CLI on PATH.
CLI = "worklog"
# Where the items live in the data directory, and where closed ones are filed.
ITEMS_DIR = "items"
DONE_DIR = "_done"
# Branches that are never an item's own work branch.
DEFAULT_BRANCHES = ("main", "master")
