# Reims-Go Windows host for the 85d71eb line

This local branch preserves the P5 Windows window and display changes on top
of [steelbrain/reims-vgpu](https://github.com/steelbrain/reims-vgpu/commit/85d71eb0220e3e71d7670c792057a36fe324b54c).
It adapts the window integration from [reims-go/reims-vgpu](https://github.com/reims-go/reims-vgpu/commit/5f9b7b0933a5de6bd6693756f9bea7edf3f0fe59).
P5 uses the matching upstream guest binaries, firmware and video implementation.
The Windows package keeps P1's [dual QMP endpoint adapter](ctl-adapter/README.md).
The branch does not claim VM suspend or wire rollback support.

## Build the Windows host

Use a full Git checkout with the 85d71eb base object. Keep a separate clone of
[QEMU](https://github.com/steelbrain/qemu-reims-vgpu) in `vendor/qemu` at
`6770eb3195623444f7624ec2c86f2d998f54af14`. The two other source pins are
metal2vulkan `1d75f200c12d139ebdf0ed71e0e1db5debbe4f61` and reims-util
`fbf681d0a988c1fa738de897bc6c75c8158a99ab`. The Cargo lockfile records
the git sources used on the Windows build machine.

From the repository root in MSYS2 CLANG64 with the pinned
`nightly-2026-11-03-x86_64-pc-windows-gnullvm` toolchain on PATH, run

```bash
bash packaging/reims-go/build-host.sh test
bash packaging/reims-go/build-host.sh build
```

The QEMU step checks the required CLANG64 packages. Use `relink` only for a
matching configured Ninja tree. It rebuilds the Rust distribution first.
There is no guest build step. The independent adapter source and its isolated
parser test live in [ctl-adapter](ctl-adapter/README.md).

## Repack a local alpha

The packagers require the **two frozen P1 archives**. Keep those outside Git.
The checks below are required because P1 supplies the licensed payload,
adapter, DLLs, four source trees and notices. A standalone clone cannot
reconstruct these exact inputs from a floating release.

| Input file | SHA-256 |
| --- | --- |
| `reims-runtime-win-x64-85d71eb-p1.tar.zst` | `8a8bc26f00c32ef8aabdf3feb12ed8da6602da5884b420b6508f588dececef66` |
| `reims-runtime-src-85d71eb-p1.tar.zst` | `81fa4826dbbe342ff0047897c48735267207115709ec562dee4b2f1edf4c1095` |

With Python 3.11+, Git and zstd available, set `REIMS_P1_DIR` to the directory
containing both files. Set `REIMS_ZSTD` to the zstd executable if it is outside
PATH. Output goes to `target/reims-go/<revision>` or to the directory selected
by `REIMS_OUTPUT` plus the revision. The example uses a new local revision.

```powershell
python packaging/reims-go/source-host.py p7
python packaging/reims-go/package-host.py p7 --dry-run
python packaging/reims-go/package-host.py p7
```

The scripts compare tracked host changes with 85d71eb, including changes
already committed on this branch. Stage any new source files first.
Keep `REIMS_SOURCE` unset to use the current checkout. It may point to a
separate build checkout with the same sources and the pinned QEMU tree.
Build fresh binaries before packaging. The packaging checks do not prove that
an arbitrary local binary was produced by the selected source code.

The host packager verifies the source patches, PE dependencies, required
feature markers and archive checksums. It reuses the original P1 adapter and
does not package edits to that adapter. Keep release management separate from
packaging. No commands here install the new package, start a VM or publish a
release. For a separate validation step use the Reims-Go Windows runtime
checker from `reims-go/reims-vgpu` at
`652c049fbb2a7e6b9dd429882f0067b00aa6525d`. The local alpha omits symbol
and MSYS2 source bundles. Review redistribution obligations before sharing.

## Input and video

For native guest typing, disable **Host Input Service & IME Bridge** before
starting the VM. Leave Guest Tools and bidirectional clipboard enabled.
The optional P5 host IME can consume physical keys before the user's guest
agent has started. Changes to the launch environment take effect on a fresh
start. USB routes and account-specific preferences belong to the local
machine and are excluded from the package.

On the affected x86 macOS 26 account, `sh pixel-transfer.sh status` reads the
CoreMedia preference. `sh pixel-transfer.sh apply` sets it to false only when
absent. `sh pixel-transfer.sh restore` reverses changes recorded by this copy
of the script. If a previous version set the preference, check the original
state before changing it. The setting affects other CoreMedia apps under
the same user and may change semantics after macOS updates. Restart affected
apps. Run `/usr/bin/ruby sentinel.rb` from this directory on the guest for
a synthetic pixel-transfer probe. The first three cases should report
`status=0 Y=42,202 UV=100,158`. This does not establish live Skydive behavior.
