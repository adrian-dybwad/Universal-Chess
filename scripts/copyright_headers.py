#!/usr/bin/env python3
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Add a copyright line to the Python files the owner wrote, and only those.

A copyright line claims authorship, so a file is marked only when all of these hold:

* It is not on the reviewed ``outside_origin`` list in the config. Blame cannot
  see code copied in from outside the repository (ported vendor drivers,
  transcribed tables), so that list names those files and why.
* It is not empty, parses, has no copyright notice in a comment or its module
  docstring yet, and carries no third-party licence text.
* It has no uncommitted changes, because the judgement is made on ``HEAD``.
* ``git blame`` credits every surviving line to one of the owner's identities.
  Blame runs with ``-w -M -C -C``, so code moved or copied out of another
  author's file stays theirs, and with ``.git-blame-ignore-revs``, so a
  reformatting commit takes no credit. A line blame can only credit to an
  ignored revision is traced to the lines in that revision's parent with the
  same words; one with no such line has no known author and blocks the mark.

The owner's identities are the clone's local ``uc.copyright.owner`` git config
values, so no email address is committed. Set them once per clone::

    git config --add uc.copyright.owner you@example.com

The committed config (``scripts/config/copyright.json``) holds the holder name
and the outside-origin list. The years run from the owner's first commit to the
file to their last, following renames and leaving out ignored revisions.

The header keeps a shebang on line 1. A file whose leading comment block already
has the project line gets the copyright line above it, and loses the fork
paragraph because the file is wholly the owner's. Any other file gets the
standard header, followed by a blank line, at the top.

Run from the repository root. Without ``--apply`` the script reports its plan
and writes nothing::

    scripts/copyright_headers.py [--dry-run | --apply] [--config FILE] [PATH...]

Each report line reads ``marked PATH (YEARS)`` or ``skipped PATH: REASON``.
Exit status: 0 the run finished, 2 the config, the owner identities or git
could not be read.
"""

import argparse
import ast
import functools
import json
import os
import re
import subprocess  # nosec B404 - runs git with a fixed argv, never a shell
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

OWNER_KEY = "uc.copyright.owner"
DEFAULT_CONFIG = Path("scripts/config/copyright.json")
IGNORE_REVS_FILE = ".git-blame-ignore-revs"

# ruff's CPY001 default, searched over the same first 4096 bytes ruff reads.
NOTICE_PATTERN = re.compile(r"(?i)Copyright\s+((?:\(C\)|©)\s+)?\d{4}((-|,\s)\d{4})*")
NOTICE_WINDOW_BYTES = 4096
THIRD_PARTY_MARKERS = (
    "Permission is hereby granted",
    "SPDX-License-Identifier",
    "Redistribution and use in source and binary forms",
    "Licensed under the Apache License",
)

PROJECT_LINE = "# This file is part of the Universal-Chess project\n"
PROJECT_BLOCK = PROJECT_LINE + "# ( https://github.com/adrian-dybwad/Universal-Chess )\n"
FORK_PARAGRAPH = (
    "# This project started as a fork of DGTCentaur Mods by EdNekebno\n"
    "# ( https://github.com/EdNekebno/DGTCentaur )\n"
    "#\n"
)
# A --line-porcelain record starts "<40-hex commit> <orig line> <final line>[ <count>]".
COMMIT_HEADER = re.compile(r"^[0-9a-f]{40} \d+ \d+")
WORD_RUN = re.compile(r"\w+")

LICENSE_BLOCK = (
    "# Licensed under the GNU General Public License v3.0 or later.\n"
    "# See LICENSE.md for details.\n"
)

REASON_OTHER_AUTHORS = "other authors"
REASON_OUTSIDE_ORIGIN = "outside origin"
REASON_THIRD_PARTY = "third-party notice"
REASON_HAS_NOTICE = "already has a copyright notice"
REASON_EMPTY = "empty"
REASON_UNPARSABLE = "not valid Python"
REASON_UNCOMMITTED = "uncommitted changes"
REASON_UNATTRIBUTED = "lines only an ignored revision accounts for"
REASON_NO_OWNER_COMMITS = "no commit by the owner outside the ignored revisions"


class SetupError(Exception):
    """The run cannot judge any file: config, owner identities or git are unusable."""


@dataclass(frozen=True)
class Config:
    """The committed settings: who holds the copyright, and the files blame cannot judge."""

    holder: str
    outside_origin: dict[str, str]


@dataclass(frozen=True)
class Verdict:
    """What the run does with one file: mark it with ``years``, or skip it for ``reason``."""

    path: str
    years: str | None = None
    reason: str | None = None

    def report(self) -> str:
        """Return the report line: ``marked PATH (YEARS)`` or ``skipped PATH: REASON``."""
        if self.years is not None:
            return f"marked {self.path} ({self.years})"
        return f"skipped {self.path}: {self.reason}"


def git(*args: str) -> str:
    """Return the stdout of ``git ARGS`` run in the working directory."""
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603 B607 - argv list (no shell); git from PATH
            ["git", *args],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as e:
        msg = f"could not run git: {e}"
        raise SetupError(msg) from e
    if result.returncode != 0:
        msg = f"git {' '.join(args)} failed: {result.stderr.strip()}"
        raise SetupError(msg)
    return result.stdout


def load_config(path: Path) -> Config:
    """Read and check the committed config; a malformed one is an error, not a default."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        msg = f"could not read {path}: {e}"
        raise SetupError(msg) from e
    holder = raw.get("holder") if isinstance(raw, dict) else None
    outside = raw.get("outside_origin") if isinstance(raw, dict) else None
    if not isinstance(holder, str) or not holder.strip():
        msg = f"{path}: 'holder' must be a non-empty string"
        raise SetupError(msg)
    if not isinstance(outside, dict) or not all(
        isinstance(key, str) and isinstance(value, str) and value.strip()
        for key, value in outside.items()
    ):
        msg = f"{path}: 'outside_origin' must map each path to a non-empty reason"
        raise SetupError(msg)
    return Config(holder=holder.strip(), outside_origin=outside)


def load_owners() -> frozenset[str]:
    """Return the owner's identities from local git config.

    Refuses to run without one: with no identity every file would read as
    another author's, which looks like a finding about the tree.
    """
    try:
        values = git("config", "--get-all", OWNER_KEY)
    except SetupError:
        values = ""
    owners = frozenset(value.strip().casefold() for value in values.splitlines() if value.strip())
    if not owners:
        msg = f"no owner identity: set one with `git config --add {OWNER_KEY} EMAIL`"
        raise SetupError(msg)
    return owners


def load_ignored_revisions() -> frozenset[str]:
    """Return the full hashes listed in ``.git-blame-ignore-revs``, if the file exists."""
    path = Path(IGNORE_REVS_FILE)
    if not path.is_file():
        return frozenset()
    lines = path.read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip() for line in lines if line.strip() and not line.startswith("#"))


def has_notice(text: str, docstring: str) -> bool:
    """Report whether a comment or the module docstring already states a copyright.

    Copyright text in code, such as a vendor banner held as test data, matches
    ruff's pattern but says nothing about who holds the file, so it does not count.
    """
    window = text.encode("utf-8")[:NOTICE_WINDOW_BYTES].decode("utf-8", errors="ignore")
    comments = (line for line in window.splitlines() if line.lstrip().startswith("#"))
    return any(NOTICE_PATTERN.search(candidate) for candidate in (*comments, docstring))


def has_third_party_text(text: str) -> bool:
    """Report whether the file carries another licence's wording, wherever it appears."""
    return any(marker in text for marker in THIRD_PARTY_MARKERS)


def insert_header(text: str, holder: str, years: str) -> str:
    """Return ``text`` with the copyright line in place.

    The shebang stays on line 1. When the leading comment block holds the
    project line, the copyright line goes above it (keeping the block's title
    and prose) and the fork paragraph is dropped. Otherwise the standard header
    and a blank line go on top, above any unrelated leading comment.
    """
    copyright_line = f"# Copyright (C) {years} {holder}\n#\n"
    lines = text.splitlines(keepends=True)
    shebang = lines[:1] if lines and lines[0].startswith("#!") else []
    body = lines[len(shebang) :]
    block_length = next((i for i, line in enumerate(body) if not line.startswith("#")), len(body))
    block = "".join(body[:block_length])
    rest = "".join(body[block_length:])
    if PROJECT_LINE in block:
        block = block.replace(PROJECT_LINE, copyright_line + PROJECT_LINE, 1)
        block = block.replace(FORK_PARAGRAPH, "", 1)
        return "".join(shebang) + block + rest
    header = copyright_line + PROJECT_BLOCK + "#\n" + LICENSE_BLOCK + "\n"
    return "".join(shebang) + header + block + rest


@dataclass(frozen=True)
class BlamedLine:
    """One line of a file as ``git blame`` credits it."""

    commit: str
    email: str
    content: str
    # The credited commit's parent and the file's path there; None when the
    # commit created the file.
    previous: tuple[str, str] | None


def blame(revision: str, path: str, *, ignore_revs: bool) -> list[BlamedLine]:
    """Return ``path``'s lines at ``revision`` as blame credits them, emails casefolded."""
    argv = ["blame", "--line-porcelain", "-w", "-M", "-C", "-C"]
    if ignore_revs:
        argv += ["--ignore-revs-file", IGNORE_REVS_FILE]
    lines: list[BlamedLine] = []
    commit = email = ""
    previous: tuple[str, str] | None = None
    for line in git(*argv, revision, "--", path).splitlines():
        if line.startswith("\t"):
            lines.append(BlamedLine(commit, email, line[1:], previous))
        elif line.startswith("author-mail "):
            email = line.removeprefix("author-mail ").strip().strip("<>").casefold()
        elif line.startswith("previous "):
            _, parent, parent_path = line.split(" ", 2)
            previous = (parent, parent_path)
        elif COMMIT_HEADER.match(line):
            commit = line.split(" ", 1)[0]
            previous = None
    return lines


@functools.cache
def blame_parent(revision: str, path: str) -> tuple[BlamedLine, ...]:
    """Return the blame of ``path`` at an ignored revision's parent, which several lines share."""
    return tuple(blame(revision, path, ignore_revs=True))


def contains_run(words: tuple[str, ...], run: tuple[str, ...]) -> bool:
    """Report whether ``run`` appears in ``words`` as a contiguous sequence."""
    return any(words[i : i + len(run)] == run for i in range(len(words) - len(run) + 1))


def credited_authors(line: BlamedLine, ignored: frozenset[str]) -> frozenset[str] | None:
    """Return who wrote ``line``, or None when no author can be traced.

    Blame credits a line to an ignored revision when it cannot map it back past
    that revision, which happens when a reformat reorders lines within a hunk.
    A reformat only moves and respaces words, so the authors are those of the
    parent's lines holding the same run of words. No such line means the words
    have no traceable author. Blank and punctuation-only lines a formatter adds
    belong to no one.
    """
    if line.commit not in ignored:
        return frozenset({line.email})
    run = tuple(WORD_RUN.findall(line.content))
    if not run:
        return frozenset()
    if line.previous is None:
        return None
    authors: set[str] = set()
    for candidate in blame_parent(*line.previous):
        if contains_run(tuple(WORD_RUN.findall(candidate.content)), run):
            traced = credited_authors(candidate, ignored)
            if traced is None:
                return None
            authors |= traced
    return frozenset(authors) if authors else None


def owner_years(path: str, owners: frozenset[str], ignored: frozenset[str]) -> str | None:
    """Return ``FIRST-LAST`` (or one year) of the owner's commits to ``path``, renames followed."""
    output = git("log", "--follow", "--format=%H %ae %ad", "--date=format:%Y", "HEAD", "--", path)
    years = sorted(
        {
            int(year)
            for commit, email, year in (line.split() for line in output.splitlines() if line)
            if email.casefold() in owners and commit not in ignored
        }
    )
    if not years:
        return None
    return str(years[0]) if years[0] == years[-1] else f"{years[0]}-{years[-1]}"


def judge(  # noqa: PLR0911 - one return per reason keeps each rule readable
    path: str,
    config: Config,
    owners: frozenset[str],
    ignored: frozenset[str],
    changed: frozenset[str],
) -> Verdict:
    """Decide whether ``path`` is the owner's, and with which years."""
    if path in config.outside_origin:
        return Verdict(path, reason=f"{REASON_OUTSIDE_ORIGIN}: {config.outside_origin[path]}")
    if path in changed:
        return Verdict(path, reason=REASON_UNCOMMITTED)
    text = Path(path).read_text(encoding="utf-8")
    if not text.strip():
        return Verdict(path, reason=REASON_EMPTY)
    try:
        docstring = ast.get_docstring(ast.parse(text)) or ""
    except SyntaxError:
        return Verdict(path, reason=REASON_UNPARSABLE)
    if has_notice(text, docstring):
        return Verdict(path, reason=REASON_HAS_NOTICE)
    if has_third_party_text(text):
        return Verdict(path, reason=REASON_THIRD_PARTY)
    traced = [
        credited_authors(line, ignored) for line in blame("HEAD", path, ignore_revs=bool(ignored))
    ]
    others = set().union(*(authors for authors in traced if authors is not None)) - owners
    if others:
        return Verdict(path, reason=f"{REASON_OTHER_AUTHORS}: {', '.join(sorted(others))}")
    if None in traced:
        return Verdict(path, reason=REASON_UNATTRIBUTED)
    years = owner_years(path, owners, ignored)
    if years is None:
        return Verdict(path, reason=REASON_NO_OWNER_COMMITS)
    return Verdict(path, years=years)


def tracked_python_files(paths: list[str]) -> list[str]:
    """Return the tracked ``*.py`` files under ``paths`` (the whole tree when none are given)."""
    output = git("ls-files", "-z", "--", *paths) if paths else git("ls-files", "-z")
    return sorted(name for name in output.split("\0") if name.endswith(".py"))


def changed_files() -> frozenset[str]:
    """Return the tracked files whose working-tree content differs from HEAD."""
    return frozenset(name for name in git("diff", "--name-only", "-z", "HEAD").split("\0") if name)


def apply_header(path: str, holder: str, years: str) -> None:
    """Rewrite ``path`` with its header, keeping its line endings as they are."""
    with Path(path).open(encoding="utf-8", newline="") as handle:
        text = handle.read()
    with Path(path).open("w", encoding="utf-8", newline="") as handle:
        handle.write(insert_header(text, holder, years))


def require_repository_root() -> None:
    """Fail unless the working directory is the repository root, which paths are relative to."""
    if Path(git("rev-parse", "--show-toplevel").strip()).resolve() != Path.cwd().resolve():
        msg = "run from the repository root"
        raise SetupError(msg)


def judge_all(args: argparse.Namespace) -> tuple[Config, list[Verdict]]:
    """Load the settings and judge every requested file."""
    require_repository_root()
    config = load_config(args.config)
    owners = load_owners()
    ignored = load_ignored_revisions()
    changed = changed_files()
    paths = tracked_python_files(args.paths)
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 1) as pool:
        verdicts = list(pool.map(lambda p: judge(p, config, owners, ignored, changed), paths))
    return config, verdicts


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Return the command line: the mode, the config path and the paths to judge."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write the headers")
    mode.add_argument("--dry-run", action="store_true", help="report the plan only (default)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="committed settings")
    parser.add_argument("paths", nargs="*", help="files or directories to judge (default: all)")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    """Judge the files, write the headers with ``--apply``, and print one report line per file."""
    args = parse_args(argv)
    try:
        config, verdicts = judge_all(args)
    except SetupError as e:
        sys.stderr.write(f"copyright_headers: {e}\n")
        return 2
    for verdict in verdicts:
        if args.apply and verdict.years is not None:
            apply_header(verdict.path, config.holder, verdict.years)
        sys.stdout.write(verdict.report() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
