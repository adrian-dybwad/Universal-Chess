"""Tests for the per-platform certificate removal steps on /cert-cleanup."""

import re

import pytest

from universalchess.tls import build_cleanup_guides
from universalchess.tls.cleanup import Platform
from universalchess.tls.legacy import LegacyCaRecord

FULL_RECORD = LegacyCaRecord(common_name="mkcert test@board", sha256="a" * 64, sha1="b" * 40)
NAME_ONLY_RECORD = LegacyCaRecord(common_name="mkcert test@board", sha256=None, sha1=None)

# Names the operating systems and browsers themselves show, which the steps
# must quote as written for a reader to find them.
OS_TERMS = (
    "Trusted Root Certification Authorities",
    "Cert:\\LocalMachine\\Root",
    "Cert:\\CurrentUser\\Root",
)
# "CA" is matched case-sensitively so command names such as update-ca-trust pass.
JARGON = re.compile(r"\b(?i:roots?)\b|\bCAs?\b")


def _descriptions(guide):
    steps = (*guide.list_steps, *guide.remove_steps, *guide.verify_steps, *guide.other_steps)
    return [step.description for step in steps]


@pytest.mark.parametrize("record", [FULL_RECORD, NAME_ONLY_RECORD, None])
def test_step_descriptions_avoid_root_and_ca_jargon(record):
    """Descriptions say "certificate", not "root" or "CA", outside quoted OS names.

    Why: the banners and the page's opening text dropped this jargon, but the
    steps beneath them still said "the root you want to remove" and "lists
    every root you installed". Failure: a description on some platform, with
    a full record, a name-only record, or none, uses the word again.
    """
    for platform, guide in build_cleanup_guides(record).items():
        for description in _descriptions(guide):
            plain = description.replace(f'"{FULL_RECORD.common_name}"', "")
            for term in OS_TERMS:
                plain = plain.replace(term, "")
            assert not JARGON.search(plain), f"{platform}: {description}"


@pytest.mark.parametrize("record", [FULL_RECORD, NAME_ONLY_RECORD])
def test_every_platform_says_how_to_remove_other_added_certificates(record):
    """Each platform with a recorded certificate also says where to remove others.

    Why: the removal steps target only the board's old certificate, but any
    certificate a user added can make fake websites look genuine, and the
    page is the one place that walks through each trust store. Failure: a
    platform has no steps for other certificates, so its tab only removes
    the board's.
    """
    for platform, guide in build_cleanup_guides(record).items():
        assert guide.other_steps, platform
        for step in guide.other_steps:
            assert step.command is None, f"{platform}: other certificates take no command"


def _list_commands(platform):
    guide = build_cleanup_guides(FULL_RECORD)[platform]
    return [step.command for step in guide.list_steps if step.command]


def test_macos_lists_trusted_certificate_names_only():
    """macOS lists the names of trusted certificates in one command, one per line.

    Why: the list ran dump-trust-settings, which prints ten trust-setting
    lines per certificate, and dumped both keychains, which include
    certificates macOS stores but does not trust (developer certificates),
    so the reader could not find the names that matter. Failure: the list
    has more than one command, prints the trust settings, or dumps a keychain.
    """
    assert _list_commands(Platform.MAC) == [
        "{ security dump-trust-settings 2>/dev/null; sudo security dump-trust-settings -d; }"
        " | sed -n 's/^Cert [0-9]*: //p'"
    ]


def test_linux_lists_each_file_with_its_subject_on_one_line():
    """Linux prints each added certificate as its file and subject, without fingerprints.

    Why: the removal commands match the fingerprint themselves, so printing
    it in the list only adds a long line per certificate to read past.
    Failure: the list prints fingerprints again, or loses the file name the
    generic removal step tells the reader to delete.
    """
    anchors = _list_commands(Platform.LINUX)[:2]
    for command in anchors:
        assert "fingerprint" not in command
        assert 'echo "$f: $(openssl x509 -in "$f" -noout -subject)"' in command


def test_windows_lists_without_thumbprints():
    """Windows lists date, name, and store, without the 40-character thumbprint.

    Why: the removal commands carry the thumbprint themselves, and the
    column pushed the name the reader needs to the right. Failure: the
    thumbprint column is back, or the name or store column is gone.
    """
    (command,) = _list_commands(Platform.WIN)
    assert "Format-Table NotBefore, Subject, PSParentPath -AutoSize -Wrap" in command
    assert "Thumbprint" not in command


def test_without_a_record_the_removal_steps_already_cover_other_certificates():
    """With no recorded certificate, there is no separate section for other ones.

    Why: the removal steps are already the generic "find the one you want
    and remove it", so a second section would repeat them word for word.
    Failure: the generic steps appear twice on a fresh board's page.
    """
    for platform, guide in build_cleanup_guides(None).items():
        assert guide.other_steps == (), platform
        assert guide.remove_steps, platform
