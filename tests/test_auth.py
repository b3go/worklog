import io
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

from worklog.auth import (
    AuthIO,
    BasicSession,
    BearerSession,
    JsonResponse,
    open_session,
    python_session,
    token,
)
from worklog.config import CommandAuth, EnvAuth, FirstAuth, KeyringAuth, PythonAuth, Tracker
from worklog.errors import WorklogError
from worklog.trackers.base import TrackerError

URL = "https://ado.example.com/Coll/_apis/wit/workitems"
# base64 of ":secret"
BASIC = "Basic OnNlY3JldA=="


def _forbidden(*args, **kwargs):
    raise AssertionError(f"unexpected call {args} {kwargs}")


def _io(**changes) -> AuthIO:
    """Every effect fails the test unless the test provides it."""
    fields = {
        "urlopen": _forbidden,
        "environ": {},
        "run_command": _forbidden,
        "keyring_password": _forbidden,
        "sys_path": [],
        "import_module": _forbidden,
    }
    return AuthIO(**{**fields, **changes})


class _Answer:
    def __init__(self, status, body):
        self.status = status
        self._body = body
        self.closed = False

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True


class _Opener:
    """Records each request and answers from a list, in order."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _request_shape(request):
    return (
        request.full_url,
        request.get_method(),
        request.headers,
        request.unredirected_hdrs,
    )


# --------------------------------------------------------------- BasicSession


def test_basic_session_sends_the_token_as_basic_auth_that_no_redirect_carries():
    answer = _Answer(200, b'{"value": []}')
    opener = _Opener(answer)
    response = BasicSession("secret", opener).get(URL, {"ids": "1,2", "api-version": "7.1"}, 30)
    assert (response.status_code, response.json(), answer.closed) == (200, {"value": []}, True)
    [(request, timeout)] = opener.requests
    assert (_request_shape(request), timeout) == (
        (
            URL + "?ids=1%2C2&api-version=7.1",
            "GET",
            {"Accept": "application/json"},
            {"Authorization": BASIC},
        ),
        30,
    )


def test_basic_session_returns_an_http_error_as_its_status():
    error = urllib.error.HTTPError(URL, 404, "Not Found", {}, io.BytesIO(b'{"message": "no"}'))
    with error:  # closing it keeps the temp-file wrapper from warning when collected
        response = BasicSession("secret", _Opener(error)).get(URL, {}, 5)
    assert (response.status_code, response.json()) == (404, {"message": "no"})


def test_basic_session_lets_a_network_failure_through():
    with pytest.raises(urllib.error.URLError):
        BasicSession("secret", _Opener(urllib.error.URLError("down"))).get(URL, {}, 5)


def test_json_response_that_is_not_json_is_an_ado_error_naming_the_status():
    with pytest.raises(TrackerError) as exc:
        JsonResponse(203, b"<html>login</html>").json()
    assert str(exc.value) == "HTTP 203 response is not JSON"


# ------------------------------------------------------------- python_session


def test_python_session_puts_the_path_first_once_and_calls_the_factory():
    session = object()
    path = ["/already"]
    imported = []

    def import_module(name):
        imported.append(name)
        return SimpleNamespace(make=lambda: session)

    auth = PythonAuth(Path("/helpers"), "pkg.auth:make")
    io_ = _io(sys_path=path, import_module=import_module)
    assert python_session(auth, io_) is session
    assert python_session(auth, io_) is session
    assert (path, imported) == ([str(Path("/helpers")), "/already"], ["pkg.auth", "pkg.auth"])


def test_python_session_reports_a_module_that_does_not_import():
    def import_module(name):
        raise ModuleNotFoundError(f"No module named {name!r}")

    with pytest.raises(TrackerError) as exc:
        python_session(PythonAuth(Path("/h"), "gone:make"), _io(import_module=import_module))
    assert str(exc.value) == "auth factory gone:make not importable: No module named 'gone'"


@pytest.mark.parametrize("module", [SimpleNamespace(), SimpleNamespace(make="not callable")])
def test_python_session_reports_a_missing_or_uncallable_factory(module):
    io_ = _io(import_module=lambda name: module)
    with pytest.raises(TrackerError) as exc:
        python_session(PythonAuth(Path("/h"), "mod:make"), io_)
    assert str(exc.value) == "auth factory mod:make: mod has no make()"


# ---------------------------------------------------------------------- token


def test_token_from_the_environment_is_stripped():
    assert token(EnvAuth("PAT"), _io(environ={"PAT": " secret\n"})) == "secret"


def test_token_from_the_keyring_asks_for_service_and_user():
    asked = []

    def password(service, user):
        asked.append((service, user))
        return "secret"

    assert token(KeyringAuth("ado", "me"), _io(keyring_password=password)) == "secret"
    assert asked == [("ado", "me")]


def test_token_from_a_command_is_its_stripped_output():
    ran = []

    def run(argv):
        ran.append(argv)
        return "secret\n"

    assert token(CommandAuth(("pass", "ado")), _io(run_command=run)) == "secret"
    assert ran == [("pass", "ado")]


@pytest.mark.parametrize(
    ("auth", "io_", "message"),
    [
        (EnvAuth("PAT"), _io(), "auth: environment variable PAT is not set"),
        (EnvAuth("PAT"), _io(environ={"PAT": "  "}), "auth: environment variable PAT is not set"),
        (
            KeyringAuth("ado", "me"),
            _io(keyring_password=lambda s, u: None),
            "auth: no password in the keyring for service 'ado', user 'me'",
        ),
        (
            KeyringAuth("ado", "me"),
            _io(keyring_password=lambda s, u: ""),
            "auth: no password in the keyring for service 'ado', user 'me'",
        ),
        (
            CommandAuth(("pass", "x")),
            _io(run_command=lambda a: "\n"),
            "auth: pass printed no token",
        ),
    ],
)
def test_token_fails_closed_when_missing_or_empty(auth, io_, message):
    with pytest.raises(TrackerError) as exc:
        token(auth, io_)
    assert str(exc.value) == message


# --------------------------------------------------------------- open_session


def _tracker(auth):
    return Tracker("work", "azure-devops", "https://ado.example.com/Coll", frozenset(), auth)


def test_open_session_with_a_python_factory_returns_its_session():
    session = object()
    io_ = _io(import_module=lambda name: SimpleNamespace(make=lambda: session))
    assert open_session(_tracker(PythonAuth(Path("/h"), "m:make")), io_) is session


def test_open_session_with_a_token_sends_it_through_the_given_opener():
    opener = _Opener(_Answer(200, b"{}"))
    session = open_session(_tracker(EnvAuth("PAT")), _io(environ={"PAT": "secret"}, urlopen=opener))
    session.get(URL, {}, 30)
    assert opener.requests[0][0].unredirected_hdrs == {"Authorization": BASIC}


def test_open_session_fails_before_any_request_without_a_token():
    with pytest.raises(TrackerError):
        open_session(_tracker(EnvAuth("PAT")), _io())


# ---------------------------------------------------------------------- github

GH_URL = "https://api.github.com/repos/o/r/pulls/7"
GH_AUTH = FirstAuth(
    (EnvAuth("GH_TOKEN"), EnvAuth("GITHUB_TOKEN"), CommandAuth(("gh", "auth", "token")))
)


def test_bearer_session_sends_githubs_headers_and_the_token_no_redirect_carries():
    opener = _Opener(_Answer(200, b'{"state": "open"}'))
    response = BearerSession("tok", opener).get(GH_URL, {}, 30)
    assert response.json() == {"state": "open"}
    [(request, timeout)] = opener.requests
    assert (_request_shape(request), timeout) == (
        (
            GH_URL,
            "GET",
            {"Accept": "application/vnd.github+json", "X-github-api-version": "2022-11-28"},
            {"Authorization": "Bearer tok"},
        ),
        30,
    )


def _gh_tracker(auth=GH_AUTH):
    return Tracker("gh", "github", "https://github.com", frozenset(), auth, "github.com")


def test_open_session_for_github_uses_a_bearer_token():
    opener = _Opener(_Answer(200, b"{}"))
    io_ = _io(environ={"GH_TOKEN": "tok"}, urlopen=opener)
    open_session(_gh_tracker(EnvAuth("GH_TOKEN")), io_).get(GH_URL, {}, 30)
    assert opener.requests[0][0].unredirected_hdrs == {"Authorization": "Bearer tok"}


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"GH_TOKEN": "one", "GITHUB_TOKEN": "two"}, "one"),
        ({"GH_TOKEN": " ", "GITHUB_TOKEN": "two"}, "two"),
    ],
)
def test_the_github_login_chain_takes_the_first_variable_that_is_set(environ, expected):
    assert token(GH_AUTH, _io(environ=environ)) == expected


def test_the_github_login_chain_falls_back_to_gh_auth_token():
    ran = []

    def run(argv):
        ran.append(argv)
        return "from-gh\n"

    assert token(GH_AUTH, _io(run_command=run)) == "from-gh"
    assert ran == [("gh", "auth", "token")]


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (
            FileNotFoundError(2, "No such file or directory", "gh"),
            "[Errno 2] No such file or directory: 'gh'",
        ),
        (WorklogError("gh exited with 1"), "gh exited with 1"),
        (None, "gh printed no token"),
    ],
)
def test_the_github_login_chain_fails_closed_naming_every_method(failure, reason):
    def run(argv):
        if failure is None:
            return ""
        raise failure

    with pytest.raises(TrackerError) as exc:
        token(GH_AUTH, _io(run_command=run))
    assert str(exc.value) == (
        "auth: environment variable GH_TOKEN is not set; "
        f"environment variable GITHUB_TOKEN is not set; {reason}"
    )
