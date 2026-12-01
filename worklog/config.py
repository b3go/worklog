"""``config.toml``: where the data lives, which tracker to ask, how to log in.

No file means the built-in defaults of a fresh setup (see ``defaults``). A
file is validated strictly: an unknown key, a wrong type or a bad value is an
error naming the file and the key.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .defaults import STANDARD_FINISHED_STATES
from .errors import WorklogError
from .items import WIP_LIMIT
from .layout import valid_group_name
from .refs import AZURE_DEVOPS, GITHUB, TRACKER_NAME, Catalog, Site
from .transcripts import DEFAULT_DETECT, Detect

CONFIG_ENV = "WORKLOG_CONFIG"
DATA_ENV = "WORKLOG_DATA"
TRACKER_TYPES = (AZURE_DEVOPS, GITHUB)
GITHUB_HOST = "github.com"
AUTH_KEYS = {
    "python": ("path", "factory"),
    "env": ("var",),
    "keyring": ("service", "user"),
    "command": ("argv",),
}
TOP_KEYS = (
    "data_dir",
    "roots",
    "default_tracker",
    "wip_limit",
    "groups",
    "trackers",
    "stop",
    "detect",
    "layout",
)
TRACKER_KEYS = {
    AZURE_DEVOPS: (("type", "url", "finished_states", "auth"), ("type", "url", "auth")),
    GITHUB: (("type", "host", "auth"), ("type",)),
}
ALL_TRACKER_KEYS = tuple(dict.fromkeys(k for keys, _ in TRACKER_KEYS.values() for k in keys))
DETECT_KEYS = (
    "created_pr",
    "created_work_item",
    "created_pr_command",
    "created_work_item_command",
    "created_pr_url_commands",
    "created_work_item_url_commands",
)
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?")
_ENV_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FACTORY = re.compile(r"[A-Za-z_][\w.]*:[A-Za-z_]\w*")


class ConfigError(WorklogError):
    """A config file that cannot be read or does not follow the schema."""


@dataclass(frozen=True)
class PythonAuth:
    """Call ``factory`` (``module:function``) with ``path`` on ``sys.path``."""

    path: Path
    factory: str


@dataclass(frozen=True)
class EnvAuth:
    """A personal access token in the environment variable ``var``."""

    var: str


@dataclass(frozen=True)
class KeyringAuth:
    """A personal access token in the OS keyring."""

    service: str
    user: str


@dataclass(frozen=True)
class CommandAuth:
    """A personal access token printed by a command (``argv``, no shell)."""

    argv: tuple[str, ...]


@dataclass(frozen=True)
class FirstAuth:
    """The first of ``methods`` that yields a token."""

    methods: tuple[EnvAuth | CommandAuth, ...]


Auth = PythonAuth | EnvAuth | KeyringAuth | CommandAuth | FirstAuth
# A GitHub tracker without ``auth``: what the gh CLI itself would use.
GITHUB_AUTH = FirstAuth(
    (EnvAuth("GH_TOKEN"), EnvAuth("GITHUB_TOKEN"), CommandAuth(("gh", "auth", "token")))
)


@dataclass(frozen=True)
class Tracker:
    """A configured tracker; ``url`` is its web root (the Azure DevOps
    collection, ``https://<host>`` for GitHub)."""

    name: str
    type: str
    url: str
    finished_states: frozenset[str]
    auth: Auth
    host: str = ""


@dataclass(frozen=True)
class Config:
    """The effective configuration. ``keys`` are the top-level keys the file
    set; ``path`` is ``None`` for the built-in defaults of a test or tool."""

    path: Path | None = None
    from_file: bool = False
    data_dir: Path | None = None
    roots: tuple[Path, ...] | None = None
    groups: Mapping[str, Path] = field(default_factory=dict)
    trackers: Mapping[str, Tracker] = field(default_factory=dict)
    default_tracker: str = ""
    hold: bool = False
    wip_limit: int = WIP_LIMIT
    detect: Detect = DEFAULT_DETECT
    layout_file: Path | None = None
    keys: frozenset[str] = frozenset()

    def catalog(self) -> Catalog:
        """What refs and URLs resolve against: the trackers and the default."""
        sites = tuple(Site(t.name, t.type, t.url) for t in self.trackers.values())
        return Catalog(self.default_tracker, sites)


def config_path(environ: Mapping[str, str], platform: str, home: Path) -> Path:
    """Where the config file is: ``$WORKLOG_CONFIG``, else the platform's
    config folder (``%APPDATA%``, ``~/Library/Application Support``,
    ``$XDG_CONFIG_HOME`` or ``~/.config``) plus ``worklog/config.toml``."""
    override = environ.get(CONFIG_ENV)
    if override:
        return Path(override)
    if platform == "win32":
        appdata = environ.get("APPDATA")
        base = Path(appdata) if appdata else home / "AppData" / "Roaming"
    elif platform == "darwin":
        base = home / "Library" / "Application Support"
    else:
        xdg = environ.get("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".config"
    return base / "worklog" / "config.toml"


def load_config(path: Path, read: Callable[[Path], str | None], home: Path) -> Config:
    """The config in ``path`` (``read`` gives ``None`` when there is no file),
    else the built-in defaults."""
    try:
        text = read(path)
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read: {exc.strerror}") from exc
    if text is None:
        return Config(path=path)
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: not TOML: {exc}") from exc
    try:
        return parse_config(data, path, home)
    except ConfigError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def _key(where: str, key: str) -> str:
    return f"{where}.{key}" if where else key


def _check_keys(
    table: Mapping[str, object], where: str, allowed: tuple[str, ...], required: tuple[str, ...]
) -> None:
    for key in sorted(table):
        if key not in allowed:
            raise ConfigError(f"{_key(where, key)}: unknown key")
    for key in required:
        if key not in table:
            raise ConfigError(f"{_key(where, key)}: missing")


def _table(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: must be a table")
    return value


def _string(value: object, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where}: must be a non-empty string")
    return value


def _strings(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{where}: must be a non-empty list of strings")
    return tuple(_string(v, where) for v in value)


def _path(value: object, where: str, home: Path) -> Path:
    text = _string(value, where)
    if text == "~" or text.startswith("~/"):
        return home / text[2:]
    path = Path(text)
    if not path.is_absolute():
        raise ConfigError(f"{where}: must be an absolute path or start with ~/")
    return path


def _matching(value: object, where: str, pattern: re.Pattern[str], what: str) -> str:
    text = _string(value, where)
    if not pattern.fullmatch(text):
        raise ConfigError(f"{where}: {text!r} is not {what}")
    return text


def _url(value: object, where: str) -> str:
    text = _string(value, where)
    parts = urlsplit(text)
    if parts.scheme != "https" or not parts.netloc or parts.query or parts.fragment:
        raise ConfigError(f"{where}: must be an https:// URL without query or fragment")
    return text.rstrip("/")


def _auth(value: object, where: str, home: Path) -> Auth:
    table = _table(value, where)
    method = table.get("method")
    if method not in AUTH_KEYS:
        raise ConfigError(f"{_key(where, 'method')}: must be one of {', '.join(AUTH_KEYS)}")
    keys = AUTH_KEYS[method]
    _check_keys(table, where, ("method", *keys), keys)
    if method == "python":
        factory = _matching(table["factory"], _key(where, "factory"), _FACTORY, "module:function")
        return PythonAuth(_path(table["path"], _key(where, "path"), home), factory)
    if method == "env":
        return EnvAuth(_matching(table["var"], _key(where, "var"), _ENV_VAR, "a variable name"))
    if method == "keyring":
        service = _string(table["service"], _key(where, "service"))
        return KeyringAuth(service, _string(table["user"], _key(where, "user")))
    return CommandAuth(_strings(table["argv"], _key(where, "argv")))


def _github(name: str, table: dict[str, Any], where: str, home: Path) -> Tracker:
    host = GITHUB_HOST
    if "host" in table:
        host = _matching(table["host"], f"{where}.host", _HOST, "a host name").lower()
    auth = _auth(table["auth"], f"{where}.auth", home) if "auth" in table else GITHUB_AUTH
    return Tracker(name, GITHUB, f"https://{host}", frozenset(), auth, host)


def _tracker(name: str, value: object, home: Path) -> Tracker:
    where = f"trackers.{name}"
    if not TRACKER_NAME.fullmatch(name):
        raise ConfigError(f"{where}: invalid tracker name")
    table = _table(value, where)
    _check_keys(table, where, ALL_TRACKER_KEYS, ())
    if "type" not in table:
        raise ConfigError(f"{where}.type: missing")
    kind = table["type"]
    if kind not in TRACKER_TYPES:
        raise ConfigError(f"{where}.type: must be one of {', '.join(TRACKER_TYPES)}")
    _check_keys(table, where, *TRACKER_KEYS[kind])
    if kind == GITHUB:
        return _github(name, table, where, home)
    states = STANDARD_FINISHED_STATES
    if "finished_states" in table:
        states = frozenset(_strings(table["finished_states"], f"{where}.finished_states"))
    url = _url(table["url"], f"{where}.url")
    return Tracker(name, kind, url, states, _auth(table["auth"], f"{where}.auth", home))


def _default_tracker(data: Mapping[str, object], trackers: Mapping[str, Tracker]) -> str:
    if "default_tracker" not in data:
        if len(trackers) > 1:
            raise ConfigError("default_tracker: missing; required with more than one tracker")
        return next(iter(trackers), "")
    name = _string(data["default_tracker"], "default_tracker")
    if name not in trackers:
        raise ConfigError(f"default_tracker: no tracker named {name!r}")
    return name


def _groups(value: object, home: Path) -> dict[str, Path]:
    groups = {}
    for name, path in _table(value, "groups").items():
        if not valid_group_name(name):
            raise ConfigError(f"groups.{name}: invalid group name")
        groups[name] = _path(path, f"groups.{name}", home)
    return groups


def _regexes(value: object, where: str) -> tuple[re.Pattern[str], ...]:
    patterns = []
    for text in _strings(value, where):
        try:
            pattern = re.compile(text, re.MULTILINE)
        except re.error as exc:
            raise ConfigError(f"{where}: {text!r} is not a regex: {exc}") from exc
        if pattern.groups < 1:
            raise ConfigError(f"{where}: {text!r} needs a group that captures the id")
        patterns.append(pattern)
    return tuple(patterns)


def _detect(value: object) -> Detect:
    table = _table(value, "detect")
    _check_keys(table, "detect", DETECT_KEYS, ())
    found: dict[str, Any] = {}
    for key in ("created_pr", "created_work_item"):
        if key in table:
            found[key] = _regexes(table[key], f"detect.{key}")
    for key in ("created_pr_command", "created_work_item_command"):
        if key in table:
            found[key] = _string(table[key], f"detect.{key}")
    for key in ("created_pr_url_commands", "created_work_item_url_commands"):
        if key in table:
            found[key] = _strings(table[key], f"detect.{key}")
    return replace(DEFAULT_DETECT, **found)


def _hold(value: object) -> bool:
    table = _table(value, "stop")
    _check_keys(table, "stop", ("hold",), ())
    hold = table.get("hold", False)
    if not isinstance(hold, bool):
        raise ConfigError("stop.hold: must be true or false")
    return hold


def _layout_file(value: object, home: Path) -> Path:
    table = _table(value, "layout")
    _check_keys(table, "layout", ("file",), ("file",))
    return _path(table["file"], "layout.file", home)


def _wip_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError("wip_limit: must be a whole number of at least 1")
    return value


def parse_config(data: Mapping[str, object], path: Path, home: Path) -> Config:
    """A ``Config`` from a parsed file; keys it leaves out take the defaults
    of a fresh setup: no tracker, no turn holds."""
    _check_keys(data, "", TOP_KEYS, ())
    trackers = {
        name: _tracker(name, value, home)
        for name, value in _table(data.get("trackers", {}), "trackers").items()
    }
    data_dir = _path(data["data_dir"], "data_dir", home) if "data_dir" in data else None
    roots = None
    if "roots" in data:
        roots = tuple(_path(r, "roots", home) for r in _strings(data["roots"], "roots"))
    return Config(
        path=path,
        from_file=True,
        data_dir=data_dir,
        roots=roots,
        groups=_groups(data.get("groups", {}), home),
        trackers=trackers,
        default_tracker=_default_tracker(data, trackers),
        hold=_hold(data.get("stop", {})),
        wip_limit=_wip_limit(data.get("wip_limit", WIP_LIMIT)),
        detect=_detect(data.get("detect", {})),
        layout_file=_layout_file(data["layout"], home) if "layout" in data else None,
        keys=frozenset(data),
    )


def _value(value: object) -> str:
    """``value`` as a TOML literal: strings, booleans and lists of them."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


def _pattern_lines(key: str, patterns: tuple[re.Pattern[str], ...], command: str) -> list[str]:
    """A ``[detect]`` pattern list and its command (none: any command); a
    comment without patterns."""
    if not patterns:
        return [f"# {key}: none"]
    lines = [f"{key} = {_value([p.pattern for p in patterns])}"]
    if command:
        lines.append(f"{key}_command = {_value(command)}")
    return lines


def _auth_value(auth: PythonAuth | EnvAuth | KeyringAuth | CommandAuth) -> str:
    """The auth table inline; it names where the secret is, never the secret."""
    fields: dict[str, object]
    match auth:
        case PythonAuth(path, factory):
            fields = {"method": "python", "path": path, "factory": factory}
        case EnvAuth(var):
            fields = {"method": "env", "var": var}
        case KeyringAuth(service, user):
            fields = {"method": "keyring", "service": service, "user": user}
        case _:
            fields = {"method": "command", "argv": auth.argv}
    return "{" + ", ".join(f"{k} = {_value(v)}" for k, v in fields.items()) + "}"


def data_dir_source(environ: Mapping[str, str], config: Config) -> str:
    """Where the data directory came from."""
    if environ.get(DATA_ENV):
        return DATA_ENV
    return "file" if config.data_dir is not None else "default"


def render_config(config: Config, data_dir: Path, data_source: str) -> str:
    """The effective config as TOML, each top-level key marked ``# file`` or
    ``# default``; it holds no secret, only where each one is found."""

    def origin(key: str) -> str:
        return "file" if key in config.keys else "default"

    if config.from_file:
        lines = [f"# source: {config.path}"]
    else:
        where = f"; no file at {config.path}" if config.path else ""
        lines = [f"# source: built-in defaults{where}"]
    lines.append(f"data_dir = {_value(data_dir)}  # {data_source}")
    if config.roots is None:
        where = "the root of the layout file" if config.layout_file else "the home folder"
        lines.append(f"# roots: {where}  # default")
    else:
        lines.append(f"roots = {_value(config.roots)}  # {origin('roots')}")
    if config.default_tracker:
        default = _value(config.default_tracker)
        lines.append(f"default_tracker = {default}  # {origin('default_tracker')}")
    else:
        lines.append("# default_tracker: none, no tracker lookups")
    lines.append(f"wip_limit = {config.wip_limit}  # {origin('wip_limit')}")
    lines += ["", f"[stop]  # {origin('stop')}", f"hold = {_value(config.hold)}"]
    detect = config.detect
    lines += [
        "",
        f"[detect]  # {origin('detect')}",
        *_pattern_lines("created_pr", detect.created_pr, detect.created_pr_command),
        *_pattern_lines(
            "created_work_item", detect.created_work_item, detect.created_work_item_command
        ),
        f"created_pr_url_commands = {_value(detect.created_pr_url_commands)}",
        f"created_work_item_url_commands = {_value(detect.created_work_item_url_commands)}",
    ]
    if config.layout_file:
        lines += ["", "[layout]  # file", f"file = {_value(config.layout_file)}"]
    if config.groups:
        lines += ["", f"[groups]  # {origin('groups')}"]
        lines += [f"{name} = {_value(path)}" for name, path in config.groups.items()]
    for tracker in config.trackers.values():
        lines += [
            "",
            f"[trackers.{tracker.name}]  # {origin('trackers')}",
            *_tracker_lines(tracker),
        ]
    return "\n".join(lines) + "\n"


def _tracker_lines(tracker: Tracker) -> list[str]:
    lines = [f"type = {_value(tracker.type)}"]
    if tracker.type == GITHUB:
        lines.append(f"host = {_value(tracker.host)}")
    else:
        lines += [
            f"url = {_value(tracker.url)}",
            f"finished_states = {_value(sorted(tracker.finished_states))}",
        ]
    if isinstance(tracker.auth, FirstAuth):
        # A chain of methods is a comment: the file cannot spell one.
        chain = ", else ".join(_auth_value(m) for m in tracker.auth.methods)
        return [*lines, f"# auth: {chain}"]
    return [*lines, f"auth = {_auth_value(tracker.auth)}"]


def auth_problems(
    tracker: Tracker,
    environ: Mapping[str, str],
    is_dir: Callable[[Path], bool],
    which: Callable[[str], str | None],
) -> list[str]:
    """What keeps the tracker's login from working, found without logging in."""
    where = f"trackers.{tracker.name}.auth"
    if isinstance(tracker.auth, FirstAuth):
        return _first_auth_problems(tracker.auth, where, environ, which)
    match tracker.auth:
        case PythonAuth(path):
            ok, problem = is_dir(path), f"{where}.path: {path} is not a directory"
        case EnvAuth(var):
            ok, problem = bool(environ.get(var)), f"{where}.var: {var} is not set"
        case CommandAuth(argv):
            ok, problem = which(argv[0]) is not None, f"{where}.argv: {argv[0]} not found"
        case _:
            return []
    return [] if ok else [problem]


def _first_auth_problems(
    auth: FirstAuth, where: str, environ: Mapping[str, str], which: Callable[[str], str | None]
) -> list[str]:
    """None when one of the methods may work; else one naming all of them."""
    names = []
    for method in auth.methods:
        if isinstance(method, EnvAuth):
            if environ.get(method.var):
                return []
            names.append(f"{method.var} is not set")
        else:
            if which(method.argv[0]) is not None:
                return []
            names.append(f"{method.argv[0]} not found")
    return [f"{where}: {', '.join(names)}"]
