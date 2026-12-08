#!/usr/bin/env bash
# ============================================================================
# CI engine builder (runs inside the QEMU arch container)
# ============================================================================
#
# Builds the prebuilt chess-engine binaries for one target architecture,
# each with its license files and source, under engine-binaries/:
#   <arch>/                       packed into engines-<arch>.tar.gz
#   <arch>/licenses/<engine>/     license files, SOURCE.txt, source.json
#   sources/<engine>-<arch>-source.tar.gz
# All of them go on one release, so the source of every binary is offered
# from the same place for as long as the binary is. engine-packaging.sh does
# the packaging and checks; each recipe below clones, records the source once
# it is complete (submodules, patches, configure-time downloads), copies the
# license files the engine ships, and stages its binary.
#
# Why per-engine isolation:
#   Each engine builds in its own subshell. A single engine failing (an upstream
#   makefile change, a 32-bit incompatibility, a flaky download, a missing
#   license file) is logged and skipped instead of aborting the run. The
#   on-device source build remains the fallback for any engine missing from
#   the archive, so shipping a partial archive is strictly better than none.
#
# Every archive is compiled for the oldest CPU of the boards it is for
# (board_cpu_flags), and the container runs with QEMU_CPU set to that CPU
# (Cortex-A53 for arm64, Cortex-A7 for armhf). Several makefiles and lc0's
# meson build ask for -march=native, which under QEMU names the host, so
# compile_for_board_cpu swaps it for the board's flags. Every binary is run
# before it ships, so one still using an instruction that CPU lacks fails
# here instead of with SIGILL on a board.
#
# Not built: Berserk and Reckless. The network each embeds comes from a
# repository that states no license (jhonnold/berserk-networks,
# codedeliveryservice/RecklessNetworks), so it cannot be conveyed; boards
# build them. Their recipes are kept for when the authors license them.
#
# Architecture notes:
#   - Weiss is 64-bit-only: TTIndex (transposition.h) uses the Lemire reduction
#     `((unsigned __int128)key * count) >> 64`, and __int128 is absent on 32-bit
#     ARM, so it builds only for arm64.
#   - Koivisto builds on both arm64 and armhf. Its upstream ARM NEON path is
#     AArch64-only as shipped (broken load/store placeholders vldrq_p128/exit(-1),
#     plus AArch64-only vmull_high_s16, vpaddq_s32, vaddvq_s32), so the build runs
#     src/universalchess/scripts/patch-koivisto-neon.sh, which rewrites all of
#     them to a portable NEON path that also compiles on ARMv7. A PGO link
#     fix (-fprofile-update=single) is needed because armv7 libgcov lacks the
#     atomic value-profiler symbols. Patched builds produce a bit-identical bench
#     (3661572) to x86 on both arches.
#   - Arasan is 64-bit-only and pinned to a release tag. It requires clang (g++
#     rejects its NEON vector-type conversions) and BUILD_TYPE=neon (its non-SIMD
#     NNUE path is disabled by a static_assert), drops the Makefile's gold linker
#     (removed from binutils 2.44), and ships its NNUE network beside the binary.
#     32-bit ARM has no SIMD path in Arasan, so it builds only for arm64.
#   - Rodent IV needs -latomic on 32-bit ARM (8-byte std::atomic lowers to
#     libatomic calls); forced in with --no-as-needed because the recipe places
#     LDFLAGS before the objects.
#
# Usage: ci-build-engines.sh <arch>          build, where <arch> is arm64 | armhf
#        ci-build-engines.sh --list <arch>   print the engines built for <arch>
#        ci-build-engines.sh --board-cpu-flags <arch>   print its compiler flags
# Environment: SOURCE_URL_BASE, the https address the release serves its
# files from (https://github.com/<repo>/releases/download/<tag>); for a local
# run, ONLY_ENGINES="claudia koivisto" builds just those.
# Exit status: 0 whenever the run completes (a missing engine is non-fatal); a
# per-engine summary is printed so failures are visible in the CI log.
# ============================================================================

set -u

# Every arch builds these; Weiss and Arasan are 64-bit-only (see above).
ENGINES_EVERY_ARCH=(koivisto ethereal demolito rodentIV ct800 smallbrain zahak claudia maia)
ENGINES_ARM64_ONLY=(weiss arasan)

_all_engines_for_arch() {
	case "$1" in
	arm64) echo "${ENGINES_ARM64_ONLY[@]}" "${ENGINES_EVERY_ARCH[@]}" ;;
	armhf) echo "${ENGINES_EVERY_ARCH[@]}" ;;
	*)
		echo "unknown arch '$1' (arm64 | armhf)" >&2
		return 1
		;;
	esac
}

# The arch's engines, narrowed to ONLY_ENGINES when set (for a local run);
# a name the arch does not build is ignored.
engines_for_arch() {
	local engines engine
	engines="$(_all_engines_for_arch "$1")" || return 1
	if [[ -z "${ONLY_ENGINES:-}" ]]; then
		echo "${engines}"
		return
	fi
	for engine in ${engines}; do
		if [[ " ${ONLY_ENGINES} " == *" ${engine} "* ]]; then
			echo "${engine}"
		fi
	done
}

# Compiler flags for the oldest board CPU an archive is for, the CPUs
# prebuilt_runs_on_cpu (engine_manager.py) admits: plain ARMv8-A for arm64,
# ARMv7-A with NEON for armhf (Koivisto's NNUE has no scalar path).
board_cpu_flags() {
	case "$1" in
	arm64) echo "-march=armv8-a" ;;
	armhf) echo "-march=armv7-a -mfpu=neon-vfpv4 -mfloat-abi=hard" ;;
	*)
		echo "unknown arch '$1' (arm64 | armhf)" >&2
		return 1
		;;
	esac
}

if [[ "${1:-}" == --list ]]; then
	engines_for_arch "${2:?usage: ci-build-engines.sh --list <arch>}"
	exit
fi
if [[ "${1:-}" == --board-cpu-flags ]]; then
	board_cpu_flags "${2:?usage: ci-build-engines.sh --board-cpu-flags <arch>}"
	exit
fi

ARCH="${1:?usage: ci-build-engines.sh <arch>}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SCRIPTS_DIR="${REPO_DIR}/src/universalchess/scripts"
ENGINE_BINARIES="${REPO_DIR}/engine-binaries"

PACKAGE_ARCH="${ARCH}"
ARCHIVE_DIR="${ENGINE_BINARIES}/${ARCH}"
SOURCES_DIR="${ENGINE_BINARIES}/sources"
STAGE_ROOT=/tmp/engine-stage
SOURCE_URL_BASE="${SOURCE_URL_BASE:?set SOURCE_URL_BASE to the release download address}"
# The scripts that control the builds, which GPLv3 counts as part of each
# binary's corresponding source.
BUILD_FILES=(
	"${REPO_DIR}/scripts/engines/ci-build-engines.sh"
	"${REPO_DIR}/scripts/engines/engine-packaging.sh"
	"${REPO_DIR}/.github/workflows/build-engines.yml"
	"${SCRIPTS_DIR}/patch-koivisto-neon.sh"
	"${SCRIPTS_DIR}/lc0-build-options.sh"
)
# shellcheck source=engine-packaging.sh
source "${REPO_DIR}/scripts/engines/engine-packaging.sh"

# Not called; see "Not built" above.
berserk_build() {
	git clone --depth 1 https://github.com/jhonnold/berserk.git /tmp/berserk
	cd /tmp/berserk/src
	# TODO: `make build` runs download-network, so record_source has to follow
	# it, and the network needs a license before this can ship.
	make build ARCH=native CC=gcc EXE=berserk
	record_source berserk /tmp/berserk
	copy_licenses berserk /tmp/berserk . LICENSE
	cp berserk "${ENGINE_STAGE}/"
}

ethereal_build() {
	git clone --depth 1 https://github.com/AndyGrant/Ethereal.git /tmp/ethereal
	record_source ethereal /tmp/ethereal
	copy_licenses ethereal /tmp/ethereal . LICENSE
	# Ethereal's Makefile defaults to CC=clang; pin CC=gcc so the prebuilt is
	# built with the same compiler the on-device source fallback uses (engine
	# deps provide gcc, not clang).
	cd /tmp/ethereal/src && make -j2 CC=gcc EXE=ethereal
	cp ethereal "${ENGINE_STAGE}/"
}

demolito_build() {
	git clone --depth 1 https://github.com/lucasart/Demolito.git /tmp/demolito
	record_source demolito /tmp/demolito
	copy_licenses demolito /tmp/demolito . license
	# The makefile lives in src/ (there is no root makefile), so build there --
	# matches the device's `cd src && make`. Pin CC=gcc so the prebuilt uses the
	# same compiler as the on-device build (the makefile defaults to clang).
	cd /tmp/demolito/src && make -j"$(nproc)" CC=gcc
	cp demolito "${ENGINE_STAGE}/"
}

weiss_build() {
	git clone --depth 1 https://github.com/TerjeKir/weiss.git /tmp/weiss
	record_source weiss /tmp/weiss
	copy_licenses weiss /tmp/weiss . COPYING.txt
	cd /tmp/weiss/src && make -j"$(nproc)" EXE=weiss
	cp weiss "${ENGINE_STAGE}/"
}

koivisto_build() {
	# Builds for both arm64 and armhf. Upstream's ARM NEON path is AArch64-only as
	# shipped; patch-koivisto-neon.sh, the board's own source build's rewrite,
	# turns it into NEON that ARMv7 also compiles and marks the files it changed.
	# PGO fix: the default `openbench` goal builds with -fprofile-generate, which
	# under -pthread needs atomic value-profiler gcov symbols that armv7 libgcov
	# lacks (link fails with __gcov_*_profiler_atomic); -fprofile-update=single uses
	# the non-atomic counters and links on both arches (PGO is kept for speed).
	# The NNUE net is embedded via INCBIN from the networks submodule
	# (Luecx/KoivistoNetworks, MIT), fetched here so the source records it.
	git clone --depth 1 https://github.com/Luecx/Koivisto.git /tmp/koivisto
	git -C /tmp/koivisto submodule update --init --depth 1
	bash "${SCRIPTS_DIR}/patch-koivisto-neon.sh" /tmp/koivisto
	ENGINE_MODIFIED="patch-koivisto-neon.sh (in universal-chess-build/) rewrites"
	ENGINE_MODIFIED+=" src_files/nn/defs.h and src_files/nn/eval.cpp so their NEON"
	ENGINE_MODIFIED+=" path compiles for ARMv7; each file says so on its first line."
	record_source koivisto /tmp/koivisto
	copy_licenses koivisto /tmp/koivisto . LICENSE.md networks/LICENSE
	cd /tmp/koivisto/src_files
	make EXE=koivisto PGO_PRE_FLAGS='-fprofile-generate -fprofile-update=single -lgcov'
	cp koivisto "${ENGINE_STAGE}/"
}

rodentIV_build() {
	git clone --depth 1 https://github.com/nescitus/rodent-iv.git /tmp/rodent
	record_source rodentIV /tmp/rodent
	copy_licenses rodentIV /tmp/rodent . LICENSE
	cd /tmp/rodent/sources
	local ldflags="-s -lm"
	if [ "${ARCH}" = "armhf" ]; then
		ldflags="${ldflags} -Wl,--no-as-needed -latomic"
	fi
	make -j"$(nproc)" EXENAME=../rodentIV LDFLAGS="${ldflags}"
	# The catalog's extra_files: the installer refuses an archive without them.
	cp -R /tmp/rodent/rodentIV /tmp/rodent/personalities /tmp/rodent/books "${ENGINE_STAGE}/"
}

ct800_build() {
	git clone --depth 1 https://github.com/bcm314/CT800.git /tmp/ct800
	record_source ct800 /tmp/ct800
	copy_licenses ct800 /tmp/ct800 . COPYING.txt AUTHORS.txt
	cd /tmp/ct800/source/application-uci && mkdir -p output && bash make_ct800_raspi.sh
	cp output/CT800_* "${ENGINE_STAGE}/ct800"
}

smallbrain_build() {
	git clone --depth 1 https://github.com/Disservin/Smallbrain.git /tmp/smallbrain
	record_source smallbrain /tmp/smallbrain
	copy_licenses smallbrain /tmp/smallbrain . LICENSE
	cd /tmp/smallbrain/src && make -j2 EXE=smallbrain
	cp smallbrain "${ENGINE_STAGE}/"
}

claudia_build() {
	# Sources and Makefile are in the repo root (no src/ subdir); the default
	# `make` target builds a `claudia` binary there. Portable C99 with no x86
	# intrinsics and a gcc-pinned Makefile with no -march, so it builds on both
	# arm64 and armhf -- matches the device's `make`.
	git clone --depth 1 https://github.com/antoniogarro/Claudia.git /tmp/claudia
	record_source claudia /tmp/claudia
	# No license file: the BSD terms are in main.c's header, and random.h's
	# Mersenne Twister carries its own, and both ask binaries to reproduce them.
	copy_license_header claudia /tmp/claudia main.c
	copy_license_header claudia /tmp/claudia random.h
	cd /tmp/claudia && make -j"$(nproc)"
	cp claudia "${ENGINE_STAGE}/"
}

arasan_build() {
	# arm64-only. Pinned to a tagged release: master's NEON path has regressed
	# and won't compile. Submodules carry the Syzygy probing code (Fathom, MIT)
	# and the NNUE network, both required.
	git clone --depth 1 --branch v25.4 --recurse-submodules --shallow-submodules \
		https://github.com/jdart1/arasan-chess.git /tmp/arasan
	record_source arasan /tmp/arasan
	copy_licenses arasan /tmp/arasan . LICENSE src/syzygy/LICENSE
	cd /tmp/arasan/src
	# CC=clang++   : g++ rejects Arasan's NEON vector-type conversions; clang is the
	#                compiler doc/BUILD.md requires for ARM.
	# BUILD_TYPE=neon: mandatory -- the non-SIMD NNUE path is disabled by a
	#                static_assert, and neon is the only ARM SIMD path.
	# LDFLAGS=...   : drops the Makefile's hardcoded -fuse-ld=gold (gold was removed
	#                from binutils 2.44 / Trixie); the default bfd linker is used.
	# EXE=arasan    : fixes the output to ../bin/arasan (else arasanx-64).
	make -j2 CC=clang++ EXE=arasan BUILD_TYPE=neon LDFLAGS="-O3 -fno-rtti -DNDEBUG"
	cp ../bin/arasan "${ENGINE_STAGE}/"
	# The network goes beside the binary, as the catalog's extra_files *.nnue
	# says; copied by glob so bumping the tag ships whatever network it embeds.
	cp ../network/*.nnue "${ENGINE_STAGE}/"
}

zahak_build() {
	# Zahak's main package is in the zahak/ subdir and engine/nn.go is generated
	# by the Makefile's netgen step from default.nn, so a bare `go build` fails.
	# `make` runs netgen then builds to bin/zahak. CGO_ENABLED=0 avoids fathom's
	# Syzygy C code (no C toolchain assumed) -- matches the on-device build.
	git clone --depth 1 https://github.com/amanjpro/zahak.git /tmp/zahak
	record_source zahak /tmp/zahak
	copy_licenses zahak /tmp/zahak . LICENSE
	# The Go runtime is linked in, so its BSD notice goes with the binary.
	# Debian leaves Go's LICENSE out of GOROOT; the copyright file of the
	# package providing `go` carries it in full (its "License: Go" paragraph).
	local go_package
	go_package="$(dpkg -S "$(go env GOROOT)/bin/go" | cut -d: -f1)"
	copy_licenses zahak "/usr/share/doc/${go_package}" go-runtime copyright
	cd /tmp/zahak && make FLAGS=CGO_ENABLED=0
	cp bin/zahak "${ENGINE_STAGE}/"
	# Go links statically and without glibc.
	ENGINE_STATIC_OK=1
}

# Not called; see "Not built" above.
reckless_build() {
	# Reckless is a Rust engine (edition 2024, needs Rust >= 1.88). The trixie
	# container's apt rustc is 1.85 -- too old -- so bootstrap a pinned rustup
	# toolchain, the same approach as the on-device build.
	export RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo
	curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | \
		sh -s -- -y --profile minimal --default-toolchain 1.88.0
	. "${CARGO_HOME}/env"
	git clone --depth 1 --branch v0.9.0 https://github.com/codedeliveryservice/Reckless.git /tmp/reckless
	cd /tmp/reckless
	# TODO: the network is fetched by the build, so record_source has to follow
	# that fetch, and the network needs a license before this can ship.
	record_source reckless /tmp/reckless
	copy_licenses reckless /tmp/reckless . LICENSE
	# `--no-default-features` disables the syzygy feature (its only clang
	# caller); RUSTFLAGS is a portable baseline rather than native.
	RUSTFLAGS="-C target-cpu=generic" cargo rustc --release --no-default-features -- --emit link=reckless
	cp reckless "${ENGINE_STAGE}/"
}

maia_build() {
	# The tag and meson options are the on-device build's, so the prebuilt is the
	# binary a board would build for itself.
	# shellcheck source=../../src/universalchess/scripts/lc0-build-options.sh
	source "${SCRIPTS_DIR}/lc0-build-options.sh"
	git clone --depth 1 --branch "${LC0_VERSION}" --recurse-submodules \
		https://github.com/LeelaChessZero/lc0.git /tmp/lc0
	cd /tmp/lc0
	local meson_opts
	mapfile -t meson_opts < <(lc0_meson_options)
	CC=clang CXX=clang++ meson setup build/release "${meson_opts[@]}"
	# meson setup downloads the subprojects it builds (Abseil among them), so
	# the source is recorded after it; the configured build dir and meson's
	# download cache are not source.
	record_source maia /tmp/lc0 build subprojects/packagecache
	local subproject_licenses
	mapfile -t subproject_licenses < <(find subprojects -mindepth 2 -maxdepth 2 -type f \
		\( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' \) | sort)
	if [[ " ${subproject_licenses[*]} " != *" subprojects/abseil-cpp-"* ]]; then
		echo "maia: no Abseil license under subprojects/ (found: ${subproject_licenses[*]:-none})" >&2
		return 1
	fi
	copy_licenses maia /tmp/lc0 . COPYING AUTHORS "${subproject_licenses[@]}"
	ninja -C build/release -j2

	# lc0 alone: the board fetches the nets from their authors after installing
	# it (EngineManager.install_engine), so the archive conveys none of them.
	mkdir -p "${ENGINE_STAGE}/maia"
	cp build/release/lc0 "${ENGINE_STAGE}/maia/lc0"
	ENGINE_BINARY=maia/lc0
	# lc0 cannot search without a net, so it is asked only for the handshake.
	ENGINE_SMOKE=uci
}

board_flags="$(board_cpu_flags "${ARCH}")" || exit 1
# shellcheck disable=SC2086 # one flag per word
compile_for_board_cpu "${STAGE_ROOT}-compilers" ${board_flags}

for engine in $(engines_for_arch "${ARCH}"); do
	build_engine "${engine}"
done

echo "=== ${ARCH} build summary ==="
echo "Succeeded (${#SUCCEEDED[@]}): ${SUCCEEDED[*]:-none}"
echo "Failed (${#FAILED[@]}): ${FAILED[*]:-none}"
echo "=== staged files ==="
find "${ARCHIVE_DIR}" "${SOURCES_DIR}" -maxdepth 2 -print | sort

# Non-fatal: package whatever built. The device falls back to source build for
# anything missing.
exit 0
