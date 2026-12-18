param(
    [Parameter(Mandatory)][string]$UpstreamRoot
)
$ErrorActionPreference = 'Stop'
$UpstreamRoot = (Resolve-Path -LiteralPath $UpstreamRoot).Path
Set-Location -LiteralPath $PSScriptRoot
$probeRoot = Join-Path $PSScriptRoot '.debug\real-probe'
$probeBin = Join-Path $probeRoot 'bin'
$realBin = Join-Path $probeRoot 'real\bin'
# Keep the synthetic socket short even inside a long checkout path.
$vmDir = Join-Path ([IO.Path]::GetTempPath()) ("VM 'q, 测试-" + [Guid]::NewGuid().ToString('N').Substring(0,12))
if ([Text.Encoding]::UTF8.GetByteCount((Join-Path $vmDir 'qmp.sock')) -ge 100) {throw 'Choose a shorter TEMP directory'}
New-Item -ItemType Directory -Path $vmDir | Out-Null
$configDir = Join-Path $probeRoot 'config'
$dataDir = Join-Path $probeRoot 'data'
$cacheDir = Join-Path $probeRoot 'cache'
$tmpDir = Join-Path $probeRoot 'tmp'
foreach ($dir in @($probeBin, $realBin, $vmDir, $configDir, $dataDir, $cacheDir, $tmpDir)) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'bin\reims-ctl.exe') -Destination (Join-Path $probeBin 'reims-ctl.exe')
Copy-Item -LiteralPath (Join-Path $UpstreamRoot 'bin\reims-ctl.exe') -Destination (Join-Path $realBin 'reims-ctl-upstream.exe')
& go build -trimpath -o (Join-Path $probeBin 'reims-ctl-upstream.exe') ./testdata/commandbridge
if ($LASTEXITCODE -ne 0) { throw 'test bridge build failed' }

# Use a synthetic registry, never a user's VM.
$registry = "[[vm]]`nname = 'adapter-probe'`ndir = " + [char]34 + $vmDir.Replace('\', '\\').Replace('"', '\"') + [char]34 + "`n"
[IO.File]::WriteAllText((Join-Path $configDir 'vms.toml'), $registry, [Text.UTF8Encoding]::new($false))
[IO.File]::WriteAllText((Join-Path $configDir 'migrations.toml'), "done = 7`ndeferred = []`n", [Text.UTF8Encoding]::new($false))
$vmConfig = @'
name = "adapter-probe"
profile = "q35-x86_64"
cpus = 2
memory_mib = 2048
disk = "absent-test-only.qcow2"
disk_format = "qcow2"
graphics = "reims-vgpu"
extra_args = ["-name", "saved-qmp-probe", "-drive", "file=E:\\test path\\saved-probe.qcow2,id=saved-probe"]
[q35]
opencore = "absent-opencore.qcow2"
firmware_code = "absent-OVMF_CODE.fd"
firmware_vars = "absent-OVMF_VARS.fd"
cpu_model = "Skylake-Client"
cpu_flags = ""
[audio]
enabled = false
[network]
enabled = true
mac = "52:54:00:12:34:56"
'@
[IO.File]::WriteAllText((Join-Path $vmDir 'vm.toml'), $vmConfig, [Text.UTF8Encoding]::new($false))
$before = (Get-FileHash -LiteralPath (Join-Path $vmDir 'vm.toml')).Hash

$envNames = @('REIMS_CTL_CONFIG_DIR', 'REIMS_CTL_DATA_DIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'TEMP', 'TMP', 'TMPDIR', 'REIMS_CTL_QEMU', 'ADAPTER_VERIFY_REAL_CTL', 'ADAPTER_VERIFY_VM_DIR')
$savedEnv = @{}
foreach ($name in $envNames) { $savedEnv[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
try {
    $env:REIMS_CTL_CONFIG_DIR = $configDir
    $env:REIMS_CTL_DATA_DIR = $dataDir
    $env:XDG_CONFIG_HOME = $configDir
    $env:XDG_DATA_HOME = $dataDir
    $env:XDG_CACHE_HOME = $cacheDir
    $env:TEMP = $tmpDir
    $env:TMP = $tmpDir
    $env:TMPDIR = $tmpDir
    $env:REIMS_CTL_QEMU = Join-Path $UpstreamRoot 'qemu\bin\qemu-system-x86_64.exe'
    $env:ADAPTER_VERIFY_REAL_CTL = Join-Path $realBin 'reims-ctl-upstream.exe'
    $env:ADAPTER_VERIFY_VM_DIR = $vmDir
    $extra = "-name 'temporary-qmp-probe' # trailing comment remains intact"
    $reportRaw = & (Join-Path $probeBin 'reims-ctl.exe') start --env 'ADAPTER_PROBE=space value' --extra-args $extra adapter-probe | Out-String
    if ($LASTEXITCODE -ne 0) { throw 'real upstream parser verification failed' }
    $report = $reportRaw | ConvertFrom-Json
    $report | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $probeRoot 'verification.json')
    if ($report.qmp_endpoints_in_argument_block -ne 2 -or !$report.legacy_endpoint_preserved -or !$report.saved_arguments_preserved -or !$report.temporary_arguments_preserved -or $report.qemu_command_executed) {
        throw 'real upstream parser verification did not preserve the expected arguments'
    }
    $after = (Get-FileHash -LiteralPath (Join-Path $vmDir 'vm.toml')).Hash
    if ($before -ne $after) { throw 'isolated VM settings were changed' }
    $report | Add-Member -NotePropertyName isolated_vm_config_unchanged -NotePropertyValue $true
    $report | ConvertTo-Json | Tee-Object -FilePath (Join-Path $probeRoot 'verification.json')
    & $env:ADAPTER_VERIFY_REAL_CTL --version
    if ($LASTEXITCODE -ne 0) { throw 'renamed upstream version probe failed' }
} finally {
    foreach ($name in $envNames) { [Environment]::SetEnvironmentVariable($name, $savedEnv[$name], 'Process') }
    Remove-Item -LiteralPath (Join-Path $vmDir 'vm.toml') -ErrorAction SilentlyContinue
    if (-not (Get-ChildItem -LiteralPath $vmDir -Force)) { [IO.Directory]::Delete($vmDir) }
}
