#!/usr/bin/env bash
set -euo pipefail
root="$(cygpath -u "$REIMS_HOST_FIX_ROOT")"
build="$root/build/qemu"
dist="$root/target/dist-vulkan"
source="$root/vendor/qemu"
phase="${REIMS_HOST_FIX_PHASE:-build}"
jobs="${REIMS_HOST_FIX_JOBS:-4}"
export PATH="/clang64/bin:/usr/bin:$PATH"
expected=6770eb3195623444f7624ec2c86f2d998f54af14
actual="$(git -C "$source" rev-parse HEAD)"
[[ "$actual" == "$expected" ]] || { echo 'QEMU source is not the pinned upstream commit' >&2; exit 2; }
[[ -z "$(git -C "$source" status --porcelain --untracked-files=no)" ]] || { echo 'QEMU tracked source is modified; refusing an undeclared build' >&2; exit 2; }
for file in "$dist/lib/libreims_vgpu.a" "$dist/lib/pkgconfig/reims-vgpu.pc" "$dist/include/reims_vgpu.h"; do
  [[ -f "$file" ]] || { echo "Missing completed host dist: $file" >&2; exit 2; }
done
if [[ "$phase" != relink ]]; then
  packages=(git make mingw-w64-clang-x86_64-{clang,lld,pkgconf,meson,ninja,python,glib2,pixman,libslirp,gtk3,libusb,usbredir,gnutls,dtc,spice-protocol,spice,zstd})
  pacman -Q "${packages[@]}" || { echo 'Missing QEMU build dependencies' >&2; exit 3; }
  clang --version | head -n 1
  meson --version
  ninja --version
  pkg-config --modversion glib-2.0 pixman-1 slirp gtk+-3.0 libusb-1.0 libusbredirparser-0.5 gnutls spice-protocol spice-server libzstd
fi
if [[ "$phase" == probe ]]; then exit 0; fi
if [[ "$phase" == relink && ! -f "$build/build.ninja" ]]; then
  echo 'No existing QEMU build to relink; run -Phase Build first' >&2
  exit 2
fi
mkdir -p "$build"
export PKG_CONFIG_PATH="$dist/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
if [[ ! -f "$build/build.ninja" ]]; then
  cd "$build"
  "$source/configure" --prefix=/reims-ctl-qemu --bindir=bin \
    --target-list=x86_64-softmmu --enable-reims-vgpu \
    --enable-whpx --enable-spice-protocol --enable-spice --disable-sdl --enable-gtk \
    --enable-slirp --enable-libusb --enable-usb-redir --enable-gnutls --enable-zstd \
    --disable-guest-agent --extra-cflags=-Wno-pragma-pack \
    --disable-docs --disable-tests --disable-werror --disable-containers --container-command=no
  printf '%s\n' "$actual" > "$build/qemu-source"
  cp "$dist/lib/pkgconfig/reims-vgpu.pc" "$build/reims-vgpu.pc.configured"
else
  [[ "$(cat "$build/qemu-source")" == "$expected" ]] || { echo 'Cached QEMU build source mismatch; no files removed' >&2; exit 2; }
  cmp -s "$dist/lib/pkgconfig/reims-vgpu.pc" "$build/reims-vgpu.pc.configured" || { echo 'Host pkg-config flags changed; explicit Meson reconfigure required' >&2; exit 2; }
fi
# No cargo, guest driver generation, installation or VM command is run here.
# The static host archive is a Ninja dependency; after cargo xtask dist updates
# it, the same command relinks both Windows console and GUI executables.
ninja -C "$build" -j"$jobs" qemu-system-x86_64.exe qemu-system-x86_64w.exe
cp "$dist/bin/reims-vgpu-compile.exe" "$build/reims-vgpu-compile.exe"
sha256sum "$build/qemu-system-x86_64.exe" "$build/qemu-system-x86_64w.exe" "$dist/lib/libreims_vgpu.a"
