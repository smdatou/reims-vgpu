#!/usr/bin/env bash
# Run from MSYS2 CLANG64 with the repository's Rust nightly on PATH.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ "${MSYSTEM:-}" == CLANG64 ]] || { echo 'Use MSYS2 CLANG64' >&2; exit 2; }
export REIMS_HOST_FIX_ROOT="$(cygpath -w "$PWD")"
export REIMS_HOST_FIX_JOBS="${REIMS_HOST_FIX_JOBS:-4}"
export CARGO_BUILD_JOBS="$REIMS_HOST_FIX_JOBS" CMAKE_BUILD_PARALLEL_LEVEL="$REIMS_HOST_FIX_JOBS"
export CC=clang CXX=clang++ AR=llvm-ar
export CC_x86_64_pc_windows_gnullvm=clang CXX_x86_64_pc_windows_gnullvm=clang++ AR_x86_64_pc_windows_gnullvm=llvm-ar
export CMAKE_GENERATOR='MSYS Makefiles' CMAKE_GENERATOR_x86_64_pc_windows_gnullvm='MSYS Makefiles'
export MSYS2_ARG_CONV_EXCL='-idirafter'
unset CARGO_TARGET_DIR
. scripts/internal/dev-env.sh
case "${1:-build}" in
  build|relink)
    export REIMS_HOST_FIX_PHASE="${1:-build}"
    cargo xtask dist --platform vulkan
    bash packaging/reims-go/build-qemu.sh
    ;;
  test)
    cargo test --locked --target x86_64-pc-windows-gnullvm -p reims-vgpu-window --lib -- \
      host_drop:: env::tests:: close::tests:: grab::tests:: native::sdl_thread::input:: \
      native::windows::text:: features_md_guards_exist drop_text text_drop
    cargo test --locked --target x86_64-pc-windows-gnullvm -p reims-vgpu --features testkit --lib -- graphics::tests::fixed_mode
    ;;
  *) echo 'Usage: bash packaging/reims-go/build-host.sh [build|relink|test]' >&2; exit 2 ;;
esac
