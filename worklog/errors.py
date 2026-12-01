"""The exceptions worklog raises on purpose.

Every failure a command or hook can report to the user is a
``WorklogError``; the commands and the hooks catch that base (and
``OSError`` where the disk can fail) and never a tuple of builtin types.
"""

from __future__ import annotations


class WorklogError(Exception):
    """A failure worklog reports instead of crashing on."""


class GitError(WorklogError):
    """A git call failed, timed out or git is missing."""
