# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""What patch-koivisto-neon.sh does to a Koivisto checkout.

Why these tests exist
---------------------
Koivisto's NEON path is AArch64-only upstream, so both the board's source build
and the CI prebuilt rewrite it before compiling. The rewrite used to be two
copies of the same ``sed`` commands, one in the catalog and one in the CI
script, kept alike by hand. It is one script now, and a prebuilt built from it
is a modified Koivisto, which GPLv3 section 5(a) requires to say so, with a
date, in the files that changed.

The fixtures are the exact upstream lines (Luecx/Koivisto 6de225ad) the rewrite
keys on, so a test fails if the script stops matching what upstream ships.
"""

import os
import subprocess
from pathlib import Path

import pytest

import universalchess

PATCH_SCRIPT = Path(universalchess.__file__).resolve().parent / "scripts" / "patch-koivisto-neon.sh"
BASH = "/bin/bash"
SCRIPT_TIMEOUT_SECONDS = 30

DEFS_H = Path("src_files/nn/defs.h")
EVAL_CPP = Path("src_files/nn/eval.cpp")

MADD_DEFINE = "#define avx_madd_epi16(a, b)" + " " * 73 + "\\"
UPSTREAM_MADD = (
    "    (vpaddq_s32(vmull_s16(vget_low_s16(a), vget_low_s16(b)), vmull_high_s16(a, b)))"
)
PATCHED_MADD = (
    "    (vcombine_s32("
    "vpadd_s32(vget_low_s32(vmull_s16(vget_low_s16(a), vget_low_s16(b))), "
    "vget_high_s32(vmull_s16(vget_low_s16(a), vget_low_s16(b)))), "
    "vpadd_s32(vget_low_s32(vmull_s16(vget_high_s16(a), vget_high_s16(b))), "
    "vget_high_s32(vmull_s16(vget_high_s16(a), vget_high_s16(b))))))"
)
NEON_DEFS = """\
#elif defined(__ARM_NEON)
using avx_register_type_16 = int16x8_t;
using avx_register_type_32 = int32x4_t;
{madd_define}
{madd}
#define avx_add_epi32 vaddq_s32
#define avx_sub_epi32 vsubq_s32
#define avx_add_epi16 vaddq_s16
#define avx_sub_epi16 vsubq_s16
#define avx_max_epi16 vmaxq_s16
{load}
{store}
#endif
"""
UPSTREAM_DEFS_NEON = NEON_DEFS.format(
    madd_define=MADD_DEFINE,
    madd=UPSTREAM_MADD,
    load="#define avx_load_reg  vldrq_p128",
    store="#define avx_store_reg exit(-1)",
)
UPSTREAM_EVAL_NEON = """\
#if defined(__ARM_NEON)
    return vaddvq_s32(reg);
#else
"""

PATCHED_DEFS_NEON = NEON_DEFS.format(
    madd_define=MADD_DEFINE,
    madd=PATCHED_MADD,
    load="#define avx_load_reg(a) vld1q_s16((const int16_t*)(a))",
    store="#define avx_store_reg(a, b) vst1q_s16((int16_t*)(a), (b))",
)
PATCHED_EVAL_NEON = """\
#if defined(__ARM_NEON)
    { const int32x2_t r2 = vadd_s32(vget_low_s32(reg), vget_high_s32(reg)); \
return vget_lane_s32(vpadd_s32(r2, r2), 0); }
#else
"""

MODIFICATION_NOTICE_PREFIX = "// Modified by Universal Chess on "
AARCH64_ONLY_TOKENS = ("vldrq_p128", "exit(-1)", "vmull_high_s16", "vpaddq_s32", "vaddvq_s32")


def _checkout(
    root: Path, defs: str = UPSTREAM_DEFS_NEON, evaluation: str = UPSTREAM_EVAL_NEON
) -> Path:
    """Write a Koivisto checkout holding only the NEON excerpts the patch edits."""
    for relative, body in ((DEFS_H, defs), (EVAL_CPP, evaluation)):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    return root


def _patch(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - runs this repo's own script with fixed arguments
        [BASH, str(PATCH_SCRIPT), str(root)],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        timeout=SCRIPT_TIMEOUT_SECONDS,
        check=False,
    )


def _body_without_notice(path: Path) -> str:
    lines = path.read_text().splitlines(keepends=True)
    return "".join(line for line in lines if not line.startswith(MODIFICATION_NOTICE_PREFIX))


def test_every_aarch64_only_construct_is_rewritten(tmp_path):
    """Upstream's load, store, madd and horizontal sum become ARMv7-compatible NEON.

    Guards the rewrite itself, now that one script carries it for both builds.
    A replacement that stops matching leaves the upstream line in place, so the
    patched text differs from the expected and an AArch64-only token survives;
    armhf builds then fail to compile.
    """
    root = _checkout(tmp_path)

    result = _patch(root)

    assert result.returncode == 0, result.stderr
    assert _body_without_notice(root / DEFS_H) == PATCHED_DEFS_NEON
    assert _body_without_notice(root / EVAL_CPP) == PATCHED_EVAL_NEON
    for relative in (DEFS_H, EVAL_CPP):
        text = (root / relative).read_text()
        assert [token for token in AARCH64_ONLY_TOKENS if token in text] == []


def test_each_modified_file_states_that_it_was_modified_and_when(tmp_path):
    """Both rewritten files open with a dated notice naming the script.

    GPLv3 5(a) asks a conveyed modified work to carry prominent notices that it
    was modified, with a relevant date. Without the line, the prebuilt's source
    tarball holds changed upstream files that look unchanged.
    """
    root = _checkout(tmp_path)

    result = _patch(root)

    assert result.returncode == 0, result.stderr
    for relative in (DEFS_H, EVAL_CPP):
        first_line = (root / relative).read_text().splitlines()[0]
        assert first_line.startswith(MODIFICATION_NOTICE_PREFIX)
        assert "patch-koivisto-neon.sh" in first_line


def test_a_second_run_changes_nothing(tmp_path):
    """Patching an already patched checkout leaves it byte for byte the same.

    A board resumes a failed build in the same checkout, so the patch runs
    again over its own output. Regression: the notice is prepended a second
    time, or the rewrite fails because its upstream text is already gone.
    """
    root = _checkout(tmp_path)
    assert _patch(root).returncode == 0
    once = {relative: (root / relative).read_text() for relative in (DEFS_H, EVAL_CPP)}

    result = _patch(root)

    assert result.returncode == 0, result.stderr
    assert {relative: (root / relative).read_text() for relative in (DEFS_H, EVAL_CPP)} == once


@pytest.mark.parametrize(
    ("defs", "evaluation", "named_file"),
    [
        pytest.param(
            UPSTREAM_DEFS_NEON.replace(
                "#define avx_load_reg  vldrq_p128", "#define avx_load_reg(p) vldrq_p128(p)"
            ),
            UPSTREAM_EVAL_NEON,
            "nn/defs.h",
            id="load-macro-changed",
        ),
        pytest.param(
            UPSTREAM_DEFS_NEON,
            UPSTREAM_EVAL_NEON.replace("return vaddvq_s32(reg);", "return  vaddvq_s32(reg);"),
            "nn/eval.cpp",
            id="horizontal-sum-changed",
        ),
    ],
)
def test_an_upstream_change_the_patch_does_not_match_fails_the_build(
    tmp_path, defs, evaluation, named_file
):
    """When upstream reshapes a patched line, the script exits non-zero and names the file.

    Each case keeps the AArch64-only token but changes the text around it, so
    the replacement no longer matches. Before, the build went on and failed
    later as an ARMv7 compile error far from the cause; a prebuilt could also
    ship half-patched source.
    """
    root = _checkout(tmp_path, defs=defs, evaluation=evaluation)

    result = _patch(root)

    assert result.returncode != 0
    assert named_file in result.stderr


def test_a_missing_checkout_fails_without_creating_files(tmp_path):
    """A directory that is not a Koivisto checkout is refused and left as it was.

    Regression: the notice step creates src_files/nn/defs.h holding only the
    notice, and the build goes on to fail at make with an unrelated error.
    """
    result = _patch(tmp_path)

    assert result.returncode != 0
    assert list(tmp_path.iterdir()) == []
