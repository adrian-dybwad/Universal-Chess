# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the per-platform certificate removal steps on /cert-cleanup."""

import re
from functools import partial

import pytest

from universalchess import i18n
from universalchess.tls import build_cleanup_guides
from universalchess.tls.cleanup import Platform
from universalchess.tls.legacy import LegacyCaRecord

ENGLISH = partial(i18n.translate, "en")
GERMAN = partial(i18n.translate, "de")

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


def _steps(guide):
    return (*guide.list_steps, *guide.remove_steps, *guide.verify_steps, *guide.other_steps)


def _descriptions(guide):
    return [step.description for step in _steps(guide)]


@pytest.mark.parametrize("record", [FULL_RECORD, NAME_ONLY_RECORD, None])
def test_step_descriptions_avoid_root_and_ca_jargon(record):
    """Descriptions say "certificate", not "root" or "CA", outside quoted OS names.

    Why: the banners and the page's opening text dropped this jargon, but the
    steps beneath them still said "the root you want to remove" and "lists
    every root you installed". Failure: a description on some platform, with
    a full record, a name-only record, or none, uses the word again.
    """
    for platform, guide in build_cleanup_guides(record, ENGLISH).items():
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
    for platform, guide in build_cleanup_guides(record, ENGLISH).items():
        assert guide.other_steps, platform
        for step in guide.other_steps:
            assert step.command is None, f"{platform}: other certificates take no command"


def _list_commands(platform):
    guide = build_cleanup_guides(FULL_RECORD, ENGLISH)[platform]
    return [step.command for step in guide.list_steps if step.command]


SHA1_UPPER = FULL_RECORD.sha1.upper()
SHA256_COLONS = FULL_RECORD.sha256_display


def test_macos_lists_each_trusted_certificate_with_its_sha1_on_one_line():
    """macOS prints "SHA-1  name" for each trusted certificate, from both trust domains.

    Why: the removal commands delete by SHA-1, so a list of names alone did
    not let the reader see which entry a command removes, or remove another.
    The trust lists print names only, so each name is looked up in the
    keychains and matched exactly ("mkcert root@DGT-64" must not pick up
    "mkcert root@DGT-64-ZERO-2W"); a trusted name in no keychain is still
    printed. Failure: the list loses the SHA-1, matches names by substring,
    drops a trusted name it cannot find, or goes back to dumping the
    trust settings.
    """
    assert _list_commands(Platform.MAC) == [
        "{ security dump-trust-settings 2>/dev/null; sudo security dump-trust-settings -d; }"
        " | sed -n 's/^Cert [0-9]*: //p'"
        ' | while IFS= read -r n; do security find-certificate -a -Z -c "$n"'
        ' | awk -v n="$n" \'/^SHA-1 hash:/ {h=$3}'
        ' index($0, "\\"labl\\"<blob>=\\"" n "\\"") {print h "  " n; found=1}'
        ' END {if (!found) print "(in no keychain)  " n}\'; done | sort -u'
    ]


@pytest.mark.parametrize(
    ("platform", "fingerprint_printed"),
    [
        (Platform.WIN, "Format-Table NotBefore, Thumbprint, Subject, PSParentPath"),
        (Platform.LINUX, '-noout -subject -fingerprint -sha256 | tr "\\n" " "'),
    ],
)
def test_lists_print_the_fingerprint_the_removal_commands_use(platform, fingerprint_printed):
    """Windows lists the thumbprint (SHA-1); Linux lists each file's SHA-256 on one line.

    Why: Windows removes by thumbprint and Linux matches the SHA-256, so a
    list without them gives the reader nothing to match the commands
    against. Failure: the list omits the fingerprint, or Linux splits each
    certificate over several lines again.
    """
    assert any(fingerprint_printed in command for command in _list_commands(platform))


@pytest.mark.parametrize(
    ("platform", "fingerprint"),
    [
        (Platform.MAC, f"SHA-1 {SHA1_UPPER}"),
        (Platform.WIN, f"SHA-1 {SHA1_UPPER}"),
        (Platform.LINUX, f"SHA-256 {SHA256_COLONS}"),
    ],
)
def test_removal_steps_quote_the_fingerprint_their_command_uses(platform, fingerprint):
    """Each removal step with a command names the certificate by that command's fingerprint.

    Why: the macOS and Windows steps quoted the SHA-256 while their commands
    deleted by SHA-1, so the text and the command showed different numbers.
    Failure: a step quotes a fingerprint its command does not use.
    """
    guide = build_cleanup_guides(FULL_RECORD, ENGLISH)[platform]
    commanded = [step for step in guide.remove_steps if step.command]
    assert commanded
    for step in commanded:
        assert fingerprint in step.description, step.description


@pytest.mark.parametrize("record", [FULL_RECORD, NAME_ONLY_RECORD, None])
def test_steps_are_described_in_the_given_language_with_the_same_commands(record):
    """German guides translate every description and leave every command as it is.

    Why: the removal page was English on a board set to another language, and
    the commands are copied into terminals, so translating must never touch
    them. Failure: a German description equals the English one (untranslated)
    or shows a bundle key, or a command, the step count, or a tab label differs
    between the two languages.
    """
    english = build_cleanup_guides(record, ENGLISH)
    german = build_cleanup_guides(record, GERMAN)

    for platform in Platform:
        assert german[platform].label == english[platform].label
        english_steps, german_steps = _steps(english[platform]), _steps(german[platform])
        assert [step.command for step in german_steps] == [step.command for step in english_steps]
        for english_step, german_step in zip(english_steps, german_steps, strict=True):
            assert german_step.description != english_step.description, german_step.description
            assert "cert_cleanup." not in german_step.description, german_step.description


def test_without_a_record_the_removal_steps_already_cover_other_certificates():
    """With no recorded certificate, there is no separate section for other ones.

    Why: the removal steps are already the generic "find the one you want
    and remove it", so a second section would repeat them word for word.
    Failure: the generic steps appear twice on a fresh board's page.
    """
    for platform, guide in build_cleanup_guides(None, ENGLISH).items():
        assert guide.other_steps == (), platform
        assert guide.remove_steps, platform
