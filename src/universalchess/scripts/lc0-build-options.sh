# shellcheck shell=bash
# =============================================================================
# The lc0 release every build of it uses, and the meson options for that release
#
# Sourced by build-maia.sh (the on-device Maia install), ci-build-engines.sh
# (the release prebuilts) and build-lc0.sh (build.sh --with-lc0). The options
# depend on the release: lc0 v0.32.1 declares no `nvcc` option, and meson setup
# aborts on an option the release does not declare, so the tag and the list
# change together, here.
#
# Defines a variable and functions only, so sourcing it leaves the shell's
# options and traps as they were.
# =============================================================================

LC0_VERSION="v0.32.1"

# Every meson option for a CPU-only (BLAS) build on this machine, one per line.
lc0_meson_options() {
    printf '%s\n' \
        "--buildtype=release" \
        "-Ddefault_library=static" \
        "-Dblas=true" \
        "-Dopenblas=true" \
        "-Dplain_cuda=false" \
        "-Dcudnn=false" \
        "-Dopencl=false" \
        "-Ddx=false" \
        "-Donednn=false" \
        "-Dmetal=disabled" \
        "-Dispc=false" \
        "-Dpopcnt=false" \
        "-Df16c=false" \
        "-Dpext=false" \
        "-Dgtest=false" \
        "-Donnx=false" \
        "-Dpython_bindings=false"
    arch_meson_options
}

# Meson options that depend on the CPU this build is running on, one per line.
#
# Kept separate from the rest of the option list so the arch-specific decisions --
# the two that have each already cost a failed build -- can be exercised directly
# for boards that are not on hand.
arch_meson_options() {
    local arch
    arch="$(uname -m)"

    # Disable LTO on 32-bit ARM.
    #
    # lc0's meson.build pins b_lto=true, so the release build does a whole-program
    # LTO link of lc0 + abseil. On 32-bit that link exhausts the process's ~3 GB
    # virtual address-space ceiling and clang's linker dies with a Segmentation
    # fault -- NOT an OOM kill, so swap cannot help (the limit is address space, not
    # RAM). Every translation unit compiles fine; only the final link fails. 64-bit
    # has the address space, so LTO stays on there. abseil inherits the global
    # b_lto, but set it explicitly too so no LTO bitcode survives in its archives to
    # re-trigger LTO codegen at link time.
    if [[ "$arch" != "aarch64" ]]; then
        echo "-Db_lto=false"
        echo "-Dabseil-cpp:b_lto=false"
    fi

    # Disable NEON on ARMv6, which has no NEON unit.
    #
    # lc0's `neon` option defaults to true and its meson.build then adds -mfpu=neon
    # through cc.get_supported_arguments(). That guard only drops flags the compiler
    # rejects, and clang accepts -mfpu=neon while targeting ARMv6 -- so the flag
    # survives and NEON instructions are emitted for a core that cannot execute
    # them. The build succeeds and the binary dies with "Illegal instruction" on its
    # first evaluation (upstream lc0 issue #1551). Only ARMv6 is affected; ARMv7 and
    # ARMv8 have NEON and would lose real speed if this were applied broadly.
    if [[ "$arch" == armv6* ]]; then
        # Aim clang at the CPU this board actually has.
        #
        # Raspbian's clang defaults to armv7-a (__ARM_ARCH 7) even on a Pi Zero W,
        # whose ARM1176JZF-S is armv6. Everything it emits then dies with SIGILL --
        # including the trivial program meson compiles and *runs* as its
        # configure-time sanity check, so the build failed at "Executables created
        # by cpp compiler clang++ are not runnable" before touching lc0's sources.
        # Raspbian's gcc already defaults to armv6+fp hard-float, which is why the
        # other engines build here and only Maia, which uses clang, did not.
        #
        # Set for both languages because meson sanity-checks each separately and
        # abseil compiles C as well as C++. These reach the sanity check, which
        # -Dneon=false alone does not fix: that only stops lc0 adding NEON on top
        # of a baseline that was already wrong.
        local armv6_flags="-mcpu=arm1176jzf-s -mfpu=vfp -mfloat-abi=hard"
        echo "-Dcpp_args=$armv6_flags"
        echo "-Dc_args=$armv6_flags"
        echo "-Dneon=false"
    fi
}
