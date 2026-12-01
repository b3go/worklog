"""The Stop hook never fails a turn, so it keeps its errors where the next
SessionStart and ``doctor`` can find them: ``.state/hook-errors.log``, one
line per error. This module only formats and reads; ``cli`` writes."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from pathlib import Path

HOOK_ERRORS_FILE = Path(".state/hook-errors.log")
# The last error SessionStart showed, so each is shown once.
HOOK_ERRORS_SEEN = Path(".state/hook-errors.seen")
# The log keeps at most this many lines, the newest ones.
HOOK_ERROR_LIMIT = 100
HOOK_ERROR_MAX_CHARS = 300
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def hook_error_line(now: dt.datetime, exc: BaseException) -> str:
    """One log line, without its newline: the time, the error's type and
    message on a single line, cut at ``HOOK_ERROR_MAX_CHARS``."""
    message = " ".join(f"{type(exc).__name__}: {exc}".split())
    return f"{now.strftime(TIME_FORMAT)} {message[:HOOK_ERROR_MAX_CHARS]}"


def trimmed_log(lines: Sequence[str], entry: str) -> str | None:
    """The whole log with ``entry`` added and only the newest
    ``HOOK_ERROR_LIMIT`` lines kept, when the log is full; ``None`` while
    ``entry`` can simply be appended."""
    if len(lines) < HOOK_ERROR_LIMIT:
        return None
    kept = [*lines[-(HOOK_ERROR_LIMIT - 1) :], entry]
    return "".join(f"{line}\n" for line in kept)


def last_hook_error(lines: Sequence[str]) -> str:
    """The newest log line, ``""`` for an empty log."""
    return next((line for line in reversed(lines) if line.strip()), "")


def unseen_hook_error(lines: Sequence[str], seen: str) -> str:
    """The newest log line unless ``seen`` (the text of the marker file) is
    that line already; ``""`` when there is nothing new."""
    last = last_hook_error(lines)
    return "" if last == seen.strip() else last
