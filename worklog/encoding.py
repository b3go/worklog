"""How Claude Code names the ~/.claude/projects entry of a launch directory."""

import re

_NON_ALNUM = re.compile(r"[^A-Za-z0-9]")


def project_dir_name(cwd: str) -> str:
    """Return the project directory name Claude Code uses for ``cwd``.

    Every character that is not an ASCII letter or digit becomes ``-``:
    ``/home/u/source/Acme.Telemetry`` -> ``-home-u-source-Acme-Telemetry``.
    """
    return _NON_ALNUM.sub("-", cwd)
