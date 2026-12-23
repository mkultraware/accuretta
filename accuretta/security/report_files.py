# SPDX-License-Identifier: AGPL-3.0-only
"""Red-team reports the agent may add to.

A finished report sits in the data folder, which the file tools never write to. The
agent is still asked for sections only it can write (executive summary, loot,
recommendations), so it may change a report as long as what Accuretta recorded there
stays exactly as it was: the findings, the checks, the evidence and the verdicts.
"""
from __future__ import annotations

import os
import re

from accuretta.core.paths import DATA
from accuretta.core.workspace import normalize_path


NARRATIVE_HEADING = "Unverified analyst narrative"

_RECORDED_HEADINGS = {
    "mission", "verification status", "harness findings ledger", "coverage and limitations",
    "recorded checks", "assessment completeness", "evidence artifacts",
    "hackerone submission fields", "bugcrowd submission fields",
}

REPORT_FACTS_ERROR = (
    "nothing was written: the report's recorded sections (mission, verification status, findings ledger, "
    "coverage, recorded checks, completeness, evidence) stay as Accuretta wrote them. Put your own text under "
    "its own ## heading, before or after one of those sections.")


def is_own_report(path: str) -> bool:
    """A report this copy generated: data/reports/report-<time>.md with the sections
    Accuretta records in it. A file without them has nothing to hold a change to, so it
    stays as private as the rest of the data folder."""
    n = normalize_path(path)
    if not n or not re.fullmatch(r"report-\d+\.md", os.path.basename(n), re.IGNORECASE):
        return False
    folder = os.path.normcase(os.path.normpath(str(DATA / "reports")))
    if os.path.normcase(os.path.dirname(n)) != folder or not os.path.isfile(n) or os.path.islink(n):
        return False
    try:
        with open(n, encoding="utf-8", errors="replace") as f:
            names = {name for name, _body in _recorded(f.read())}
    except OSError:
        return False
    return "verification status" in names      # in every report, also one without findings


def _recorded(text: str) -> list[tuple[str, str]]:
    """The recorded sections in order, each with its text."""
    found: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        heading = re.match(r"#{1,2}\s+(.*?)\s*#*\s*$", line)
        if heading:
            name = heading.group(1).lower()
            current = [] if name in _RECORDED_HEADINGS or name == NARRATIVE_HEADING.lower() else None
            if current is not None:
                found.append((name, current))
        elif current is not None:
            current.append(line)
    out = []
    for name, lines in found:
        body = "\n".join(lines).strip()
        if name == NARRATIVE_HEADING.lower():
            body = body.split("\n\n", 1)[0]     # the note that this part is the model's; the rest is its own
        out.append((name, body))
    return out


def keeps_report_facts(before: str, after: str) -> bool:
    return _recorded(before) == _recorded(after)
