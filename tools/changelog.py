#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Check the changelog fragments, or fold them into CHANGELOG.md.

Usage:
    python tools/changelog.py check [--base REF] [--strict]
    python tools/changelog.py fold [--date YYYY-MM-DD]

A pull request does not edit CHANGELOG.md: it adds one file per change to
``changelog.d/``, named ``<id>.<section>.md``. ``<id>`` is the pull
request's number (``1342``) or a short slug (``doctor-system-names``), in
lower case, digits and hyphens; ``<section>`` is one of ``added``,
``changed``, ``deprecated``, ``removed``, ``fixed`` and ``security``, the
``### Added`` ... ``### Security`` headings of CHANGELOG.md. The file holds
one or more entries as CHANGELOG.md writes them: each starts with ``- `` and
its further lines are indented by two spaces. Two pull requests never write
the same file, so they never conflict.

``check`` checks every file in ``changelog.d/`` (its README.md aside) and
exits 1 on a problem. With ``--base REF`` it also compares the change since
REF (from their merge base) with it: an entry the change adds to the
``- Unreleased`` section of CHANGELOG.md itself is reported as a warning (a
GitHub annotation in Actions), and as an error with ``--strict``. Entries that
fold fragments the same change deletes are not reported, nor is rewording an
entry that is already there.

``fold`` appends each fragment's entries to its section of the top
``## [X.Y.Z] - Unreleased`` section of CHANGELOG.md, after the entries already
there, adding a missing ``###`` heading in the Keep a Changelog order, and
deletes the fragments. Fragments fold in the order of their ids: numbers in
order, then slugs alphabetically. ``--date`` also dates the section, as a
release does (``## [X.Y.Z] - YYYY-MM-DD``).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = "CHANGELOG.md"
FRAGMENTS = "changelog.d"
README = "README.md"
SECTIONS = ("added", "changed", "deprecated", "removed", "fixed", "security")
_NAME = re.compile(r"(?P<id>\d+|[a-z0-9]+(?:-[a-z0-9]+)*)\.(?P<section>[a-z]+)\.md")
_VERSION = re.compile(r"^## \[(?P<version>[^\]]+)\] - (?P<date>.+?)\s*$")


def fragment_problems(name: str, text: str) -> list[str]:
    """What is wrong with the fragment file ``name`` holding ``text``."""
    match = _NAME.fullmatch(name)
    if not match:
        return [
            f"{FRAGMENTS}/{name}: name it <id>.<section>.md, with a pull request number "
            "or a lower-case slug as <id> (1342.fixed.md, doctor-system-names.added.md)"
        ]
    if match.group("section") not in SECTIONS:
        return [
            f"{FRAGMENTS}/{name}: {match.group('section')!r} is not a section; "
            f"use one of {', '.join(SECTIONS)}"
        ]
    lines = text.strip("\n").splitlines()
    if not lines or not lines[0].startswith("- "):
        return [f"{FRAGMENTS}/{name}: the file must start with an entry, '- ...'"]
    return [
        f"{FRAGMENTS}/{name}:{number}: an entry starts with '- ' and its further lines "
        "are indented by two spaces (no headings: the file name gives the section)"
        for number, line in enumerate(lines, 1)
        if line.strip() and not line.startswith(("- ", "  "))
    ]


def _order(name: str) -> tuple[int, int, str]:
    ident = name.split(".", 1)[0]
    return (0, int(ident), "") if ident.isdigit() else (1, 0, ident)


def read_fragments(root: Path) -> list[tuple[str, str]]:
    """The fragments in ``root/changelog.d``, as (name, text), in fold order."""
    folder = root / FRAGMENTS
    if not folder.is_dir():
        return []
    names = [path.name for path in folder.iterdir() if path.is_file() and path.name != README]
    return [(name, (folder / name).read_text()) for name in sorted(names, key=_order)]


def _top_section(lines: list[str]) -> tuple[int, int]:
    """The [start, end) line range of the first ``## [X.Y.Z] - ...`` section."""
    start = next((i for i, line in enumerate(lines) if _VERSION.match(line)), None)
    if start is None:
        raise ValueError(f"{CHANGELOG} has no '## [X.Y.Z] - Unreleased' section")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start, end


def fold(changelog: str, fragments: list[tuple[str, str]], date: str | None = None) -> str:
    """``changelog`` with the fragments' entries in its top, undated section."""
    problems = [problem for name, text in fragments for problem in fragment_problems(name, text)]
    if problems:
        raise ValueError("\n".join(problems))
    if date is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise ValueError(f"--date takes YYYY-MM-DD, not {date!r}")
    lines = changelog.splitlines()
    start, end = _top_section(lines)
    heading = _VERSION.match(lines[start])
    assert heading
    if heading.group("date") != "Unreleased":
        raise ValueError(
            f"the top section of {CHANGELOG} is '{lines[start]}': "
            "add the next '## [X.Y.Z] - Unreleased' section first"
        )
    body = lines[start + 1 : end]
    fragments = sorted(fragments, key=lambda fragment: _order(fragment[0]))
    for section in SECTIONS:
        entries = [
            text.strip("\n")
            for name, text in fragments
            if name.split(".")[1] == section and text.strip()
        ]
        if entries:
            body = _append(body, section, entries)
    if body and body[-1].strip() and end < len(lines):
        body.append("")  # a blank line before the next version's heading
    if date is not None:
        lines[start] = f"## [{heading.group('version')}] - {date}"
    return "\n".join([*lines[: start + 1], *body, *lines[end:]]) + "\n"


def _append(body: list[str], section: str, entries: list[str]) -> list[str]:
    """``body`` (a version's lines below its heading) with ``entries`` at the
    end of its ``### Section``, which is added in order if it is missing."""
    title = f"### {section.capitalize()}"
    headings = {line: i for i, line in enumerate(body) if line.startswith("### ")}
    new = "\n".join(entries).splitlines()
    if title in headings:
        start = headings[title]
        end = min([i for i in headings.values() if i > start], default=len(body))
        last = max([i for i in range(start + 1, end) if body[i].strip()], default=start)
        if last == start:  # an empty section: a blank line below its heading
            new = ["", *new]
        return [*body[: last + 1], *new, *body[last + 1 :]]
    later = [
        headings[f"### {other.capitalize()}"]
        for other in SECTIONS[SECTIONS.index(section) + 1 :]
        if f"### {other.capitalize()}" in headings
    ]
    if later:
        at = min(later)
        return [*body[:at], title, "", *new, "", *body[at:]]
    while body and not body[-1].strip():
        body = body[:-1]
    return [*body, "", title, "", *new, ""]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _unreleased_entries(changelog: str) -> list[tuple[int, str]]:
    """The entry lines (1-based number, text) of the top section, if it is
    the ``- Unreleased`` one."""
    lines = changelog.splitlines()
    try:
        start, end = _top_section(lines)
    except ValueError:
        return []
    heading = _VERSION.match(lines[start])
    if not heading or heading.group("date") != "Unreleased":
        return []
    return [(i + 1, lines[i]) for i in range(start + 1, end) if lines[i].startswith("- ")]


def direct_entries(root: Path, base: str) -> list[tuple[int, str]]:
    """The entries the change since ``base`` adds to the Unreleased section
    of CHANGELOG.md itself, beyond the ones that fold the fragments it
    deletes: (line number in the working tree, line)."""
    merge_base = _git(root, "merge-base", base, "HEAD").strip()
    try:
        before = _git(root, "show", f"{merge_base}:{CHANGELOG}")
    except subprocess.CalledProcessError:
        before = ""
    after = (root / CHANGELOG).read_text()
    old = [line for _, line in _unreleased_entries(before)]
    new = _unreleased_entries(after)
    deleted = _git(
        root, "diff", "--name-only", "--no-renames", "--diff-filter=D", merge_base, "--", FRAGMENTS
    ).split()
    folded = [
        line
        for path in deleted
        if Path(path).name != README
        for line in _git(root, "show", f"{merge_base}:{path}").splitlines()
        if line.startswith("- ")
    ]
    # Rewording an entry keeps the count: only more entries are new ones.
    if len(new) <= len(old) + len(folded):
        return []
    known = old + folded
    added = []
    for number, line in new:
        if line in known:
            known.remove(line)
        else:
            added.append((number, line))
    return added


def check(root: Path, base: str | None, strict: bool) -> int:
    problems = [
        problem for name, text in read_fragments(root) for problem in fragment_problems(name, text)
    ]
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    status = 1 if problems else 0
    if base is None:
        return status
    try:
        added = direct_entries(root, base)
    except subprocess.CalledProcessError as error:
        print(f"error: git: {error.stderr.strip()}", file=sys.stderr)
        return 1
    kind = "error" if strict else "warning"
    actions = os.environ.get("GITHUB_ACTIONS") == "true"
    for number, line in added:
        message = (
            f"a new entry in the Unreleased section of {CHANGELOG}: put it in "
            f"{FRAGMENTS}/<id>.<section>.md instead (CONTRIBUTING.md, Changelog)"
        )
        if actions:
            print(f"::{kind} file={CHANGELOG},line={number},title=changelog entry::{message}")
        else:
            print(f"{kind}: {CHANGELOG}:{number}: {message}: {line[:60]}", file=sys.stderr)
    return 1 if strict and added else status


def main() -> int:
    args = sys.argv[1:]
    if any(arg in ("-h", "--help") for arg in args):
        print(__doc__)
        return 0
    options = {"--base": True, "--strict": False, "--date": True}
    values: dict[str, str | None] = {}
    positional = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("-"):
            if arg not in options:
                print(f"error: unrecognized option {arg!r}", file=sys.stderr)
                return 2
            if options[arg]:
                if i + 1 >= len(args):
                    print(f"error: {arg} needs a value", file=sys.stderr)
                    return 2
                values[arg] = args[i + 1]
                i += 1
            else:
                values[arg] = None
        else:
            positional.append(arg)
        i += 1
    if positional == ["check"] and "--date" not in values:
        return check(ROOT, values.get("--base"), "--strict" in values)
    if positional == ["fold"] and not {"--base", "--strict"} & values.keys():
        fragments = read_fragments(ROOT)
        try:
            text = fold((ROOT / CHANGELOG).read_text(), fragments, values.get("--date"))
        except ValueError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        (ROOT / CHANGELOG).write_text(text)
        for name, _ in fragments:
            (ROOT / FRAGMENTS / name).unlink()
        print(f"folded {len(fragments)} fragment(s) into {CHANGELOG}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
