# Legacy QMP endpoint adapter for upstream reims-ctl 85d71eb

This local Windows adapter lets the deployed Reims-Go b3429dc console reach
an existing VM started with upstream reims-vgpu
`85d71eb0220e3e71d7670c792057a36fe324b54c`. Reims-Go's console expects
`<VM directory>\qmp.sock`; upstream uses a hashed socket in TEMP instead.

The adapter is new local source under the MIT license in `LICENSE`. It does
not incorporate or change upstream Rust source. Upstream's original licenses,
source archive and notices must stay with the packaged upstream executables.

## Runtime layout

```text
bin/reims-ctl.exe             this adapter
bin/reims-ctl-upstream.exe    original upstream bin/reims-ctl.exe, byte-identical
bin/reims-util.exe            original upstream utility
qemu/...                     original matching upstream QEMU and DLLs
```

Renaming the real ctl within the same `bin` directory preserves upstream's
`packed_qemu` parent-directory lookup and its sibling reims-util lookup. The
compiled version/stamp is unchanged. Printed `command` scripts refer to the
renamed real executable for `__prepare-start`.

## Behavior

Only `start` is adapted. The known options are `--headless`, repeatable
`--env`/`--env=`, a single `--extra-args`/`--extra-args=`, and `--`.
`start --help` is passed through. Unknown or malformed start arguments fail
before a VM is started. Other commands and an empty argument list are passed
through to the real executable.

The adapter first calls the real `show NAME` in the caller's environment. It
reads the fixed-English `directory` and `extra args` fields in memory, expands
upstream's `~` against `USERPROFILE`, and requires an absolute directory.
This is part of a requested start, not an inspect-only API: upstream's normal
startup migrations may run during that show. Captured settings and full QEMU
arguments are never printed by the adapter.

It then appends one temporary `-qmp` server at `<VM directory>\qmp.sock`.
The original upstream hashed endpoint stays intact. The caller's temporary
argument string stays byte-for-byte as a prefix; a newline separates the new
option so a trailing shell comment cannot swallow it. Upstream still adds
the VM's saved `extra_args` normally. Existing matching QMP servers in saved
or temporary arguments are detected and are not duplicated. Ambiguous or
conflicting matching endpoints are rejected. Path commas are doubled for
QEMU, and quotes/backslashes are escaped for upstream's argument grammar.

Standard input/output/error, environment, working directory and upstream
exit codes pass through. No shell executes the argument string in the
adapter. A hidden GUI invocation creates no child console window; a caller
with a console retains its console behavior.

The legacy socket path must fit Windows' 107-byte limit and live on a file
system supporting AF_UNIX socket entries. A stale socket/link from a previous
test may need to be removed after that VM is fully stopped; the adapter does
not remove socket files or interfere with a running VM.

## Scope

This covers the current Reims-Go GUI/MCP start path for an existing VM,
which invokes `reims-ctl start NAME`. It does not inject an endpoint into
`create --start`, TUI-started VMs, or printed `command` scripts. Those entry
points bypass this start interception. Native `update` is only passed through
and is outside this locally packaged adapter's update contract; install new
runtime bundles through Reims-Go.

Upstream already supports adding frontend QMP sockets natively with
`start NAME --extra-args "-qmp 'unix:PATH,server=on,wait=off'"`.
The adapter supplies that option because the deployed Go GUI does not pass
it. No Xcode, guest rebuild or Go client modification is involved.

## Rebuild and verify

Use Windows amd64 and Go 1.27.4. Set $UpstreamRoot to the extracted upstream nightly directory containing bin/reims-ctl.exe. The adapter has no third-party dependencies.

```powershell
go test -v ./...
go build -trimpath -ldflags '-s -w' -o bin/reims-ctl.exe .
.\verify-real.ps1 -UpstreamRoot $UpstreamRoot
```

The tests use a copied test executable as a fake upstream and check real
child-process stdin/stdout/stderr, environment, cwd and exit-code passthrough,
argument preservation, quoting, comments, duplicate endpoints and failures.

`verify-real.ps1` uses `.debug` and a temporary VM directory for a short socket path. A test-only
bridge translates the adapter's `start` into the real upstream **`command`**.
It never runs QEMU's VM command or starts a VM. An isolated synthetic registry,
VM configuration and migration-level-7 record ensure no real VM metadata is
used. It verifies upstream's actual Rust parser preserves saved and temporary
arguments, prints exactly two QMP endpoints and leaves the synthetic VM
configuration unchanged. The report is
`.debug/real-probe/verification.json`. It also runs the renamed real ctl's
`--version`. Only safe endpoint fields are reported; the full generated QEMU
script is not emitted.

This validation does not replace the packager's cold-boot and MCP screenshot
test. No production runtime or real VM was changed by these tests.
