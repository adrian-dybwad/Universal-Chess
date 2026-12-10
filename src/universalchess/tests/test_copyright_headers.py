# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for ``scripts/copyright_headers.py``, which marks the files the owner wrote.

A copyright line claims authorship, so the tool may only add one to a file in
which every surviving line was written under one of the owner's commit
identities, and which carries nothing copied in from outside the repository.
The identities come from the clone's local git config (``uc.copyright.owner``),
so no email address is committed to the repository.
These tests build throwaway repositories with real commits by more than one
author, run the script against them, and read the files and the report it
leaves. Real ``git blame`` is used because the decision rests on it: a fake
would not show whether moved code or a formatting commit changes who a line is
credited to.
"""

import ast
import json
import os
import shutil
import subprocess  # nosec B404 - runs git and this repo's own script with fixed argv
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "copyright_headers.py"
COMMITTED_CONFIG = REPO_ROOT / "scripts" / "config" / "copyright.json"
OWNER_KEY = "uc.copyright.owner"
RUFF = shutil.which("ruff") or str(Path(sys.executable).with_name("ruff"))

OWNER = "owner@example.invalid"
OWNER_ALIAS = "owner-board@example.invalid"
OTHER = "other@example.invalid"
HOLDER = "Test Holder"
VENDOR_PATH = "vendor/driver.py"
VENDOR_REASON = "ported vendor driver"

DEFAULT_DATE = "2026-03-01T12:00:00"
YEAR = "2026"

# Report prefixes are the script's output contract; each skip names its reason.
MARKED = "marked"
SKIPPED = "skipped"
REASON_OTHER_AUTHORS = "other authors"
REASON_OUTSIDE_ORIGIN = "outside origin"
REASON_THIRD_PARTY = "third-party notice"
REASON_HAS_NOTICE = "already has a copyright notice"
REASON_EMPTY = "empty"
REASON_UNATTRIBUTED = "lines only an ignored revision accounts for"

PROJECT_LINES = (
    "# This file is part of the Universal-Chess project\n"
    "# ( https://github.com/adrian-dybwad/Universal-Chess )\n"
)
FORK_LINES = (
    "# This project started as a fork of DGTCentaur Mods by EdNekebno\n"
    "# ( https://github.com/EdNekebno/DGTCentaur )\n"
)
LICENSE_LINES = (
    "# Licensed under the GNU General Public License v3.0 or later.\n"
    "# See LICENSE.md for details.\n"
)
DOCSTRING_MODULE = '"""Doc."""\n\nVALUE = 1\n'

# A block long enough for git's copy detection, which ignores short matches.
MOVED_FUNCTION = (
    "def reconcile_inventory(warehouse_records, shipment_manifest):\n"
    "    remaining_inventory = dict(warehouse_records)\n"
    "    for article_number, shipped_quantity in shipment_manifest.items():\n"
    "        remaining_inventory[article_number] -= shipped_quantity\n"
    "    return remaining_inventory\n"
)


def standard_header(years=YEAR):
    """The header the script writes on a file that has none."""
    return f"# Copyright (C) {years} {HOLDER}\n#\n{PROJECT_LINES}#\n{LICENSE_LINES}\n"


class Repo:
    """A throwaway repository whose commits carry chosen authors and dates."""

    def __init__(self, path: Path, owners=(OWNER, OWNER_ALIAS)):
        self.path = path
        path.mkdir()
        self.config = path.parent / f"{path.name}-copyright.json"
        self.config.write_text(
            json.dumps({"holder": HOLDER, "outside_origin": {VENDOR_PATH: VENDOR_REASON}})
        )
        self.git("init", "-b", "main")
        for owner in owners:
            self.git("config", "--add", OWNER_KEY, owner)

    def git(self, *args, committer_date=None):
        env = dict(os.environ)
        if committer_date is not None:
            env["GIT_COMMITTER_DATE"] = committer_date
        return subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-c", "commit.gpgsign=false", *args],  # noqa: S607
            cwd=str(self.path),
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )

    def commit(self, email, files, date=DEFAULT_DATE):
        """Write ``files`` (path -> content, None deletes) and commit them as ``email``."""
        for relative, content in files.items():
            target = self.path / relative
            if content is None:
                self.git("rm", "-q", relative)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
            self.git("add", relative)
        self.git(
            "-c",
            f"user.email={email}",
            "-c",
            "user.name=Committer",
            "commit",
            "-q",
            "--author",
            f"Author <{email}>",
            "--date",
            date,
            "-m",
            f"Commit by {email}.",
            committer_date=date,
        )
        return self.git("rev-parse", "HEAD").stdout.strip()

    def run(self, *args):
        return subprocess.run(  # noqa: S603 - fixed argv: this interpreter, this repo's script
            [sys.executable, str(SCRIPT), "--config", str(self.config), *args],
            cwd=str(self.path),
            capture_output=True,
            text=True,
            check=False,
        )

    def read(self, relative):
        return (self.path / relative).read_text()


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path / "repo")


def report_line(result, relative):
    """The one report line about ``relative``, or None when the script did not mention it."""
    lines = [line for line in result.stdout.splitlines() if f" {relative}" in line]
    assert len(lines) <= 1, result.stdout
    return lines[0] if lines else None


def test_an_owned_file_gets_the_header_above_its_docstring(repo):
    """The basic case: a file only the owner wrote is marked.

    Why: this is the change the tool exists to make, and ruff's CPY001 is what
    the header has to satisfy. How the regression manifests: the file is
    unchanged or differs from the expected text, the module docstring is no
    longer the first statement (ast returns None), or ruff still reports CPY001.
    """
    repo.commit(OWNER, {"mod.py": DOCSTRING_MODULE})

    result = repo.run("--apply")

    assert result.returncode == 0, result.stdout + result.stderr
    assert repo.read("mod.py") == standard_header() + DOCSTRING_MODULE
    assert ast.get_docstring(ast.parse(repo.read("mod.py"))) == "Doc."
    assert report_line(result, "mod.py") == f"{MARKED} mod.py ({YEAR})"
    if Path(RUFF).is_file():
        lint = subprocess.run(  # noqa: S603 - fixed argv: the venv's ruff
            [RUFF, "check", "--isolated", "--preview", "--select", "CPY001", "mod.py"],
            cwd=str(repo.path),
            capture_output=True,
            text=True,
            check=False,
        )
        assert lint.returncode == 0, lint.stdout


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            '#!/usr/bin/env python3\n"""Doc."""\n',
            "#!/usr/bin/env python3\n" + standard_header() + '"""Doc."""\n',
            id="shebang-stays-first",
        ),
        pytest.param(
            "# Title\n#\n"
            + PROJECT_LINES
            + "#\n"
            + FORK_LINES
            + "#\n# Prose line.\n#\n"
            + LICENSE_LINES
            + "\nimport os\n",
            f"# Title\n#\n# Copyright (C) {YEAR} {HOLDER}\n#\n"
            + PROJECT_LINES
            + "#\n# Prose line.\n#\n"
            + LICENSE_LINES
            + "\nimport os\n",
            id="existing-block-keeps-its-prose-and-drops-the-fork-lines",
        ),
        pytest.param(
            PROJECT_LINES + "#\n" + LICENSE_LINES + "\nX = 1\n",
            f"# Copyright (C) {YEAR} {HOLDER}\n#\n"
            + PROJECT_LINES
            + "#\n"
            + LICENSE_LINES
            + "\nX = 1\n",
            id="existing-block-without-a-title",
        ),
        pytest.param(
            "# Helpers for the tests.\n\nX = 1\n",
            standard_header() + "# Helpers for the tests.\n\nX = 1\n",
            id="unrelated-leading-comment-stays-below",
        ),
        pytest.param("X = 1\n", standard_header() + "X = 1\n", id="code-only"),
    ],
)
def test_the_header_goes_where_the_file_shape_needs_it(repo, source, expected):
    """Each shape of file start gets the header in the right place.

    Why: 67 files start with a shebang, which must stay on line 1 or the script
    no longer runs; 63 already carry a project block whose prose would be lost
    if it were replaced, and 16 of those carry the fork lines the owner asked to
    drop from files that are wholly theirs. How the regression manifests: the
    file differs from ``expected`` -- a shebang below the header, a duplicated
    project block, lost prose, or fork lines left in.
    """
    repo.commit(OWNER, {"mod.py": source})

    result = repo.run("--apply")

    assert result.returncode == 0, result.stdout + result.stderr
    assert repo.read("mod.py") == expected


def _line_by_another_author(repo):
    repo.commit(OWNER, {"mod.py": "X = 1\n"})
    repo.commit(OTHER, {"mod.py": "X = 1\nY = 2\n"})
    return "mod.py", f"{REASON_OTHER_AUTHORS}: {OTHER}"


def _listed_as_outside_origin(repo):
    repo.commit(OWNER, {VENDOR_PATH: "X = 1\n"})
    return VENDOR_PATH, f"{REASON_OUTSIDE_ORIGIN}: {VENDOR_REASON}"


def _carries_a_third_party_notice(repo):
    repo.commit(
        OWNER,
        {"mod.py": "# Permission is hereby granted, free of charge, to any person\n\nX = 1\n"},
    )
    return "mod.py", REASON_THIRD_PARTY


def _already_has_a_notice(repo):
    repo.commit(OWNER, {"mod.py": "# Copyright (C) 2020 Someone Else\n\nX = 1\n"})
    return "mod.py", REASON_HAS_NOTICE


def _is_empty(repo):
    repo.commit(OWNER, {"pkg/__init__.py": ""})
    return "pkg/__init__.py", REASON_EMPTY


@pytest.mark.parametrize(
    "arrange",
    [
        _line_by_another_author,
        _listed_as_outside_origin,
        _carries_a_third_party_notice,
        _already_has_a_notice,
        _is_empty,
    ],
)
def test_a_file_that_is_not_wholly_the_owners_is_left_alone(repo, arrange):
    """Every reason a file must not be marked leaves it untouched and is reported.

    Why: a wrong copyright line claims someone else's work, which is worse than
    a missing one. Blame cannot see code copied in from outside the repository,
    so a reviewed outside-origin list and a third-party-notice check stand
    beside it. How the regression manifests: the file's text changes, or the
    report line is missing or names a different reason.
    """
    relative, reason = arrange(repo)
    before = repo.read(relative)

    result = repo.run("--apply")

    assert result.returncode == 0, result.stdout + result.stderr
    assert repo.read(relative) == before
    assert report_line(result, relative) == f"{SKIPPED} {relative}: {reason}"


def test_a_copyright_inside_a_string_is_not_a_notice(repo):
    """Copyright text in code, such as test data, does not count as the file's notice.

    Why: two test files hold a vendor's "Copyright (c) 2021 DGT" string near the
    top. ruff's pattern matches it, but it says nothing about who holds the file,
    so the owner's header still belongs there. How the regression manifests:
    ``mod.py`` is skipped as already having a notice.
    """
    source = 'BANNER = b"Copyright (c) 2021 DGT"\n'
    repo.commit(OWNER, {"mod.py": source})

    result = repo.run("--apply")

    assert report_line(result, "mod.py") == f"{MARKED} mod.py ({YEAR})"
    assert repo.read("mod.py") == standard_header() + source


def test_every_owner_identity_counts_as_the_owner(repo):
    """Lines from any of the owner's identities leave the file the owner's.

    Why: the owner committed from more than one identity (a workstation and the
    board itself). How the regression manifests: the file is skipped as having
    other authors, naming the alias.
    """
    repo.commit(OWNER, {"mod.py": "X = 1\n"})
    repo.commit(OWNER_ALIAS, {"mod.py": "X = 1\nY = 2\n"})

    result = repo.run("--apply")

    assert report_line(result, "mod.py") == f"{MARKED} mod.py ({YEAR})"


def test_the_years_span_the_owners_commits_only(repo):
    """The year range runs from the owner's first commit to their last.

    Why: the years state when the owner's work was written. Another author's
    earlier commit whose lines are all gone is not part of it. How the
    regression manifests: the range starts at 2021 (the other author's year),
    or collapses to one year.
    """
    repo.commit(OTHER, {"mod.py": "OLD_VALUE = 1\n"}, date="2021-05-01T12:00:00")
    repo.commit(OWNER, {"mod.py": "NEW_VALUE = 2\n"}, date="2024-05-01T12:00:00")
    repo.commit(OWNER, {"mod.py": "NEW_VALUE = 2\nMORE = 3\n"}, date="2026-05-01T12:00:00")

    result = repo.run("--apply")

    assert report_line(result, "mod.py") == f"{MARKED} mod.py (2024-2026)"
    assert repo.read("mod.py").startswith(f"# Copyright (C) 2024-2026 {HOLDER}\n")


def test_code_copied_from_another_authors_file_stays_theirs(repo):
    """Lines the owner copied out of another author's file are still credited to that author.

    Why: much of this tree was split out of DGTCentaurMods files, and blame
    without copy detection credits a moved line to whoever moved it. The source
    file is left unchanged in the copying commit, the case that needs
    ``-C -C``. How the regression manifests: ``moved.py`` is marked.
    """
    repo.commit(OTHER, {"original.py": MOVED_FUNCTION})
    repo.commit(OWNER, {"moved.py": MOVED_FUNCTION + "\nEXTRA = 1\n"})

    result = repo.run("--apply")

    assert report_line(result, "moved.py") == f"{SKIPPED} moved.py: {REASON_OTHER_AUTHORS}: {OTHER}"
    assert repo.read("moved.py") == MOVED_FUNCTION + "\nEXTRA = 1\n"


def test_a_formatting_commit_in_the_ignore_list_takes_no_credit(repo):
    """A reformat listed in ``.git-blame-ignore-revs`` does not make the lines the owner's.

    Why: the tree was reformatted with ruff in commits by the owner, which
    rewrote lines other authors wrote. How the regression manifests:
    ``mod.py`` is marked, because blame credits the reformat.
    """
    repo.commit(OTHER, {"mod.py": "x=[1,2,3]\ny={'a':1}\n"})
    _ignore(repo, repo.commit(OWNER, {"mod.py": 'x = [1, 2, 3]\ny = {"a": 1}\n'}))

    result = repo.run("--apply")

    assert report_line(result, "mod.py") == f"{SKIPPED} mod.py: {REASON_OTHER_AUTHORS}: {OTHER}"


def _ignore(repo, revision):
    repo.commit(OWNER, {".git-blame-ignore-revs": f"{revision}\n"})


@pytest.mark.parametrize(
    ("zeta_author", "expected"),
    [
        pytest.param(
            OTHER, f"{SKIPPED} mod.py: {REASON_OTHER_AUTHORS}: {OTHER}", id="another-authors-line"
        ),
        pytest.param(OWNER, f"{MARKED} mod.py ({YEAR})", id="the-owners-own-line"),
    ],
)
def test_a_line_an_ignored_reformat_reordered_keeps_its_author(repo, zeta_author, expected):
    """A line blame can only credit to an ignored reformat is traced to the reformat's parent.

    Why: when a reformat reorders lines inside one hunk, blame cannot map some
    of them back past it and credits them to the ignored commit itself, which
    is the owner's. The import sort did this to 21 files in the tree. Here
    ``zeta,`` is moved below ``alpha,`` and plain blame credits every line to
    the owner. The reformat only moves words, so the parent lines with the same
    words name the author. How the regression manifests: another author's line
    leaves the file marked, or the owner's own reordered line keeps it from
    being marked.
    """
    repo.commit(OWNER, {"mod.py": "from m import (\n    alpha,\n)\n"})
    repo.commit(zeta_author, {"mod.py": "from m import (\n    zeta,\n    alpha,\n)\n"})
    _ignore(repo, repo.commit(OWNER, {"mod.py": "from m import (\n    alpha,\n    zeta,\n)\n"}))

    result = repo.run("--apply")

    assert report_line(result, "mod.py") == expected


def test_a_line_whose_words_the_reformats_parent_lacks_is_unattributed(repo):
    """A word line an ignored commit introduced, found nowhere before it, has no known author.

    Why: a commit on the ignore list is meant to only reformat, but nothing
    enforces that; one that added a line leaves that line with no author to
    trace, and claiming it would rest on the ignore list being right. How the
    regression manifests: ``mod.py`` is marked.
    """
    repo.commit(OWNER, {"mod.py": "X = 1\n"})
    _ignore(repo, repo.commit(OWNER, {"mod.py": "X = 1\nimport sys\n"}))
    before = repo.read("mod.py")

    result = repo.run("--apply")

    assert report_line(result, "mod.py") == f"{SKIPPED} mod.py: {REASON_UNATTRIBUTED}"
    assert repo.read("mod.py") == before


def test_blank_lines_an_ignored_reformat_added_belong_to_no_one(repo):
    """Lines with no word in them, added by an ignored reformat, leave the file the owner's.

    Why: the formatter added blank lines and closing brackets to most files,
    and those carry no one's authorship. Treating them as unattributed would
    skip nearly every file the formatter touched. How the regression
    manifests: ``mod.py`` is skipped as unattributed.
    """
    repo.commit(OWNER, {"mod.py": "import os\nVALUE = os.sep\n"})
    _ignore(repo, repo.commit(OWNER, {"mod.py": "import os\n\n\nVALUE = os.sep\n"}))

    result = repo.run("--apply")

    assert report_line(result, "mod.py") == f"{MARKED} mod.py ({YEAR})"


def test_a_dry_run_reports_the_plan_and_writes_nothing(repo):
    """Without ``--apply`` the script reports what it would do and changes no file.

    Why: the owner reviews the plan before a thousand files change. How the
    regression manifests: the file gains a header, or the plan omits it.
    """
    repo.commit(OWNER, {"mod.py": DOCSTRING_MODULE})

    result = repo.run("--dry-run")

    assert result.returncode == 0, result.stdout + result.stderr
    assert repo.read("mod.py") == DOCSTRING_MODULE
    assert report_line(result, "mod.py") == f"{MARKED} mod.py ({YEAR})"


def test_applying_twice_changes_nothing_the_second_time(repo):
    """A second run finds the header it wrote and leaves the file alone.

    Why: the tool is re-run as files are added, and a second header, or a
    second copyright line in a project block, would be a corruption. How the
    regression manifests: the text changes on the second run, or the report
    does not say the notice is already there.
    """
    repo.commit(OWNER, {"mod.py": DOCSTRING_MODULE})
    repo.run("--apply")
    once = repo.read("mod.py")
    repo.commit(OWNER, {"mod.py": once})

    result = repo.run("--apply")

    assert repo.read("mod.py") == once
    assert report_line(result, "mod.py") == f"{SKIPPED} mod.py: {REASON_HAS_NOTICE}"


def test_without_an_owner_identity_the_script_refuses_to_run(tmp_path):
    """No ``uc.copyright.owner`` in the clone's git config is an error, not an empty claim.

    Why: the identities live only in local config, so a fresh clone has none.
    Running on would report every file as another author's, which reads as a
    finding about the tree when it is a missing setting. How the regression
    manifests: exit status 0, or the file changes, or the message does not name
    the setting.
    """
    bare = Repo(tmp_path / "repo", owners=())
    bare.commit(OWNER, {"mod.py": "X = 1\n"})

    result = bare.run("--apply")

    assert result.returncode == 2
    assert OWNER_KEY in result.stderr
    assert bare.read("mod.py") == "X = 1\n"


def test_the_committed_config_names_no_email_address():
    """The repository's own config holds the holder and the outside-origin list only.

    Why: the owner chose to keep commit identities out of committed files; they
    belong in local git config. How the regression manifests: the config gains
    an address (an ``@``) or an identity list.
    """
    config = json.loads(COMMITTED_CONFIG.read_text())

    assert set(config) == {"holder", "outside_origin"}
    assert "@" not in COMMITTED_CONFIG.read_text()


def test_only_the_named_paths_are_judged(repo):
    """Paths on the command line limit the run to those files.

    Why: a new file is marked on its own, without touching the rest of the
    tree. How the regression manifests: ``other.py`` gains a header, or appears
    in the report.
    """
    repo.commit(OWNER, {"mod.py": "X = 1\n", "other.py": "Y = 1\n"})

    result = repo.run("--apply", "mod.py")

    assert report_line(result, "mod.py") == f"{MARKED} mod.py ({YEAR})"
    assert report_line(result, "other.py") is None
    assert repo.read("other.py") == "Y = 1\n"
