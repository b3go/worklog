from pathlib import Path

import pytest

from worklog.datadir import DataDirError, data_dir_candidate, resolve_data_dir

HOME = Path("/home/u")


@pytest.mark.parametrize(
    ("environ", "configured", "expected"),
    [
        ({"WORKLOG_DATA": "/env"}, Path("/cfg"), (Path("/env"), "WORKLOG_DATA=/env")),
        ({"WORKLOG_DATA": ""}, Path("/cfg"), (Path("/cfg"), f"data_dir {Path('/cfg')}")),
        ({}, None, (HOME / "worklog", f"the default data dir {HOME / 'worklog'}")),
    ],
)
def test_the_candidate_is_the_environment_then_the_config_then_home_worklog(
    environ, configured, expected
):
    assert data_dir_candidate(environ, configured, HOME) == expected


def test_resolve_data_dir_returns_a_directory_that_holds_items():
    seen = []

    def is_data_dir(path):
        seen.append(path)
        return True

    assert resolve_data_dir({}, is_data_dir, Path("/cfg"), HOME) == Path("/cfg")
    assert seen == [Path("/cfg")]


def test_resolve_data_dir_fails_closed_and_names_init():
    with pytest.raises(DataDirError) as exc:
        resolve_data_dir({"WORKLOG_DATA": "/x"}, lambda path: False, None, HOME)
    assert str(exc.value) == "WORKLOG_DATA=/x has no items/ folder; run `worklog init` to create it"
