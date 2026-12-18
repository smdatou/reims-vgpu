#!/usr/bin/env python3
"""Build a local Windows runtime using the pinned P1 payload. No installation or VM actions."""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import struct
import subprocess
import sys
import tarfile

from paths import BASE_DIR, DOWNLOADS, WORKTREE, ZSTD, host_diff

HERE = Path(__file__).resolve().parent
BUILD = WORKTREE / "build/qemu"
BASE = BASE_DIR / "reims-runtime-win-x64-85d71eb-p1.tar.zst"
BASE_SHA = "8a8bc26f00c32ef8aabdf3feb12ed8da6602da5884b420b6508f588dececef66"
BASE_NAME = "reims-runtime-win-x64-85d71eb-p1"
UPSTREAM = "85d71eb0220e3e71d7670c792057a36fe324b54c"
QEMU_COMMIT = "6770eb3195623444f7624ec2c86f2d998f54af14"
REPLACEMENTS = {
    "qemu/bin/qemu-system-x86_64.exe": BUILD / "qemu-system-x86_64.exe",
    "qemu/bin/qemu-system-x86_64w.exe": BUILD / "qemu-system-x86_64w.exe",
    "qemu/bin/reims-vgpu-compile.exe": BUILD / "reims-vgpu-compile.exe",
}
PATCH_REL = "patches/host-windows.patch"
LOCK_REL = "patches/build-cargo-lock.patch"


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_bytes(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def native_command(args, *, cwd=None, check=True):
    return subprocess.run([str(a) for a in args], cwd=cwd, check=check,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def git(*args: str, root=WORKTREE) -> bytes:
    return native_command(["git", "-C", root, *args]).stdout


def safe_rel(name: str) -> str:
    path = PurePosixPath(name)
    if not name or path.is_absolute() or any(p in (".", "..") for p in path.parts) or "\\" in name or ":" in name or "\0" in name:
        raise ValueError(f"unsafe archive member {name!r}")
    return name


class BaseTar:
    def __enter__(self):
        self.proc = subprocess.Popen([str(ZSTD), "-d", "-q", "-c", str(BASE)],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.tar = tarfile.open(fileobj=self.proc.stdout, mode="r|", bufsize=1024*1024)
        return self.tar

    def __exit__(self, kind, value, trace):
        self.tar.close()
        self.proc.stdout.close()
        if kind:
            self.proc.terminate()
        error = self.proc.stderr.read()
        code = self.proc.wait()
        self.proc.stderr.close()
        if not kind and code:
            raise RuntimeError(f"base decompression failed: {error.decode(errors='replace')}")


def load_base():
    if sha(BASE) != BASE_SHA:
        raise ValueError("immutable p1 archive SHA256 mismatch")
    files, dlls, hashes, manifest = {}, {}, {}, None
    with BaseTar() as archive:
        for member in archive:
            prefix = BASE_NAME + "/"
            if not member.name.startswith(prefix) or not member.isfile():
                raise ValueError(f"unexpected base member {member.name!r}")
            rel = safe_rel(member.name[len(prefix):])
            if rel.casefold() in files:
                raise ValueError("case-colliding base member")
            files[rel.casefold()] = (rel, member.size)
            stream = archive.extractfile(member)
            if rel == "manifest.json" or rel.lower().endswith(".dll"):
                data = stream.read()
                hashes[rel] = digest(data)
                if rel == "manifest.json":
                    manifest = json.loads(data)
                else:
                    dlls[rel] = data
            else:
                hashes[rel] = hashlib.file_digest(stream, "sha256").hexdigest()
    if not manifest or manifest["commit"] != "85d71eb-p1" or manifest["full_commit"] != UPSTREAM:
        raise ValueError("unexpected p1 manifest provenance")
    expected = manifest["sha256"]
    if set(expected) != set(hashes) - {"manifest.json"}:
        raise ValueError("base manifest file set does not match archive")
    for rel, wanted in expected.items():
        if hashes[rel] != wanted:
            raise ValueError(f"base payload hash mismatch: {rel}")
    if len(files) != manifest["file_count"] or sum(size for _, size in files.values()) != manifest["raw_bytes"]:
        raise ValueError("base manifest count/size does not match archive")
    return manifest, files, dlls


@dataclass
class PE:
    imports: list[tuple[str, list[str | int], str]]
    exports: dict[str | int, str | None]


def parse_pe(data: bytes) -> PE:
    """Read x64 PE imports, delay imports, exports and export forwarders; no DLL load."""
    def unpack(fmt, at):
        size = struct.calcsize(fmt)
        if at < 0 or at + size > len(data):
            raise ValueError("PE table lies outside the file")
        return struct.unpack_from(fmt, data, at)

    if data[:2] != b"MZ":
        raise ValueError("not a PE executable")
    pe, = unpack("<I", 0x3C)
    if data[pe:pe+4] != b"PE\0\0":
        raise ValueError("missing PE signature")
    machine, sections, _, _, _, optional_size, _ = unpack("<HHIIIHH", pe+4)
    opt = pe + 24
    magic, = unpack("<H", opt)
    if machine != 0x8664 or magic != 0x20B:
        raise ValueError("runtime dependency is not an amd64 PE32+ image")
    image_base, = unpack("<Q", opt+24)
    headers, = unpack("<I", opt+60)
    count, = unpack("<I", opt+108)
    ranges = []
    for i in range(sections):
        virtual_size, virtual_at, raw_size, raw_at = unpack("<IIII", opt+optional_size+i*40+8)
        ranges.append((virtual_at, max(virtual_size, raw_size), raw_at, raw_size))

    def offset(rva):
        if 0 <= rva < headers:
            return rva
        for start, size, raw, raw_size in ranges:
            if start <= rva < start+size and rva-start < raw_size:
                return raw+rva-start
        raise ValueError("PE RVA has no file bytes")

    def string_at(rva):
        at = offset(rva)
        end = data.find(b"\0", at, min(len(data), at+65536))
        if end < 0:
            raise ValueError("unterminated PE name")
        return data[at:end].decode("ascii")

    def directory(index):
        return unpack("<II", opt+112+index*8) if index < count else (0, 0)

    def thunks(rva, va=False):
        result = []
        for i in range(len(data)//8):
            value, = unpack("<Q", offset(rva+i*8))
            if value == 0:
                return result
            if value & (1 << 63):
                result.append(value & 0xFFFF)
            else:
                result.append(string_at(value - image_base + 2 if va else value + 2))
        raise ValueError("unterminated PE thunk table")

    imports = []
    rva, size = directory(1)
    if rva:
        for i in range(size//20+1):
            original, timestamp, forward, name, first = unpack("<IIIII", offset(rva)+i*20)
            if not any((original, timestamp, forward, name, first)):
                break
            imports.append((string_at(name).lower(), thunks(original or first), "import"))
        else:
            raise ValueError("unterminated PE import descriptors")
    rva, size = directory(13)
    if rva:
        for i in range(size//32+1):
            fields = unpack("<IIIIIIII", offset(rva)+i*32)
            if not any(fields):
                break
            attributes, name, _, first, original, _, _, _ = fields
            va = not bool(attributes & 1)
            convert = lambda v: v-image_base if va else v
            imports.append((string_at(convert(name)), thunks(convert(original or first), va), "delay-import"))
        else:
            raise ValueError("unterminated PE delay-import descriptors")
    exports = {}
    rva, size = directory(0)
    if rva:
        base, functions, names, address_table, name_table, ord_table = unpack("<IIIIII", offset(rva)+16)
        for i in range(functions):
            function, = unpack("<I", offset(address_table+i*4))
            if function:
                exports[base+i] = string_at(function) if rva <= function < rva+size else None
        for i in range(names):
            name, = unpack("<I", offset(name_table+i*4))
            ordinal, = unpack("<H", offset(ord_table+i*2))
            if base+ordinal in exports:
                exports[string_at(name)] = exports[base+ordinal]
    return PE(imports, exports)


def dll_closure(replacements: dict[str, Path], dll_bytes: dict[str, bytes]):
    providers, parsed = {}, {}
    for rel, data in dll_bytes.items():
        # New executables are in qemu/bin; do not pretend a DLL in a plugin
        # subdirectory is on the Windows executable's ordinary search path.
        if PurePosixPath(rel).parent.as_posix() != "qemu/bin":
            continue
        name = PurePosixPath(rel).name.lower()
        if name in providers:
            raise ValueError(f"ambiguous packaged DLL {name}")
        providers[name] = rel
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    system_names, missing, missing_symbols, used, edges = set(), set(), set(), set(), []
    queue = deque()

    def is_system(name):
        return name.startswith(("api-ms-win-", "ext-ms-win-")) or (system/name).is_file()

    def resolve(name):
        name = name.lower()
        if name in providers:
            rel = providers[name]
            if rel not in parsed:
                parsed[rel] = parse_pe(dll_bytes[rel])
            # Includes a provider reached only through an export forwarder.
            if rel not in used:
                used.add(rel)
                queue.append((rel, parsed[rel]))
            return rel, parsed[rel]
        if is_system(name):
            system_names.add(name)
        else:
            missing.add(name)
        return None, None

    def check_symbol(name, symbol, chain=frozenset()):
        rel, pe = resolve(name)
        if pe is None:
            return
        key = (rel, symbol)
        if key in chain:
            missing_symbols.add(f"forwarder cycle {rel}!{symbol}")
            return
        if symbol not in pe.exports:
            missing_symbols.add(f"{rel}!{symbol}")
            return
        forward = pe.exports[symbol]
        if forward:
            target, separator, function = forward.rpartition(".")
            if not separator:
                raise ValueError("invalid PE export forwarder")
            if not target.lower().endswith(".dll"):
                target += ".dll"
            check_symbol(target, int(function[1:]) if function.startswith("#") else function, chain | {key})

    queue.extend((rel, parse_pe(path.read_bytes())) for rel, path in replacements.items())
    while queue:
        user, pe = queue.popleft()
        for name, symbols, kind in pe.imports:
            name = name.lower()
            rel, library = resolve(name)
            edges.append({"from": user, "dll": name, "kind": kind, "provider": rel or "Windows" if is_system(name) else rel})
            for symbol in symbols:
                check_symbol(name, symbol)
    report = {"method": "static PE import/delay-import closure and packaged-DLL exported-symbol checks",
              "packaged_dll_count": len(dll_bytes), "used_packaged_dll_count": len(used),
              "used_packaged_dlls": sorted(used), "windows_dlls": sorted(system_names),
              "missing_dlls": sorted(missing), "missing_symbols": sorted(missing_symbols),
              "edges": edges,
              "limits": "Windows-provided exports and dynamically loaded GPU driver DLLs are not proven by static checks; run the clean-PATH alpha gate and real VM test."}
    if missing or missing_symbols:
        raise ValueError("existing p1 DLLs are insufficient; no dependency files were changed:\n" + json.dumps(report, indent=2))
    return report


def normalized_patch(data):
    return data.replace(b"\r\n", b"\n").rstrip(b"\n")


def source_patches(source, patches):
    """Require the independently prepared source archive to carry these exact patches."""
    proc = subprocess.Popen([str(ZSTD), "-d", "-q", "-c", str(source)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    expected = {**patches, "package-host.py": Path(__file__).read_bytes()}
    found = {}
    try:
        with proc.stdout, tarfile.open(fileobj=proc.stdout, mode="r|", bufsize=1024*1024) as archive:
            for member in archive:
                for rel, patch in expected.items():
                    if member.name == rel or member.name.endswith("/"+rel):
                        if rel in found or not member.isfile() or member.size != len(patch):
                            raise ValueError("missing, ambiguous or mismatched source patch member")
                        if archive.extractfile(member).read() != patch:
                            raise ValueError("source archive patch bytes differ from runtime patch")
                        found[rel] = member.name
        if proc.wait() or set(found) != set(expected):
            raise ValueError("corresponding source archive does not carry every declared patch and this exact packager source")
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait()
    return found


WINDOW_SOURCE = "https://github.com/reims-go/reims-vgpu/commit/5f9b7b0933a5de6bd6693756f9bea7edf3f0fe59"
WINDOW_CAPS = ["client-window-close", "display-fixed-mode", "win32-unicode-input",
               "window-file-drop", "window-release-shortcut", "window-text-drop"]


def window_port(patch):
    if b"crates/reims-vgpu-window/" not in patch:
        return False
    markers = (b"REIMS_GO_INPUT_URL", b"REIMS_GO_DROP_URL", b"REIMS_GO_VM_CLOSE_EXE",
               b"REIMS_VGPU_WINDOW_FIXED_MODE", b"REIMS_VGPU_WINDOW_RELEASE_KEYS",
               b"/v1/host-drop", b"/v1/host-text")
    for name in ("qemu-system-x86_64.exe", "qemu-system-x86_64w.exe"):
        image = REPLACEMENTS["qemu/bin/" + name].read_bytes()
        for marker in markers:
            if marker not in image:
                raise ValueError(f"{name} is missing {marker!r}")
    if b"SDL_EVENT_DROP_TEXT" not in patch or b"GCS_RESULTSTR" not in patch:
        raise ValueError("Incomplete window source patch")
    return True


def current_code_diff():
    return host_diff()


def current_lock_diff():
    return host_diff(lock=True)


def preflight(label: str, dry_run: bool):
    commit = "85d71eb-" + label
    out = DOWNLOADS / label
    patch = out / "host-windows.patch"
    lock_patch = out / "build-cargo-lock.patch"
    source = out / ("reims-runtime-src-" + commit + ".tar.zst")
    missing = [str(p) for p in [*REPLACEMENTS.values(), patch, source] if not p.is_file()]
    report = {"commit": commit, "dry_run": dry_run, "output_directory": str(out),
              "base_archive": str(BASE), "replacement_files": {k: str(v) for k, v in REPLACEMENTS.items()},
              "patch": str(patch), "lock_patch": str(lock_patch),
              "source_archive": str(source), "missing_inputs": missing}
    if missing:
        report["ready"] = False
        return None, report
    git("merge-base", "--is-ancestor", UPSTREAM, "HEAD")
    if git("rev-parse", "HEAD", root=WORKTREE/"vendor/qemu").decode().strip() != QEMU_COMMIT:
        raise ValueError("QEMU source checkout is not at the pinned commit")
    if git("status", "--porcelain", "--untracked-files=no", root=WORKTREE/"vendor/qemu").strip():
        raise ValueError("QEMU tracked source is dirty; the provided host patch cannot describe that build")
    patch_data = patch.read_bytes()
    diff = current_code_diff()
    changed = git("diff", "--name-only", "-z", UPSTREAM, "--", ".", ":!packaging/reims-go").decode().strip("\0").split("\0")
    allowed = ("crates/reims-vgpu-window/", "crates/reims-vgpu/", "crates/reims-vgpu-video/", "crates/reims-vgpu-vulkan/")
    unsupported = [p for p in changed if p and p != "Cargo.lock" and not p.startswith(allowed)]
    if unsupported:
        raise ValueError("host-only packaging cannot keep the original guest/protocol/dependency pins with these source changes: " + ", ".join(unsupported))
    if not patch_data.strip() or normalized_patch(patch_data) != normalized_patch(diff):
        raise ValueError("the host patch must be the complete cumulative tracked diff from upstream 85d71eb, excluding the separately declared Cargo.lock patch")
    patches = {PATCH_REL: patch_data}
    lock_diff = current_lock_diff()
    if lock_diff.strip():
        if not lock_patch.is_file():
            raise ValueError("Cargo.lock changed but no build-cargo-lock.patch was provided")
        lock_data = lock_patch.read_bytes()
        if normalized_patch(lock_data) != normalized_patch(lock_diff):
            raise ValueError("the declared Cargo.lock bootstrap patch differs from the checkout")
        patches[LOCK_REL] = lock_data
        native_command(["git", "-C", WORKTREE, "apply", "--reverse", "--check", lock_patch])
    untracked = git("ls-files", "--others", "--exclude-standard", "--", "crates", "guest", "firmware").decode().splitlines()
    if untracked:
        raise ValueError("untracked production/test sources are not represented by the patch: " + ", ".join(untracked))
    native_command(["git", "-C", WORKTREE, "apply", "--reverse", "--check", patch])
    native_command([ZSTD, "-t", "-q", source])
    source_members = source_patches(source, patches)
    manifest, files, dlls = load_base()
    hashes = {rel: sha(path) for rel, path in REPLACEMENTS.items()}
    closure = dll_closure(REPLACEMENTS, dlls)
    if hashes != {rel: sha(path) for rel, path in REPLACEMENTS.items()}:
        raise ValueError("a build executable changed while its DLL closure was checked")
    source_hash = sha(source)
    report.update(ready=True, patch_sha256={rel: digest(data) for rel, data in patches.items()},
                  source_patch_members=source_members, source_sha256=source_hash,
                  replacement_sha256=hashes, dll_check=closure,
                  preserved_bin_files={rel: value for rel, value in manifest["sha256"].items() if rel.startswith("bin/")})
    plan = (commit, out, patches, source, source_hash, manifest, files, hashes, closure)
    return plan, report


def emit(archive, root, rel, size, stream, stamp):
    safe_rel(rel)
    info = tarfile.TarInfo(root + "/" + rel)
    info.size, info.mtime = size, int(stamp.timestamp())
    info.mode = 0o755 if rel.endswith(".exe") else 0o644
    archive.addfile(info, stream)


class HashReader:
    def __init__(self, stream):
        self.stream, self.hasher = stream, hashlib.sha256()

    def read(self, count):
        data = self.stream.read(count)
        self.hasher.update(data)
        return data


def write_new(path, data):
    with path.open("xb") as stream:
        stream.write(data)


def existing_source_sum_ok(path, expected_hash, expected_name):
    if not path.exists():
        return False
    # Keep the source packager's existing bytes. Accept the normal optional
    # binary-mode '*' prefix and whitespace, but exactly one matching record.
    lines = [line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    match = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?(.+)", lines[0]) if len(lines) == 1 else None
    if not match or match[1].lower() != expected_hash or match[2] != expected_name:
        raise ValueError("existing source SHA256 sidecar does not match; it was not overwritten")
    return True


def pack(plan, report):
    commit, out, patches, source, source_hash, base_manifest, files, replacement_hashes, closure = plan
    patch = patches[PATCH_REL]
    name = "reims-runtime-win-x64-" + commit
    target = out / (name + ".tar.zst")
    part = out / (name + ".tar.zst.building")
    # Source is prepared independently. Never modify older revision directories,
    # installed runtimes, or the source package.
    out.resolve().relative_to(DOWNLOADS.resolve())
    if not out.is_dir():
        raise ValueError("source output directory disappeared")
    source_sum_path = out/(source.name+".sha256")
    source_sum_present = existing_source_sum_ok(source_sum_path, source_hash, source.name)
    outputs = [target, part, out/"manifest.json", out/"SHA256SUMS.txt", out/(target.name+".sha256"),
               out/"dll-closure.json"]
    if any(p.exists() for p in outputs):
        raise FileExistsError("one or more outputs already exist; use a new revision label")
    stamp = datetime.now(timezone.utc)
    manifest = dict(base_manifest)
    manifest.update(name=name, commit=commit, built_at=stamp.isoformat(), source_package=source.name,
                    source_package_sha256=source_hash,
                    patches=[{"name": PurePosixPath(rel).name, "target": "reims-vgpu", "sha256": digest(data)} for rel, data in patches.items()],
                    capabilities=list(base_manifest.get("capabilities", [])),
                    host_build={"base_runtime": "85d71eb-p1", "base_runtime_sha256": BASE_SHA,
                                "upstream_commit": UPSTREAM, "vendor_qemu_commit": QEMU_COMMIT,
                                "patch": PATCH_REL, "patch_sha256": digest(patch),
                                "all_patches": {rel: digest(data) for rel, data in patches.items()},
                                "replaced_files": replacement_hashes,
                                "packager_sha256": sha(Path(__file__))})
    window_note = ""
    if window_port(patch):
        manifest["capabilities"] = sorted(set(manifest["capabilities"]).union(WINDOW_CAPS))
        manifest["host_build"]["window_port_source"] = WINDOW_SOURCE
        window_note = f"Windows window integration adapted from Reims-Go's reims-vgpu tree at {WINDOW_SOURCE}.\n"
    notice = f"""# Local Reims-Go alpha {commit}

This package starts from verified 85d71eb-p1 (SHA256 {BASE_SHA}).
Only three Windows host executables are rebuilt: qemu/bin/qemu-system-x86_64.exe,
qemu/bin/qemu-system-x86_64w.exe, and qemu/bin/reims-vgpu-compile.exe.
All bin/ controls, the MIT QMP adapter, guest drivers, firmware, DLLs and their
component licenses remain byte-identical to p1. No dependency DLL was replaced.
{window_note}The cumulative local host source patch is {PATCH_REL}, SHA256 {digest(patch)}.
The separately declared Cargo.lock build bootstrap, if present, is {LOCK_REL}.
The corresponding source package is {source.name}, SHA256 {source_hash}.
See HOST-BUILD.md, CTL-ADAPTER.md, VERSION, LICENSE, LICENSES, THIRD-PARTY.txt and
MSYS2-PACKAGES.txt. VERSION identifies the unchanged upstream base, not this local revision.
This is a private third-party alpha. No downstream suspend or Wire 2 capability is added.
Separate MSYS2 source and detached symbols archives are not supplied in this local layout.
"""
    build_note = f"""# Host-only build provenance: {commit}

Base reims-vgpu: {UPSTREAM}
Base QEMU: {QEMU_COMMIT}
Patch: {PATCH_REL}
Patch SHA256: {digest(patch)}
Corresponding sources: {source.name}
Source SHA256: {source_hash}

The host patch is the cumulative tracked diff against 85d71eb excluding the host packaging
directory and Cargo.lock. Cargo.lock's build bootstrap is a separate declared
patch. Each was compared byte-for-byte (apart from CRLF/trailing newline) and
reverse-checked against current source. Untracked production/test sources are refused.
All declared patches and SHA256:
{json.dumps({rel: digest(data) for rel, data in patches.items()}, indent=2)}
The source packager must include that patch, all fixed upstream trees, this packaging
script, the existing local adapter source, and the host build instructions.

Build with packaging/reims-go/build-host.sh in MSYS2 CLANG64.
The QEMU lane builds both x86_64 Windows frontends and copies dist/bin/reims-vgpu-compile.exe.
This packaging script does not build, install, activate or boot anything.

Replacement file hashes:
{json.dumps(replacement_hashes, indent=2)}

DLL verification: static import and delay-import closure, including required exported
symbols in packaged DLLs. Existing p1 DLLs are retained, never taken from the build
machine's PATH or MSYS2 installation. Windows system exports and dynamically loaded
GPU driver APIs still require the clean-PATH alpha gate and real-host test.
Use check-runtime-alpha.ps1 with -Commit {commit} -AppliedPatches {','.join(PurePosixPath(rel).name for rel in patches)}
-SkipMsys2Sources -SkipSymbols. A green entry gate is not a successful VM/app test.
"""
    added = {"NOTICE.md": notice.encode(), "HOST-BUILD.md": build_note.encode(), **patches,
             "patches/series.txt": ("\n".join(PurePosixPath(rel).name for rel in patches)+"\n").encode(),
             "HOST-DLL-CLOSURE.json": json_bytes(closure)}
    hashes, raw = {}, 0
    proc = subprocess.Popen([str(ZSTD), "-T4", "--long=27", "-6", "-q", "-o", str(part), "-"],
                            stdin=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        with proc.stdin, tarfile.open(fileobj=proc.stdin, mode="w|", bufsize=1024*1024, copybufsize=1024*1024) as output:
            with BaseTar() as archive:
                for member in archive:
                    rel = safe_rel(member.name[len(BASE_NAME)+1:])
                    if rel == "manifest.json" or rel in added:
                        continue
                    stream = archive.extractfile(member)
                    if rel in REPLACEMENTS:
                        with REPLACEMENTS[rel].open("rb") as replacement:
                            reader = HashReader(replacement)
                            size = REPLACEMENTS[rel].stat().st_size
                            emit(output, name, rel, size, reader, stamp)
                        if reader.hasher.hexdigest() != replacement_hashes[rel]:
                            raise ValueError("a build executable changed during packaging")
                    else:
                        reader, size = HashReader(stream), member.size
                        emit(output, name, rel, size, reader, stamp)
                        if reader.hasher.hexdigest() != base_manifest["sha256"][rel]:
                            raise ValueError("base payload changed during packaging")
                    hashes[rel] = reader.hasher.hexdigest()
                    raw += size
            for rel, data in added.items():
                emit(output, name, rel, len(data), io.BytesIO(data), stamp)
                hashes[rel], raw = digest(data), raw + len(data)
            for rel, expected in report["preserved_bin_files"].items():
                if hashes.get(rel) != expected:
                    raise ValueError("bin/ control payload was not preserved")
            if set(REPLACEMENTS) - hashes.keys():
                raise ValueError("one or more requested host executable replacements were not packaged")
            manifest.update(sha256=hashes, file_count=len(hashes)+1,
                            dll_count=sum(p.lower().endswith(".dll") for p in hashes), raw_bytes=raw)
            while True:
                data = json_bytes(manifest)
                if manifest["raw_bytes"] == raw + len(data):
                    break
                manifest["raw_bytes"] = raw + len(data)
            emit(output, name, "manifest.json", len(data), io.BytesIO(data), stamp)
        if proc.wait() != 0:
            raise RuntimeError("runtime compression failed")
        if sha(source) != source_hash or normalized_patch(current_code_diff()) != normalized_patch(patch) or normalized_patch(current_lock_diff()) != normalized_patch(patches.get(LOCK_REL, b"")):
            raise ValueError("source inputs changed during packaging")
        native_command([ZSTD, "-t", "-q", part])
        # Decode the new archive again and verify every member hash/count/size.
        check_new_archive(part, name, manifest)
        part.rename(target)
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
        proc.wait()
        # Keep this uniquely named .building artifact for diagnosis; never remove
        # a directory or an older published package automatically.
        raise
    runtime_hash = sha(target)
    write_new(out/"manifest.json", json_bytes(manifest))
    write_new(out/"dll-closure.json", json_bytes(closure))
    runtime_sum = f"{runtime_hash}  {target.name}\n".encode()
    source_sum = f"{source_hash}  {source.name}\n".encode()
    write_new(out/(target.name+".sha256"), runtime_sum)
    if not source_sum_present:
        write_new(source_sum_path, source_sum)
    else:
        existing_source_sum_ok(source_sum_path, source_hash, source.name)
    write_new(out/"SHA256SUMS.txt", runtime_sum+source_sum)
    print(json.dumps({"runtime": str(target), "runtime_sha256": runtime_hash,
                      "source": str(source), "source_sha256": source_hash,
                      "file_count": manifest["file_count"], "dll_count": manifest["dll_count"],
                      "bin_payload_preserved": True, "installed_or_activated": False}, indent=2))


def check_new_archive(path, name, manifest):
    proc = subprocess.Popen([str(ZSTD), "-d", "-q", "-c", str(path)], stdout=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    seen, raw = set(), 0
    try:
        with proc.stdout, tarfile.open(fileobj=proc.stdout, mode="r|", bufsize=1024*1024) as archive:
            for member in archive:
                if not member.isfile() or not member.name.startswith(name+"/"):
                    raise ValueError("unexpected packed archive member")
                rel = safe_rel(member.name[len(name)+1:])
                if rel.casefold() in seen:
                    raise ValueError("duplicate packed member")
                seen.add(rel.casefold())
                raw += member.size
                payload = archive.extractfile(member)
                if rel == "manifest.json":
                    if payload.read() != json_bytes(manifest):
                        raise ValueError("packed manifest differs")
                elif hashlib.file_digest(payload, "sha256").hexdigest() != manifest["sha256"].get(rel):
                    raise ValueError(f"packed hash mismatch: {rel}")
        if proc.wait() or len(seen) != manifest["file_count"] or raw != manifest["raw_bytes"] or seen != {p.casefold() for p in manifest["sha256"]} | {"manifest.json"}:
            raise ValueError("packed archive count/size/file-set verification failed")
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="same revision passed to source-host.py")
    parser.add_argument("--dry-run", action="store_true", help="check inputs/PE closure and print the plan; create no package or output files")
    args = parser.parse_args()
    if not re.fullmatch(r"p(?:[2-9]|[1-9][0-9]+)", args.revision):
        parser.error("revision must be p2, p3, ... without a leading zero")
    try:
        plan, report = preflight(args.revision, args.dry_run)
        if args.dry_run or plan is None:
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return 0 if plan else 2
        pack(plan, report)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"package-host: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
