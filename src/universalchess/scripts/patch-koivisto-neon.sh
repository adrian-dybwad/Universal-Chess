#!/bin/bash
# =============================================================================
# Rewrite Koivisto's AArch64-only NEON code into NEON that ARMv7 also compiles
#
# Usage: patch-koivisto-neon.sh <koivisto checkout>
#
# Run by the board's Koivisto source build (the catalog's build_commands) and by
# the CI prebuilt build (ci-build-engines.sh), so both compile the same source.
#
# Upstream's NEON path does not build on 32-bit ARM, and its load/store macros
# do not build on either ARM:
#   - nn/defs.h load/store: vldrq_p128 (wrong type) / exit(-1) (a stub) ->
#     vld1q_s16 / vst1q_s16.
#   - nn/defs.h avx_madd_epi16: AArch64-only vmull_high_s16 + vpaddq_s32 ->
#     vmull_s16(vget_high_s16(...)) + vpadd_s32 / vcombine_s32.
#   - nn/eval.cpp horizontal sum: AArch64-only vaddvq_s32 -> vadd_s32 /
#     vpadd_s32 / vget_lane_s32.
# Every replacement is bit-identical (bench 3661572 on x86, arm64 and armv7l).
# The patterns key on the NEON right-hand sides only, so the x86 macros are
# untouched and a second run over patched source changes nothing.
#
# A file the rewrite changed gets a dated first line saying so. GPLv3 5(a)
# requires that of a modified Koivisto when it is conveyed, and the CI prebuilt
# conveys this source. MODIFIED_ON is the date the rewrite was written; change
# it whenever a replacement below changes.
#
# Exits non-zero, naming the file, when an AArch64-only construct is still
# present afterwards: upstream reshaped a line and the rewrite no longer
# matches it.
# =============================================================================

set -euo pipefail

MODIFIED_ON="2026-07-14"
NOTICE="// Modified by Universal Chess on ${MODIFIED_ON} (scripts/patch-koivisto-neon.sh): AArch64-only NEON replaced with NEON that ARMv7 also compiles."
AARCH64_ONLY_PATTERN='vldrq_p128|exit\(-1\)|vmull_high_s16|vpaddq_s32|vaddvq_s32'

checkout="${1:?usage: patch-koivisto-neon.sh <koivisto checkout>}"
defs="${checkout}/src_files/nn/defs.h"
evaluation="${checkout}/src_files/nn/eval.cpp"

for file in "$defs" "$evaluation"; do
    if [[ ! -f "$file" ]]; then
        echo "patch-koivisto-neon: ${file} not found; not a Koivisto checkout" >&2
        exit 1
    fi
done

# Applies the sed expressions to the file and, when that changed it and it has
# no notice yet, prepends the notice. Written through a temporary file, not
# sed -i, whose syntax differs between GNU and BSD sed.
rewrite() {
    local file="$1"
    shift
    local rewritten="${file}.neon-patch"
    sed "$@" "$file" > "$rewritten"
    if cmp -s "$file" "$rewritten"; then
        rm -f "$rewritten"
        return
    fi
    if [[ "$(head -n 1 "$rewritten")" != "$NOTICE" ]]; then
        { printf '%s\n' "$NOTICE"; cat "$rewritten"; } > "${rewritten}.noticed"
        mv "${rewritten}.noticed" "$rewritten"
    fi
    cat "$rewritten" > "$file"
    rm -f "$rewritten"
}

rewrite "$defs" \
    -e 's|#define avx_load_reg  *vldrq_p128|#define avx_load_reg(a) vld1q_s16((const int16_t*)(a))|' \
    -e 's|#define avx_store_reg  *exit(-1)|#define avx_store_reg(a, b) vst1q_s16((int16_t*)(a), (b))|' \
    -e 's|(vpaddq_s32(vmull_s16(vget_low_s16(a), vget_low_s16(b)), vmull_high_s16(a, b)))|(vcombine_s32(vpadd_s32(vget_low_s32(vmull_s16(vget_low_s16(a), vget_low_s16(b))), vget_high_s32(vmull_s16(vget_low_s16(a), vget_low_s16(b)))), vpadd_s32(vget_low_s32(vmull_s16(vget_high_s16(a), vget_high_s16(b))), vget_high_s32(vmull_s16(vget_high_s16(a), vget_high_s16(b))))))|'
rewrite "$evaluation" \
    -e 's|return vaddvq_s32(reg);|{ const int32x2_t r2 = vadd_s32(vget_low_s32(reg), vget_high_s32(reg)); return vget_lane_s32(vpadd_s32(r2, r2), 0); }|'

status=0
for file in "$defs" "$evaluation"; do
    if grep -Eq "$AARCH64_ONLY_PATTERN" "$file"; then
        echo "patch-koivisto-neon: ${file#"${checkout}"/src_files/} still holds AArch64-only NEON; upstream changed a line the rewrite matches" >&2
        grep -En "$AARCH64_ONLY_PATTERN" "$file" >&2
        status=1
    fi
done
exit "$status"
