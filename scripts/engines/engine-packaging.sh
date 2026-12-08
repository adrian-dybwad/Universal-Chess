# shellcheck shell=bash
# ============================================================================
# Packaging a prebuilt engine with what its license asks of whoever conveys it
# ============================================================================
#
# Sourced by ci-build-engines.sh. Each engine's <name>_build recipe clones it,
# records its source, copies its license files and stages its binary;
# build_engine then checks the result and moves it into the archive tree only
# when all of it is there. An engine missing any part ships nothing, and
# boards build it from source, which conveys nothing.
#
# What every shipped engine carries, under ARCHIVE_DIR/licenses/<name>/:
#   - its license files (copy_licenses, copy_license_header);
#   - SOURCE.txt and source.json naming the upstream repository and commit,
#     and the https address of the corresponding source (record_source).
# And beside the archive, in SOURCES_DIR, the corresponding source itself:
# the tree exactly as compiled (patched, submodules and fetched subprojects
# included, .git removed) plus the scripts that built it (BUILD_FILES).
# The installer refuses a prebuilt that arrives without its notices.
#
# Settings, set by the caller before sourcing:
#   PACKAGE_ARCH      arm64 | armhf, part of every published file name
#   ARCHIVE_DIR       tree packed into engines-<arch>.tar.gz
#   SOURCES_DIR       where <name>-<arch>-source.tar.gz files are written
#   STAGE_ROOT        scratch space for one engine's staged files
#   SOURCE_URL_BASE   https address the release serves SOURCES_DIR's files from
#   BUILD_FILES       array of files copied into every source tarball
#   SMOKE_SECONDS     how long a binary gets to answer UCI (default 600)
#
# Set by a recipe, inside its own subshell:
#   ENGINE_STAGE      (given) directory the recipe stages its files in
#   ENGINE_BINARY     binary path under the stage (default: <name>)
#   ENGINE_SMOKE      search | uci (default search; uci for an engine that
#                     cannot search without files the board fetches)
#   ENGINE_STATIC_OK  1 for a Go binary, static without glibc
#   ENGINE_MODIFIED   description of a modification made before the build,
#                     recorded in SOURCE.txt (GPLv3 5(a))
# ============================================================================

SUCCEEDED=()
FAILED=()

# Libraries a board has once the package is installed: glibc and the gcc
# runtime come with build-essential, libopenblas.so.0 with libopenblas0, and
# libz.so.1 with zlib1g, which Debian marks required. All are Depends of
# packaging/deb-root/DEBIAN/control or of those packages. libmvec.so.1 is
# glibc's vector math, in trixie's arm64 libc6 (the board floor is trixie);
# gcc calls it for math it vectorizes under -ffast-math (Demolito).
BOARD_LIBRARIES=(
	libc.so.6 libm.so.6 libmvec.so.1 libpthread.so.0 libdl.so.2 librt.so.1
	libstdc++.so.6 libgcc_s.so.1 libatomic.so.1
	libopenblas.so.0 libz.so.1
	ld-linux-aarch64.so.1 ld-linux-armhf.so.3
)

_notices_dir() {
	echo "${ENGINE_STAGE}/licenses/$1"
}

# compile_for_board_cpu <wrapper dir> <compiler flag>...
# Put wrappers for the C and C++ compilers first on PATH that drop every
# -march=native, -mcpu=native and -mtune=native and pass the given flags
# ahead of the rest, so flags a recipe names itself still override them.
# Under QEMU /proc/cpuinfo describes the host, not the emulated CPU, so
# "native" compiles for whatever the runner is: on armhf it left NEON off,
# and on newer cores it emits instructions a Pi lacks.
compile_for_board_cpu() {
	local dir="$1" tool real
	shift
	mkdir -p "${dir}"
	for tool in cc c++ gcc g++ clang clang++; do
		real="$(command -v "${tool}")" || continue
		[[ "${real}" == "${dir}/"* ]] && continue
		{
			printf '#!/bin/bash\nargs=()\nfor arg in "$@"; do\n'
			printf '\tcase "${arg}" in\n\t-march=native | -mcpu=native | -mtune=native) ;;\n'
			printf '\t*) args+=("${arg}") ;;\n\tesac\ndone\n'
			printf 'exec %q' "${real}"
			printf ' %q' "$@"
			printf ' "${args[@]}"\n'
		} > "${dir}/${tool}"
		chmod +x "${dir}/${tool}"
	done
	export PATH="${dir}:${PATH}"
}

_source_archive_name() {
	echo "$1-${PACKAGE_ARCH}-source"
}

# record_source <name> <tree> [excluded relative path]...
# Snapshot <tree> as the corresponding source of <name> and write its
# notices. Call it after every fetch and patch, and before compiling.
record_source() {
	local name="$1" tree="$2"
	shift 2
	local commit upstream base url scratch
	if [[ ! "${SOURCE_URL_BASE}" =~ ^https://[A-Za-z0-9._~:/@%+-]+$ ]]; then
		echo "record_source: SOURCE_URL_BASE must be an https address, got '${SOURCE_URL_BASE}'" >&2
		return 1
	fi
	commit="$(git -C "${tree}" rev-parse HEAD)"
	upstream="$(git -C "${tree}" remote get-url origin)"
	# Both are written into JSON and a notice, so they are held to shapes
	# that need no escaping.
	if [[ ! "${commit}" =~ ^[0-9a-f]{40}$ ]]; then
		echo "record_source: ${tree} HEAD is not a commit: '${commit}'" >&2
		return 1
	fi
	if [[ ! "${upstream}" =~ ^https://[A-Za-z0-9._~:/@%+-]+$ ]]; then
		echo "record_source: ${tree} origin is not an https address: '${upstream}'" >&2
		return 1
	fi
	base="$(_source_archive_name "${name}")"
	url="${SOURCE_URL_BASE}/${base}.tar.gz"

	scratch="$(mktemp -d)"
	cp -R "${tree}" "${scratch}/${base}"
	find "${scratch}/${base}" -name .git -prune -exec rm -rf {} +
	local excluded
	for excluded in "$@"; do
		rm -rf "${scratch:?}/${base}/${excluded}"
	done
	mkdir -p "${scratch}/${base}/universal-chess-build"
	cp "${BUILD_FILES[@]}" "${scratch}/${base}/universal-chess-build/"
	mkdir -p "${SOURCES_DIR}"
	# COPYFILE_DISABLE keeps a macOS tar from adding ._ metadata entries.
	COPYFILE_DISABLE=1 tar -czf "${SOURCES_DIR}/${base}.tar.gz" -C "${scratch}" "${base}"
	rm -rf "${scratch}"

	local notices
	notices="$(_notices_dir "${name}")"
	mkdir -p "${notices}"
	printf '{"engine": "%s", "arch": "%s", "source_url": "%s", "upstream_repository": "%s", "upstream_commit": "%s"}\n' \
		"${name}" "${PACKAGE_ARCH}" "${url}" "${upstream}" "${commit}" >"${notices}/source.json"
	{
		echo "${name} in this archive was built for ${PACKAGE_ARCH} from"
		echo "  ${upstream}"
		echo "at commit ${commit}."
		if [[ -n "${ENGINE_MODIFIED:-}" ]]; then
			echo
			echo "Modified before building: ${ENGINE_MODIFIED}"
		fi
		echo
		echo "The corresponding source of this build, with the scripts that built"
		echo "it, is published beside this archive on the same release:"
		echo "  ${url}"
		echo
		echo "The license files in this directory are the ones that source carries."
	} >"${notices}/SOURCE.txt"
}

# copy_licenses <name> <root> <into> <relative path>...
# Copy each license file under <root> into the notices, at <into>/<path>
# ("." for the top). Fails on the first one that does not exist.
copy_licenses() {
	local name="$1" root="$2" into="$3"
	shift 3
	local notices path
	notices="$(_notices_dir "${name}")/${into}"
	for path in "$@"; do
		if [[ ! -f "${root}/${path}" ]]; then
			echo "copy_licenses: ${name}: ${root}/${path} does not exist" >&2
			return 1
		fi
		mkdir -p "$(dirname "${notices}/${path}")"
		cp "${root}/${path}" "${notices}/${path}"
	done
}

# copy_license_header <name> <root> <relative path>
# Write the leading /* ... */ comment of a source file as
# <basename>-notice.txt, for engines that state their terms only there.
copy_license_header() {
	local name="$1" root="$2" path="$3" notices header
	notices="$(_notices_dir "${name}")"
	header="$(awk 'NR == 1 && !/^\/\*/ { exit } { print } /\*\// { exit }' "${root}/${path}")"
	if [[ -z "${header}" ]]; then
		echo "copy_license_header: ${name}: ${root}/${path} does not open with a comment" >&2
		return 1
	fi
	mkdir -p "${notices}"
	printf '%s\n' "${header}" >"${notices}/$(basename "${path}")-notice.txt"
}

# check_links <binary> <static ok: 0|1>
# Fail unless every library the binary needs is one a board has.
check_links() {
	local binary="$1" static_ok="$2" dynamic needed library
	dynamic="$(readelf -d "${binary}")" || return 1
	if grep -q 'There is no dynamic section' <<<"${dynamic}"; then
		if [[ "${static_ok}" == 1 ]]; then
			return 0
		fi
		echo "check_links: ${binary} is static, so it carries glibc" >&2
		return 1
	fi
	needed="$(sed -n 's/.*(NEEDED).*\[\(.*\)\].*/\1/p' <<<"${dynamic}")"
	while read -r library; do
		[[ -z "${library}" ]] && continue
		if [[ " ${BOARD_LIBRARIES[*]} " != *" ${library} "* ]]; then
			echo "check_links: ${binary} needs ${library}, which a board does not have" >&2
			return 1
		fi
	done <<<"${needed}"
}

_engine_running() {
	[[ " $(jobs -rp | tr '\n' ' ') " == *" $1 "* ]]
}

# uci_smoke <binary> <search|uci>
# Run the binary from its own directory and fail unless it answers: uciok
# for uci, a bestmove for a shallow search. Bounded by SMOKE_SECONDS.
uci_smoke() (
	# A write to an engine that has died must fail the check, not kill the build.
	trap '' PIPE
	local binary="$1" mode="$2" commands expect scratch pid writer deadline
	case "${mode}" in
	search)
		commands=$'uci\nisready\nposition startpos\ngo depth 4'
		expect=bestmove
		;;
	uci)
		commands=uci
		expect=uciok
		;;
	*)
		echo "uci_smoke: unknown mode '${mode}'" >&2
		return 2
		;;
	esac
	scratch="$(mktemp -d)"
	mkfifo "${scratch}/in"
	(cd "$(dirname "${binary}")" && exec "${binary}") <"${scratch}/in" >"${scratch}/out" 2>&1 &
	pid=$!
	exec {writer}>"${scratch}/in"
	printf '%s\n' "${commands}" >&"${writer}"
	deadline=$((SECONDS + ${SMOKE_SECONDS:-600}))
	while ! grep -q "^${expect}" "${scratch}/out" && _engine_running "${pid}" \
		&& ((SECONDS < deadline)); do
		sleep 0.2
	done
	if _engine_running "${pid}"; then
		printf 'quit\n' >&"${writer}"
	fi
	exec {writer}>&-
	# Closing stdin ends a well-behaved engine too; one still running is hung.
	deadline=$((SECONDS + 5))
	while _engine_running "${pid}" && ((SECONDS < deadline)); do
		sleep 0.2
	done
	if _engine_running "${pid}"; then
		kill "${pid}"
	fi
	# The answer decides, not the exit status: an engine may exit non-zero on
	# quit, and under the caller's set -e a bare wait would end this function
	# before the engine's output is shown.
	wait "${pid}" || true
	if grep -q "^${expect}" "${scratch}/out"; then
		rm -rf "${scratch}"
		return 0
	fi
	echo "uci_smoke: ${binary} gave no ${expect}; it printed:" >&2
	tail -n 20 "${scratch}/out" >&2
	rm -rf "${scratch}"
	return 1
)

# Fail unless the stage holds what a shipped engine must: notices with a
# source address, a license file beside them, a source tarball, and a binary
# a board can link and run.
_verify_stage() {
	local name="$1" notices binary
	notices="$(_notices_dir "${name}")"
	if [[ ! -f "${notices}/source.json" || ! -f "${SOURCES_DIR}/$(_source_archive_name "${name}").tar.gz" ]]; then
		echo "build_engine: ${name}: no source recorded" >&2
		return 1
	fi
	if [[ -z "$(find "${notices}" -type f ! -name source.json ! -name SOURCE.txt -print -quit)" ]]; then
		echo "build_engine: ${name}: no license file copied" >&2
		return 1
	fi
	binary="${ENGINE_STAGE}/${ENGINE_BINARY:-${name}}"
	if [[ ! -x "${binary}" ]]; then
		echo "build_engine: ${name}: ${binary} is not an executable" >&2
		return 1
	fi
	check_links "${binary}" "${ENGINE_STATIC_OK:-0}"
	uci_smoke "${binary}" "${ENGINE_SMOKE:-search}"
}

# build_engine <name>
# Run <name>_build and ship its stage when it is complete. A failure leaves
# nothing of the engine in ARCHIVE_DIR or SOURCES_DIR.
build_engine() {
	local name="$1" stage status
	stage="${STAGE_ROOT}/${name}"
	rm -rf "${stage}"
	mkdir -p "${stage}" "${ARCHIVE_DIR}"
	echo "=== Building ${name} (${PACKAGE_ARCH}) ==="
	# Run as a plain command, not as an `if` condition: bash ignores set -e in
	# a subshell whose status a condition tests, which let a failed step pass.
	(
		set -e
		ENGINE_STAGE="${stage}"
		"${name}_build"
		_verify_stage "${name}"
	)
	status=$?
	if [[ "${status}" -eq 0 ]]; then
		cp -R "${stage}/." "${ARCHIVE_DIR}/"
		SUCCEEDED+=("${name}")
		echo "--- ${name}: OK ---"
	else
		rm -f "${SOURCES_DIR}/$(_source_archive_name "${name}").tar.gz"
		FAILED+=("${name}")
		echo "!!! ${name}: FAILED (skipped) !!!"
	fi
	rm -rf "${stage}"
}
