#!/usr/bin/env python3
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Fail when a file gains ruff findings, and lower the baseline when it loses them.

The full ruff ruleset (``select = ["ALL"]``) is a report-only backlog, so new code
could add to it without failing anything. This gate records, per file, how many
findings of each rule it has, in ``ruff-baseline.json`` at the repository root:

* A count above its baseline fails, naming the file, the rule and the findings.
* A count below its baseline lowers the baseline with ``--tighten`` (the local
  gate; pre-commit then reports the rewritten file so it is staged with the
  fix). With ``--check`` (CI, which cannot commit) it fails instead, because a
  baseline left high is slack a later change could spend on a new finding.
* ``--update`` records the current counts, rises included. It is for a ruff
  upgrade or a finding accepted on purpose; the raised count shows in the diff.

Only the given paths are judged; every other entry is left as it is. A directory
also judges the baseline entries of files that no longer exist under it.

Run from the repository root (``scripts/analyze.sh ruff-ratchet`` does). Pass
the ruff the gate uses; the default is whatever ``ruff`` is on PATH, and a
different version counts differently:

    scripts/ruff_ratchet.py --ruff .venv/bin/ruff --tighten FILE_OR_DIR...
    scripts/ruff_ratchet.py --ruff .venv/bin/ruff --check FILE_OR_DIR...
    scripts/ruff_ratchet.py --ruff .venv/bin/ruff --update src/universalchess scripts tools

Exit status: 0 the counts are within the baseline, 1 a count rose (or, with
``--check``, fell), 2 ruff could not run or the baseline could not be read.
"""

import argparse
import json
import os
import subprocess  # nosec B404 - runs ruff with a fixed argv, never a shell
import sys
from collections import Counter
from pathlib import Path

DEFAULT_BASELINE = "ruff-baseline.json"
# ruff reports a file it cannot parse as a finding with no rule code.
SYNTAX_ERROR = "invalid-syntax"

Counts = dict[str, dict[str, int]]
Change = tuple[str, str, int, int]


class RatchetError(Exception):
    """The gate cannot judge the counts: ruff did not run or the baseline is unreadable."""


def run_ruff(ruff: str, paths: list[str]) -> list[dict]:
    """Return ruff's findings for ``paths`` under the repository configuration.

    ``--force-exclude`` applies the configured exclusions to named files too,
    and ``--no-fix`` keeps the gate from rewriting what it judges.
    """
    argv = [ruff, "check", "--output-format", "json", "--exit-zero", "--no-fix"]
    argv += ["--force-exclude", *paths]
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603 - argv list (no shell); ruff is a pinned dev tool
            argv, capture_output=True, text=True, check=False
        )
    except OSError as e:
        msg = f"could not run ruff ({ruff}): {e}"
        raise RatchetError(msg) from e
    if result.returncode != 0:
        msg = f"could not run ruff ({ruff}): {result.stderr.strip()}"
        raise RatchetError(msg)
    return json.loads(result.stdout)


def count_findings(findings: list[dict]) -> Counts:
    """Return the findings counted per file (relative to the working directory) and rule."""
    pairs = Counter(
        (os.path.relpath(finding["filename"]), finding["code"] or SYNTAX_ERROR)
        for finding in findings
    )
    counts: Counts = {}
    for (path, rule), count in pairs.items():
        counts.setdefault(path, {})[rule] = count
    return counts


def judged_files(paths: list[str], current: Counts, baseline: Counts) -> set[str]:
    """Return the files whose counts the given paths decide.

    That is every file ruff reported, every named file, and every baseline file
    under a named directory, so a fixed or deleted file's entry is judged too.
    """
    targets = [os.path.relpath(path) for path in paths]

    def under_a_target(path: str) -> bool:
        return any(
            target in (os.curdir, path) or path.startswith(target + os.sep) for target in targets
        )

    named_files = {target for target in targets if not Path(target).is_dir()}
    return set(current) | named_files | {path for path in baseline if under_a_target(path)}


def changes(baseline: Counts, current: Counts, files: set[str]) -> list[Change]:
    """Return ``(file, rule, baseline count, current count)`` for every count that moved."""
    moved = []
    for path in sorted(files):
        recorded = baseline.get(path, {})
        found = current.get(path, {})
        for rule in sorted(set(recorded) | set(found)):
            before, after = recorded.get(rule, 0), found.get(rule, 0)
            if before != after:
                moved.append((path, rule, before, after))
    return moved


def merged(baseline: Counts, current: Counts, files: set[str]) -> Counts:
    """Return the baseline with the entries of ``files`` replaced by their current counts."""
    result = {path: rules for path, rules in baseline.items() if path not in files}
    result.update({path: current[path] for path in files if current.get(path)})
    return result


def render(counts: Counts) -> str:
    """Return the baseline as JSON with one sorted line per file, so diffs name the files."""
    lines = [
        f"  {json.dumps(path)}: {json.dumps(dict(sorted(counts[path].items())))}"
        for path in sorted(counts)
    ]
    return "{\n" + ",\n".join(lines) + ("\n" if lines else "") + "}\n"


def load_baseline(path: Path) -> Counts:
    """Return the recorded counts; a baseline that does not exist yet records none."""
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as e:
        msg = f"could not read the baseline {path}: {e}"
        raise RatchetError(msg) from e


def _describe(change: Change) -> str:
    path, rule, before, after = change
    return f"{path}: {rule} {before} -> {after}"


def _findings_for(findings: list[dict], path: str, rule: str) -> list[str]:
    return [
        f"    {path}:{f['location']['row']}:{f['location']['column']}: {rule} {f['message']}"
        for f in findings
        if os.path.relpath(f["filename"]) == path and (f["code"] or SYNTAX_ERROR) == rule
    ]


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail on any count that moved")
    mode.add_argument("--tighten", action="store_true", help="fail on a rise, record a fall")
    mode.add_argument("--update", action="store_true", help="record the current counts")
    parser.add_argument("--baseline", type=Path, default=Path(DEFAULT_BASELINE))
    parser.add_argument("--ruff", default="ruff", help="the ruff executable")
    parser.add_argument("paths", nargs="+", help="files or directories to judge")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    """Judge the paths in ``argv`` against the baseline; return the exit status."""
    args = _parse_args(argv)
    out = sys.stdout.write
    try:
        baseline = load_baseline(args.baseline)
        findings = run_ruff(args.ruff, args.paths)
    except RatchetError as e:
        sys.stderr.write(f"ruff ratchet: {e}\n")
        return 2

    current = count_findings(findings)
    files = judged_files(args.paths, current, baseline)
    moved = changes(baseline, current, files)
    rises = [change for change in moved if change[3] > change[2]]
    falls = [change for change in moved if change[3] < change[2]]

    if args.update:
        args.baseline.write_text(render(merged(baseline, current, files)))
        for change in moved:
            out(f"recorded {_describe(change)}\n")
        return 0

    if rises:
        out(f"New ruff findings above {args.baseline}:\n")
        for change in rises:
            out(f"  {_describe(change)}\n")
            out("".join(f"{line}\n" for line in _findings_for(findings, change[0], change[1])))
        out("Fix them, or accept them on purpose with --update and commit the baseline.\n")
        return 1

    if falls and args.check:
        out(f"{args.baseline} records more findings than there are:\n")
        out("".join(f"  {_describe(change)}\n" for change in falls))
        out("Run ./scripts/analyze.sh ruff-ratchet locally and commit the lowered baseline.\n")
        return 1

    if falls:
        args.baseline.write_text(render(merged(baseline, current, files)))
        out(f"Lowered {args.baseline}; stage it with the fix:\n")
        out("".join(f"  {_describe(change)}\n" for change in falls))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
