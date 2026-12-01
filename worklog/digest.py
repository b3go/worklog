"""Daily digest: the full check written to ``.state/digest.md``, and the short
summary of it that SessionStart shows."""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any

from .defaults import CLI, NO_TRACKER
from .items import Item, flag, waits_on_me
from .refs import parse_value

GENERAL = "General"
TIME_FORMAT = "%Y-%m-%d %H:%M"
GENERATED = "Generated: "
FINDINGS = "Findings: "
HINT_FINDINGS = 3
HINT_KINDS = 3
HINT_LINE_LIMIT = 90
_COUNT = re.compile(r"(\d+)(?: \((.+)\))?")
_SESSION = re.compile(r"\bsession ([0-9a-f][0-9a-f-]{7,63}) \(")
FLAG_KINDS = ("stale", "due", "revisit", "no revisit")


@dataclass(frozen=True)
class Finding:
    """One check result; ``kind`` is what the digest counts it as.

    ``item`` (``group/slug``), ``status`` (the item's when found), ``session``
    and ``pr`` (the full ref, ``ado:19063``) say what it is about, so
    SessionStart can drop it once that has changed; see ``structure_findings``.
    A digest written before refs holds a PR number there instead."""

    kind: str
    text: str
    item: str = ""
    status: str = ""
    session: str = ""
    pr: str | int = ""


@dataclass(frozen=True)
class Digest:
    generated: dt.datetime
    total: int
    kinds: list[str]
    sections: dict[str, list[str]]


def labelled(kind: str, lines: list[str]) -> list[Finding]:
    return [Finding(kind, line) for line in lines]


def counts_text(findings: list[Finding]) -> str:
    """``"7 (2 PRs merged, 1 due)"``: the total and each kind, most frequent first."""
    if not findings:
        return "0"
    counts = Counter(f.kind for f in findings)
    ordered = sorted(counts, key=lambda kind: -counts[kind])
    return f"{len(findings)} ({', '.join(f'{counts[k]} {k}' for k in ordered)})"


def _split(text: str, names: list[str]) -> tuple[str, str]:
    for name in names:
        if text.startswith(f"{name}: "):
            return name, text[len(name) + 2 :]
    return GENERAL, text


def group_findings(findings: list[Finding], names: list[str]) -> dict[str, list[str]]:
    """Finding texts per item (prefix stripped), in first-seen order; the rest
    under ``GENERAL``, last."""
    sections: dict[str, list[str]] = {}
    general = []
    for finding in findings:
        name, rest = _split(finding.text, names)
        if name == GENERAL:
            general.append(rest)
        else:
            sections.setdefault(name, []).append(rest)
    if general:
        sections[GENERAL] = general
    return sections


def render_digest(now: dt.datetime, findings: list[Finding], names: list[str]) -> str:
    """The Markdown of ``.state/digest.md``."""
    lines = [
        "# Worklog digest",
        "",
        f"{GENERATED}{now.strftime(TIME_FORMAT)}",
        f"{FINDINGS}{counts_text(findings)}",
        "",
        f"Written by `{CLI} digest`; `{CLI} check` gives the live state.",
    ]
    for name, texts in group_findings(findings, names).items():
        lines += ["", f"## {name}", "", *(f"- {t}" for t in texts)]
    return "\n".join(lines) + "\n"


def _header(line: str, digest: dict[str, Any]) -> None:
    if line.startswith(GENERATED):
        digest["generated"] = dt.datetime.strptime(  # noqa: DTZ007 - local time, like now
            line.removeprefix(GENERATED), TIME_FORMAT
        )
    match = _COUNT.fullmatch(line.removeprefix(FINDINGS)) if line.startswith(FINDINGS) else None
    if match:
        digest["total"] = int(match[1])
        digest["kinds"] = match[2].split(", ") if match[2] else []


def parse_digest(text: str) -> Digest | None:
    """The digest in ``text``, or ``None`` when it lacks its header lines."""
    header: dict[str, Any] = {}
    sections: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = sections.setdefault(line[3:], [])
        elif line.startswith("- ") and current is not None:
            current.append(line[2:])
        else:
            try:
                _header(line, header)
            except ValueError:
                return None
    if "generated" not in header or "total" not in header:
        return None
    return Digest(header["generated"], header["total"], header["kinds"], sections)


def _shorten(line: str) -> str:
    return line if len(line) <= HINT_LINE_LIMIT else line[: HINT_LINE_LIMIT - 1] + "…"


def _summary(digest: Digest) -> str:
    noun = "finding" if digest.total == 1 else "findings"
    kinds = digest.kinds[:HINT_KINDS]
    if len(digest.kinds) > HINT_KINDS:
        kinds.append("…")
    return f"{digest.total} {noun}" + (f" ({', '.join(kinds)})" if kinds else "")


def _relevant(items: list[Item], sid: str) -> list[str]:
    attached = [i for i in items if sid in i.session_ids()]
    mine = [i for i in items if waits_on_me(i) and i not in attached]
    return [i.ref for i in attached + mine]


def digest_hint(text: str, today: dt.date, items: list[Item], sid: str, cli: str) -> str:
    """``hint_for`` the digest in the Markdown ``text``, as written."""
    return hint_for(parse_digest(text), today, items, sid, cli)


def hint_for(digest: Digest | None, today: dt.date, items: list[Item], sid: str, cli: str) -> str:
    """The digest line SessionStart shows, with up to ``HINT_FINDINGS`` findings
    on the session's items and those waiting on the user; ``""`` when there is
    no digest from today or yesterday."""
    if digest is None or (today - digest.generated.date()).days not in (0, 1):
        return ""
    when = digest.generated.strftime("%H:%M")
    if digest.generated.date() != today:
        when = f"yesterday {when}"
    lines = [f"Digest {when}: {_summary(digest)} — `{cli} check` for details."]
    picked = [
        f"- {name}: {text}"
        for name in _relevant(items, sid)
        for text in digest.sections.get(name, [])
    ]
    lines += [_shorten(line) for line in picked[:HINT_FINDINGS]]
    return "\n".join(lines)


def structure_findings(findings: list[Finding], items: list[Item]) -> list[Finding]:
    """``findings`` with the item, its status and the session each one is
    about filled in from its text and ``items``; the PR stays as found."""
    status = {i.ref: i.status for i in items}
    result = []
    for finding in findings:
        name, _ = _split(finding.text, list(status))
        session = _SESSION.search(finding.text)
        result.append(
            Finding(
                finding.kind,
                finding.text,
                item="" if name == GENERAL else name,
                status=status.get(name, ""),
                session=session[1] if session else "",
                pr=finding.pr,
            )
        )
    return result


def render_digest_json(now: dt.datetime, findings: list[Finding]) -> str:
    """The JSON of ``.state/digest.json``: what SessionStart re-checks."""
    data = {"generated": now.strftime(TIME_FORMAT), "findings": [asdict(f) for f in findings]}
    return json.dumps(data, indent=1) + "\n"


def parse_digest_json(text: str) -> tuple[dt.datetime, list[Finding]] | None:
    """``(generated, findings)`` from ``digest.json``; ``None`` when unreadable."""
    try:
        data = json.loads(text)
        generated = dt.datetime.strptime(data["generated"], TIME_FORMAT)  # noqa: DTZ007 - local time
        return generated, [Finding(**entry) for entry in data["findings"]]
    except (ValueError, KeyError, TypeError):
        return None


def still_applies(
    finding: Finding,
    items: dict[str, Item],
    today: dt.date,
    gone: set[str],
    default: str = NO_TRACKER,
) -> bool:
    """False once the finding is moot: its session got attached or declared a
    one-off (``gone``), its item was closed, left the status it was found in,
    no longer has the marker (stale, due, revisit) or no longer lists the PR
    (a bare number is in the ``default`` tracker)."""
    if finding.session in gone:
        return False
    if not finding.item:
        return True
    item = items.get(finding.item)
    if item is None or item.status != finding.status:
        return False
    if finding.kind in FLAG_KINDS and (flag(item, today) or "no revisit") != finding.kind:
        return False
    if not finding.pr:
        return True
    listed = {parse_value(v, default).text() for v in item.front.prs}
    return parse_value(finding.pr, default).text() in listed


def _kind_counts(findings: list[Finding]) -> list[str]:
    counts = Counter(f.kind for f in findings)
    return [f"{counts[kind]} {kind}" for kind in sorted(counts, key=lambda k: -counts[k])]


def refreshed_digest(
    text: str,
    items: list[Item],
    gone: Iterable[str],
    today: dt.date,
    default: str = NO_TRACKER,
) -> Digest | None:
    """The digest of ``digest.json`` ``text`` with findings that no longer
    apply to the current ``items`` (and sessions ``gone``) dropped and the
    counts redone; ``None`` when unreadable."""
    parsed = parse_digest_json(text)
    if parsed is None:
        return None
    generated, findings = parsed
    by_name = {i.ref: i for i in items}
    kept = [f for f in findings if still_applies(f, by_name, today, set(gone), default)]
    sections: dict[str, list[str]] = {}
    for finding in kept:
        prefix = f"{finding.item}: "
        line = finding.text.removeprefix(prefix) if finding.item else finding.text
        sections.setdefault(finding.item or GENERAL, []).append(line)
    return Digest(generated, len(kept), _kind_counts(kept), sections)
