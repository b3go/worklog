"""Log in to a tracker as its config says: an HTTP session for its lookups.

Every outside effect (HTTP, environment, keyring, commands, imports) comes
in through ``AuthIO``, so tests run on strict fakes.
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import ModuleType
from typing import Any
from urllib.parse import urlencode

from .config import CommandAuth, EnvAuth, FirstAuth, KeyringAuth, PythonAuth, Tracker
from .errors import WorklogError
from .refs import GITHUB
from .trackers.base import HttpSession, TrackerError

JSON = "application/json"
# GitHub's documented media type and API version for REST calls.
GITHUB_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


@dataclass(frozen=True)
class AuthIO:
    """The outside world a login may touch."""

    urlopen: Callable[..., Any]
    environ: Mapping[str, str]
    run_command: Callable[[Sequence[str]], str]
    keyring_password: Callable[[str, str], str | None]
    sys_path: list[str]
    import_module: Callable[[str], ModuleType]


class JsonResponse:
    """What a tracker reads from a response: the status and the JSON body."""

    def __init__(self, status_code: int, body: bytes) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> object:
        try:
            return json.loads(self._body)
        except ValueError as exc:
            raise TrackerError(f"HTTP {self.status_code} response is not JSON") from exc


class TokenSession:
    """GET with an ``Authorization`` header and fixed ``headers``.

    The token goes in an unredirected header, so a redirect to another host
    never carries it along. No parameters means no query string."""

    def __init__(
        self, authorization: str, urlopen: Callable[..., Any], headers: dict[str, str]
    ) -> None:
        self._authorization = authorization
        self._urlopen = urlopen
        self._headers = headers

    def get(self, url: str, params: dict[str, Any], timeout: int) -> JsonResponse:
        target = f"{url}?{urlencode(params)}" if params else url
        # Tracker URLs are https-only: config rejects anything else.
        request = urllib.request.Request(target, headers=dict(self._headers))  # noqa: S310
        request.add_unredirected_header("Authorization", self._authorization)
        try:
            with self._urlopen(request, timeout=timeout) as response:
                return JsonResponse(response.status, response.read())
        except urllib.error.HTTPError as exc:
            return JsonResponse(exc.code, exc.read())


class BasicSession(TokenSession):
    """An Azure DevOps personal access token as HTTP Basic auth (empty user)."""

    def __init__(self, token: str, urlopen: Callable[..., Any]) -> None:
        basic = "Basic " + base64.b64encode(f":{token}".encode()).decode()
        super().__init__(basic, urlopen, {"Accept": JSON})


class BearerSession(TokenSession):
    """A GitHub token as a bearer token, with GitHub's REST headers."""

    def __init__(self, token: str, urlopen: Callable[..., Any]) -> None:
        super().__init__(f"Bearer {token}", urlopen, GITHUB_HEADERS)


def python_session(auth: PythonAuth, io: AuthIO) -> HttpSession:
    """The session ``auth.factory`` returns, with ``auth.path`` on ``sys.path``."""
    module_name, _, function = auth.factory.partition(":")
    if str(auth.path) not in io.sys_path:
        io.sys_path.insert(0, str(auth.path))
    try:
        module = io.import_module(module_name)
    except ImportError as exc:
        raise TrackerError(f"auth factory {auth.factory} not importable: {exc}") from exc
    factory = getattr(module, function, None)
    if not callable(factory):
        raise TrackerError(f"auth factory {auth.factory}: {module_name} has no {function}()")
    session: HttpSession = factory()  # the factory is outside code; its contract is HttpSession
    return session


def token(auth: EnvAuth | KeyringAuth | CommandAuth | FirstAuth, io: AuthIO) -> str:
    """The personal access token; fails closed when it is missing or empty."""
    if isinstance(auth, FirstAuth):
        return _first_token(auth, io)
    match auth:
        case EnvAuth(var):
            value, missing = io.environ.get(var, ""), f"environment variable {var} is not set"
        case KeyringAuth(service, user):
            value = io.keyring_password(service, user) or ""
            missing = f"no password in the keyring for service {service!r}, user {user!r}"
        case _:
            value, missing = io.run_command(auth.argv), f"{auth.argv[0]} printed no token"
    value = value.strip()
    if not value:
        raise TrackerError(f"auth: {missing}")
    return value


def _first_token(auth: FirstAuth, io: AuthIO) -> str:
    """The token of the first method that gives one; a command that fails or
    is missing counts as giving none."""
    reasons = []
    for method in auth.methods:
        try:
            return token(method, io)
        except (WorklogError, OSError) as exc:
            reasons.append(str(exc).removeprefix("auth: "))
    raise TrackerError(f"auth: {'; '.join(reasons)}")


def open_session(tracker: Tracker, io: AuthIO) -> HttpSession:
    """A logged-in session for ``tracker``."""
    if isinstance(tracker.auth, PythonAuth):
        return python_session(tracker.auth, io)
    session = BearerSession if tracker.type == GITHUB else BasicSession
    return session(token(tracker.auth, io), io.urlopen)
