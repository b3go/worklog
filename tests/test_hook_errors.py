import datetime as dt

import pytest

from worklog.hook_errors import (
    HOOK_ERROR_LIMIT,
    HOOK_ERROR_MAX_CHARS,
    hook_error_line,
    last_hook_error,
    trimmed_log,
    unseen_hook_error,
)

NOW = dt.datetime(2026, 11, 24, 9, 5, 7)


def test_hook_error_line_is_the_time_the_error_type_and_its_message_on_one_line():
    line = hook_error_line(NOW, ValueError("bad\nthing\n  here"))
    assert line == "2026-11-24 09:05:07 ValueError: bad thing here"


def test_hook_error_line_cuts_a_long_message_at_the_limit():
    message = hook_error_line(NOW, OSError("x" * 1000))[20:]
    assert (len(message), message[:9]) == (HOOK_ERROR_MAX_CHARS, "OSError: ")


def test_trimmed_log_is_none_while_the_log_has_room_for_one_more_line():
    assert trimmed_log(["a"] * (HOOK_ERROR_LIMIT - 1), "new") is None
    assert trimmed_log([], "new") is None


def test_trimmed_log_keeps_the_newest_lines_and_the_new_one_when_full():
    lines = [f"old {n}" for n in range(HOOK_ERROR_LIMIT)]
    text = trimmed_log(lines, "new")
    assert text is not None
    kept = text.splitlines()
    assert (len(kept), kept[0], kept[-2:]) == (
        HOOK_ERROR_LIMIT,
        "old 1",
        [f"old {HOOK_ERROR_LIMIT - 1}", "new"],
    )
    assert text.endswith("new\n")


@pytest.mark.parametrize(
    ("lines", "last"),
    [([], ""), (["", "  "], ""), (["a", "b"], "b"), (["a", "b", "", " "], "b")],
)
def test_last_hook_error_is_the_newest_non_blank_line(lines, last):
    assert last_hook_error(lines) == last


@pytest.mark.parametrize(
    ("lines", "seen", "expected"),
    [
        (["a", "b"], "", "b"),
        (["a", "b"], "a\n", "b"),
        (["a", "b"], "b\n", ""),
        (["a", "b"], "b", ""),
        ([], "", ""),
        ([], "b", ""),
    ],
)
def test_unseen_hook_error_is_the_newest_line_unless_it_was_shown_already(lines, seen, expected):
    assert unseen_hook_error(lines, seen) == expected
