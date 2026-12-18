#!/usr/bin/env python3
"""Create a source companion for the current Windows host changes. See README.md."""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile


from paths import BASE_DIR, DOWNLOADS, WORKTREE, ZSTD, host_diff

HERE = Path(__file__).resolve().parent
BASE_NAME = "reims-runtime-src-85d71eb-p1"
BASE = BASE_DIR / (BASE_NAME + ".tar.zst")
BASE_SHA256 = "81fa4826dbbe342ff0047897c48735267207115709ec562dee4b2f1edf4c1095"
VGPU = "reims-vgpu-85d71eb/"
ARCHIVE_PATCH_NAMES = ("host-windows.patch", "build-cargo-lock.patch")
COMMITS = {
    "reims-vgpu": "85d71eb0220e3e71d7670c792057a36fe324b54c",
    "qemu": "6770eb3195623444f7624ec2c86f2d998f54af14",
    "metal2vulkan": "1d75f200c12d139ebdf0ed71e0e1db5debbe4f61",
    "reims-util": "fbf681d0a988c1fa738de897bc6c75c8158a99ab",
}


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def json_bytes(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def safe_path(value: str) -> str:
    p = PurePosixPath(value)
    if (not value or p.is_absolute() or ".." in p.parts or ".git" in p.parts
            or "\\" in value or ":" in value or str(p) != value.rstrip("/")):
        raise ValueError(f"Unsafe or noncanonical path: {value!r}")
    return str(p)


def git(directory: Path, *args: str, data: bytes | None = None) -> bytes:
    command = ["git", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false",
               "-C", str(directory), *args]
    result = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise RuntimeError(f"git {' '.join(args[:3])} failed ({result.returncode}):\n"
                           + result.stderr.decode("utf-8", "replace"))
    return result.stdout


def patch_paths(directory: Path, patch: Path) -> set[str]:
    rows = git(directory, "apply", "--numstat", "-z", str(patch)).split(b"\0")
    paths: set[str] = set()
    i = 0
    while i < len(rows) and rows[i]:
        fields = rows[i].split(b"\t", 2)
        if len(fields) != 3:
            raise ValueError(f"Unexpected numstat from {patch.name}")
        i += 1
        if fields[2]:
            paths.add(safe_path(fields[2].decode("utf-8")))
        else:
            # Git's -z representation of an explicit rename/copy has two names.
            if i + 1 >= len(rows):
                raise ValueError(f"Incomplete rename in {patch.name}")
            paths.update(safe_path(p.decode("utf-8")) for p in rows[i:i + 2])
            i += 2
    if not paths:
        raise ValueError(f"Empty or unrecognised patch: {patch.name}")
    return paths


class HashReader:
    def __init__(self, stream):
        self.stream = stream
        self.hasher = hashlib.sha256()

    def read(self, length: int = -1) -> bytes:
        block = self.stream.read(length)
        self.hasher.update(block)
        return block


def signature(member: tarfile.TarInfo, content_hash: str | None) -> dict:
    return {"type": member.type.decode("ascii"), "mode": member.mode,
            "size": member.size, "linkname": member.linkname, "uid": member.uid,
            "gid": member.gid, "uname": member.uname, "gname": member.gname,
            "mtime": member.mtime, "sha256": content_hash}


def read_base(wanted: set[str]):
    original: dict[str, tuple[bytes, int]] = {}
    metadata: dict[str, bytes] = {}
    members = 0
    with subprocess.Popen([ZSTD, "-dc", "-q", BASE], stdout=subprocess.PIPE) as process:
        assert process.stdout is not None
        with process.stdout, tarfile.open(fileobj=process.stdout, mode="r|") as archive:
            for member in archive:
                name = safe_path(member.name)
                if not name.startswith(BASE_NAME + "/"):
                    raise ValueError(f"Unexpected p1 root: {name}")
                relative = name[len(BASE_NAME) + 1:]
                members += 1
                if relative in {"README.md", "source-provenance.json"}:
                    metadata[relative] = archive.extractfile(member).read()
                if relative.startswith(VGPU) and relative[len(VGPU):] in wanted:
                    path = relative[len(VGPU):]
                    if not member.isfile() or path in original:
                        raise ValueError(f"Patch target is not a unique regular file: {path}")
                    original[path] = (archive.extractfile(member).read(), member.mode)
        if process.wait():
            raise RuntimeError("Base decompression failed")
    provenance = json.loads(metadata["source-provenance.json"])
    if {item["name"]: item["commit"] for item in provenance["inputs"]} != COMMITS:
        raise ValueError("The p1 provenance does not contain the four pinned upstream commits")
    if provenance.get("upstream_source_patches"):
        raise ValueError("Expected an unpatched p1 source baseline")
    return original, metadata, provenance, members


def apply_patches(directory: Path, original, patches, wanted):
    # Use only a temporary Git index and object database. This preserves patch modes
    # on Windows and cannot mutate the installed checkout or a guest source tree.
    for path, (content, mode) in original.items():
        oid = git(directory, "hash-object", "-w", "--stdin", data=content).strip().decode()
        git_mode = "100755" if mode & 0o111 else "100644"
        git(directory, "update-index", "--add", "--cacheinfo", git_mode, oid, path)
    for patch in patches:
        git(directory, "apply", "--cached", "--check", "--whitespace=nowarn", str(patch))
        git(directory, "apply", "--cached", "--whitespace=nowarn", str(patch))
    index = {}
    for row in git(directory, "ls-files", "--stage", "-z").split(b"\0"):
        if not row:
            continue
        header, path_bytes = row.split(b"\t", 1)
        mode, oid, stage = header.split()
        path = safe_path(path_bytes.decode())
        if stage != b"0" or mode not in {b"100644", b"100755"} or path not in wanted:
            raise ValueError(f"Unexpected patched index entry: {row!r}")
        index[path] = (git(directory, "cat-file", "blob", oid.decode()), int(mode, 8) & 0o777)
    changed = {}
    for path in sorted(wanted):
        before, after = original.get(path), index.get(path)
        if before != after:
            changed[path] = after  # None denotes a deletion.
    if not changed:
        raise ValueError("The supplied patches leave no source change")
    if "Cargo.lock" not in changed:
        raise ValueError("The lock patch must make the declared Cargo.lock change")
    return changed


def build_readme(revision: str, patches, patch_records) -> str:
    patch_rows = "\n".join(f"- `{r['file']}` (input `{p.name}`): SHA-256 `{r['sha256']}`; "
                             f"{', '.join(r['paths'])}" for p, r in zip(patches, patch_records))
    return f"""# Host-only source companion: 85d71eb-{revision}

This archive starts with the complete frozen p1 source companion. The four upstream
base commits remain unchanged and are listed in source-provenance.json. The local
patches listed below are already applied to reims-vgpu-85d71eb/. They do not change
the guest/prebuilt or firmware/prebuilt files. VERSION and THIRD-PARTY.txt remain
the verbatim upstream records; SOURCE-VERSION identifies this local source revision.
The original p1 description and provenance are retained under provenance/.

## Exact local patches, in application order

{patch_rows}

The exact patch files are in patches/; series.txt records order. These are complete
patches relative to the frozen p1 upstream tree, including for later revisions;
they are not incremental patches against the previous local revision.
To reproduce these changes from an unmodified p1 reims-vgpu tree, run from that tree:

```powershell
git apply --check <path-to-source-root>/patches/{ARCHIVE_PATCH_NAMES[0]}
git apply <path-to-source-root>/patches/{ARCHIVE_PATCH_NAMES[0]}
git apply --check <path-to-source-root>/patches/{ARCHIVE_PATCH_NAMES[1]}
git apply <path-to-source-root>/patches/{ARCHIVE_PATCH_NAMES[1]}
```

Do not apply them a second time to the already patched tree in this archive.
The Cargo.lock patch freezes the separately recorded local build resolution; it
does not replace the four upstream commit identifiers. The build scripts in local-host-build/ describe how to rebuild
the Windows host in a Git checkout with the same base, patched files and pinned
QEMU tree. See local-host-build/README.md. The original P1 includes the source
of the QMP adapter in local-ctl-adapter/. Existing guest and firmware
components stay unchanged.

The packaging verification checks the zstd frame, every tar member's content,
mode, type, links and metadata, declared patch scope, preserved base commits and
all untouched source members. It does not assert that compilation, video
encoding, VM compatibility or Skydive tests passed.

## Dependency and licensing scope

All four original source trees and the local-ctl-adapter are retained. QEMU ROM
and test submodules remain the original gitlink placeholders. Cargo registry
crates, downloaded Meson subprojects, toolchains and MSYS2 source archives are
not vendored; this is not an offline reproducible build environment. Preserve
the original licences, THIRD-PARTY.txt and dependency provenance. No Xcode or
macOS SDK is required to package these host-only changes.
"""


def emit(archive, member, stream, expected):
    reader = HashReader(stream) if member.isfile() else None
    archive.addfile(member, reader)
    expected.append((member.name.rstrip("/"), signature(member, reader.hasher.hexdigest() if reader else None)))


def verify(archive_path: Path, expected):
    subprocess.run([ZSTD, "-t", "-q", archive_path], check=True)
    checked = 0
    with subprocess.Popen([ZSTD, "-dc", "-q", archive_path], stdout=subprocess.PIPE) as process:
        assert process.stdout is not None
        with process.stdout, tarfile.open(fileobj=process.stdout, mode="r|") as archive:
            for member in archive:
                safe_path(member.name)
                content_hash = None
                if member.isfile():
                    stream = archive.extractfile(member)
                    content_hash = hashlib.file_digest(stream, "sha256").hexdigest()
                actual = (member.name.rstrip("/"), signature(member, content_hash))
                if checked >= len(expected) or actual != expected[checked]:
                    raise ValueError(f"Roundtrip member mismatch at {checked}: {member.name}")
                checked += 1
        if process.wait():
            raise RuntimeError("Verification decompression failed")
    if checked != len(expected):
        raise ValueError("Roundtrip member count mismatch")
    return checked


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="local source revision, such as p2 or p3")
    args = parser.parse_args()
    revision = args.revision
    if not re.fullmatch(r"p[2-9][0-9]*|p1[0-9]+", revision):
        parser.error("revision must be p2 or a later p-number")
    output_dir = DOWNLOADS / revision
    output_dir.mkdir(parents=True, exist_ok=True)
    patches = [output_dir / "host-windows.patch", output_dir / "build-cargo-lock.patch"]
    for patch, data in zip(patches, (host_diff(), host_diff(lock=True))):
        if not data.strip():
            raise ValueError(f"No change for {patch.name}")
        if not patch.exists():
            with patch.open("xb") as stream:
                stream.write(data)
        elif patch.read_bytes() != data:
            raise ValueError("Patch input changed. Use another output directory or revision.")
    window_port = b"crates/reims-vgpu-window/" in patches[0].read_bytes()
    snapshots = {name: HERE / name for name in (
        "build-qemu.sh", "build-host.sh", "paths.py", "source-host.py", "package-host.py",
        "pixel-transfer.sh", "sentinel.rb", "README.md",
    )}
    for path in [BASE, ZSTD, *patches, *snapshots.values()]:
        if not path.is_file() or path.stat().st_size == 0:
            raise FileNotFoundError(f"Required nonempty input: {path}")
    name = f"reims-runtime-src-85d71eb-{revision}"
    output = output_dir / (name + ".tar.zst")
    partial = output.with_suffix(output.suffix + ".building")
    verification = output.with_name(name + ".verification.json")
    checksum = output.with_name(output.name + ".sha256")
    for path in (output, partial, verification, checksum):
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite: {path}")
    if digest(BASE) != BASE_SHA256:
        raise ValueError("Frozen p1 source archive SHA-256 mismatch")
    # Freeze inputs before opening any output, so concurrent build edits cannot
    # silently change the patch or script bytes described by the provenance.
    patch_bytes = [path.read_bytes() for path in patches]
    snapshot_bytes = {key: path.read_bytes() for key, path in snapshots.items()}
    with tempfile.TemporaryDirectory(prefix=f"source-{revision}-", dir=output_dir) as temp:
        temporary = Path(temp)
        git(temporary, "init", "--quiet")
        frozen = []
        for patch, content in zip(patches, patch_bytes):
            path = temporary / patch.name
            path.write_bytes(content)
            frozen.append(path)
        scopes = [patch_paths(temporary, patch) for patch in frozen]
        if any(not path.startswith("crates/") for path in scopes[0]):
            raise ValueError("Host patch may touch only crates/; guest, firmware and vendor trees are protected")
        if scopes[1] != {"Cargo.lock"}:
            raise ValueError("Lock patch must touch Cargo.lock only")
        wanted = scopes[0] | scopes[1]
        original, old_metadata, provenance, base_count = read_base(wanted)
        changed = apply_patches(temporary, original, frozen, wanted)
        patch_records = [{"file": f"patches/{ARCHIVE_PATCH_NAMES[index]}",
                          "input_file": patch.name,
                          "sha256": hashlib.sha256(content).hexdigest(),
                          "order": index + 1, "strip": 1, "tree": VGPU.rstrip("/"),
                          "paths": sorted(scope)}
                         for index, (patch, content, scope) in enumerate(zip(patches, patch_bytes, scopes))]
        extra = {f"local-host-build/{key}": data for key, data in snapshot_bytes.items()}
        extra.update({record["file"]: data for record, data in zip(patch_records, patch_bytes)})
        extra["patches/series.txt"] = ("\n".join(ARCHIVE_PATCH_NAMES) + "\n").encode()
        extra["provenance/p1-README.md"] = old_metadata["README.md"]
        extra["provenance/p1-source-provenance.json"] = old_metadata["source-provenance.json"]
        extra["README.md"] = build_readme(revision, patches, patch_records).encode()
        extra["SOURCE-VERSION"] = f"85d71eb-{revision}\n".encode()
        stamp = int(datetime.now(timezone.utc).timestamp())
        provenance.update(schema_version=2, release_id=f"85d71eb-{revision}",
                          source_package_only=True, local_host_source_modified=True,
                          intended_runtime_host_binaries_modified=True,
                          guest_prebuilt_modified=False, firmware_prebuilt_modified=False,
                          upstream_source_patches=patch_records,
                          base_source_package={"file": BASE.name, "sha256": BASE_SHA256},
                          patch_application="git apply --cached at -p1 in a temporary index, host patch then lock patch",
                          verification_scope="Source integrity and patch application only; no compilation, VM or Skydive test is asserted.")
        # The p1 field described its unmodified binary delivery, not this rebuilt
        # host's intended delivery. Keep that old claim only in the frozen p1 copy.
        if window_port:
            provenance["window_port_source"] = "https://github.com/reims-go/reims-vgpu/commit/5f9b7b0933a5de6bd6693756f9bea7edf3f0fe59"
        provenance.pop("upstream_binary_bytes_modified", None)
        for item in provenance["inputs"]:
            item["prefix"] = item["prefix"].replace(BASE_NAME + "/", name + "/", 1)
        provenance["local_build_files"] = {path: hashlib.sha256(data).hexdigest()
                                          for path, data in sorted(extra.items())
                                          if path.startswith("local-host-build/")}
        provenance["changed_source_files"] = {
            path: {"before_sha256": hashlib.sha256(original[path][0]).hexdigest() if path in original else None,
                   "after_sha256": hashlib.sha256(value[0]).hexdigest() if value else None,
                   "mode": oct(value[1]) if value else None}
            for path, value in changed.items()}
        extra["source-provenance.json"] = json_bytes(provenance)
        expected = []
        untouched = changed_seen = 0
        output.parent.mkdir(parents=True, exist_ok=True)
        try:
            with subprocess.Popen([ZSTD, "-T4", "-10", "-q", "-o", partial, "-"], stdin=subprocess.PIPE) as compress:
                assert compress.stdin is not None
                with compress.stdin, tarfile.open(fileobj=compress.stdin, mode="w|", format=tarfile.PAX_FORMAT) as target:
                    with subprocess.Popen([ZSTD, "-dc", "-q", BASE], stdout=subprocess.PIPE) as decompress:
                        assert decompress.stdout is not None
                        with decompress.stdout, tarfile.open(fileobj=decompress.stdout, mode="r|") as source:
                            for base_member in source:
                                relative = safe_path(base_member.name)[len(BASE_NAME) + 1:]
                                if relative in extra:
                                    continue
                                member = copy.copy(base_member)
                                member.name = name + "/" + relative
                                member.pax_headers = dict(base_member.pax_headers)
                                member.pax_headers.pop("path", None)
                                local = relative[len(VGPU):] if relative.startswith(VGPU) else None
                                if local in changed:
                                    changed_seen += 1
                                    value = changed[local]
                                    if value is None:
                                        continue
                                    content, mode = value
                                    member.size, member.mode = len(content), mode
                                    emit(target, member, io.BytesIO(content), expected)
                                else:
                                    emit(target, member, source.extractfile(base_member) if member.isfile() else None, expected)
                                    untouched += 1
                        if decompress.wait():
                            raise RuntimeError("Base copy decompression failed")
                    for path, value in changed.items():
                        if path not in original and value is not None:
                            content, mode = value
                            member = tarfile.TarInfo(name + "/" + VGPU + path)
                            member.mode, member.size, member.mtime = mode, len(content), stamp
                            emit(target, member, io.BytesIO(content), expected)
                    for path, content in extra.items():
                        member = tarfile.TarInfo(name + "/" + path)
                        member.mode = 0o755 if path.endswith(".sh") else 0o644
                        member.size, member.mtime = len(content), stamp
                        emit(target, member, io.BytesIO(content), expected)
                if compress.wait():
                    raise RuntimeError("Source compression failed")
            if changed_seen != sum(path in original for path in changed):
                raise ValueError("A patched original source member was omitted")
            checked = verify(partial, expected)
            result = {"archive": str(output), "sha256": digest(partial),
                      "size_bytes": partial.stat().st_size, "base_sha256": BASE_SHA256,
                      "base_member_count": base_count, "verified_member_count": checked,
                      "untouched_base_members_preserved": untouched,
                      "upstream_commits": COMMITS, "patches": patch_records,
                      "changed_source_files": provenance["changed_source_files"],
                      "checks": ["p1 SHA-256 and all four commits", "patch scope and ordered application",
                                 "zstd integrity", "complete ordered tar roundtrip: bytes, modes, types, links and metadata"],
                      "build_or_vm_test_run": False}
            partial.rename(output)
            verification.write_bytes(json_bytes(result))
            checksum.write_text(f"{result['sha256']}  {output.name}\n", encoding="utf-8", newline="\n")
            print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        except BaseException:
            # Only our uniquely named, checked .building file is removable here.
            if partial.is_file():
                partial.unlink()
            raise


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"source-host: {error}", file=sys.stderr)
        raise SystemExit(1)
