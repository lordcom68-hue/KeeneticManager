[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ArtifactsRoot,
    [string]$PreviousSetup,
    # A clean Windows VM/user must have no existing Preview package or profile.
    [switch]$DisposableVm
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $IsWindows -or [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne 'X64') {
    throw 'Run this test on Windows x64.'
}
$hosted = $env:GITHUB_ACTIONS -eq 'true' -and $env:RUNNER_ENVIRONMENT -eq 'github-hosted'
if (-not $hosted -and -not $DisposableVm) {
    throw 'Use a disposable Windows VM/user and pass -DisposableVm; do not run this installer test in your daily Windows profile.'
}

$inputs = (Resolve-Path -LiteralPath $ArtifactsRoot).Path
$versionSource = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../core/app_version.py') -Raw
$version = [regex]::Match($versionSource, '(?m)^APP_VERSION\s*=\s*"(\d+\.\d+\.\d+-rc\d+)"').Groups[1].Value
if (-not $version) { throw 'RC version missing from the matching source checkout.' }
$base = "KeeneticManager-$version"
$portableName = "$base-portable.zip"
$setupName = "$base-Setup.exe"
$sumsFile = Join-Path $inputs 'SHA256SUMS.txt'
$allowedMembers = @($portableName, $setupName, "$base-source.zip")
$manifest = @{}
foreach ($line in Get-Content -LiteralPath $sumsFile) {
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $entry = [regex]::Match($line, '^([0-9a-fA-F]{64})  ([A-Za-z0-9._-]+)$')
    if (-not $entry.Success -or $entry.Groups[2].Value -cnotin $allowedMembers -or
        $manifest.ContainsKey($entry.Groups[2].Value)) {
        throw 'Malformed or unexpected checksum entry.'
    }
    $manifest[$entry.Groups[2].Value] = $entry.Groups[1].Value
}

function Assert-ArtifactHashes {
    foreach ($name in @($portableName, $setupName)) {
        $file = Join-Path $inputs $name
        if (-not $manifest.ContainsKey($name) -or
            (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $manifest[$name]) {
            throw "SHA-256 verification failed for $name."
        }
    }
}
Assert-ArtifactHashes
if ($PreviousSetup) {
    if ($version -eq '1.1.0-rc1') {
        throw 'The upgrade target must be newer than the RC1 fixture.'
    }
    $PreviousSetup = (Resolve-Path -LiteralPath $PreviousSetup).Path
    $rc1Sha = 'de0427ce939e84e6f6281c893dc28710c424b6afc92c4383916305175af80b6f'
    if ((Get-FileHash -LiteralPath $PreviousSetup -Algorithm SHA256).Hash -ne $rc1Sha) {
        throw 'PreviousSetup is not the published 1.1.0-rc1 NSIS Setup.'
    }
}

$keyName = 'Software\Microsoft\Windows\CurrentVersion\Uninstall\KeeneticManagerPreview-0ED736D4-1583-49B3-B643-367A862C8430'
$userKey = [Microsoft.Win32.RegistryKey]::OpenBaseKey(
    [Microsoft.Win32.RegistryHive]::CurrentUser, [Microsoft.Win32.RegistryView]::Registry64
)
function Get-RegisterValue([string]$Name) {
    $key = $userKey.OpenSubKey($keyName)
    if ($null -eq $key) { return $null }
    try { return $key.GetValue($Name) } finally { $key.Dispose() }
}
function Assert-NoRegistration {
    $key = $userKey.OpenSubKey($keyName)
    if ($null -ne $key) {
        $key.Dispose()
        throw 'An existing Preview registration was found or not removed.'
    }
}

function Invoke-Executable([string]$File, [string]$Arguments = '', [int]$TimeoutMs = 45000) {
    $info = [System.Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $File
    $info.Arguments = $Arguments
    $info.WorkingDirectory = Split-Path -Parent $File
    $info.UseShellExecute = $false
    $process = [System.Diagnostics.Process]::Start($info)
    try {
        if (-not $process.WaitForExit($TimeoutMs)) {
            # Only our own test process and any child it launched.
            $process.Kill($true)
            throw "Test process timed out: $(Split-Path -Leaf $File)"
        }
        return $process.ExitCode
    } finally {
        $process.Dispose()
    }
}
function Assert-ExitZero([string]$File, [string]$Arguments = '') {
    $status = Invoke-Executable $File $Arguments
    if ($status -ne 0) {
        throw "Expected successful exit from $(Split-Path -Leaf $File), got $status."
    }
}

Assert-NoRegistration
$profile = Join-Path $env:LOCALAPPDATA 'KeeneticManager-Preview'
$defaultInstall = Join-Path $env:LOCALAPPDATA 'Programs/Keenetic Manager Preview'
$shortcut = Join-Path ([Environment]::GetFolderPath('Programs')) 'Keenetic Manager Preview.lnk'
$desktop = [Environment]::GetFolderPath('DesktopDirectory', 'DoNotVerify')
$desktopShortcut = Join-Path $desktop 'Keenetic Manager Preview.lnk'
if ((Test-Path -LiteralPath $profile) -or (Test-Path -LiteralPath $defaultInstall) -or
    (Test-Path -LiteralPath $shortcut) -or (Test-Path -LiteralPath $desktopShortcut)) {
    throw 'An existing Preview installation, shortcut or profile was found; use a clean VM/user.'
}
$tempBase = if ($hosted) { $env:RUNNER_TEMP } else { [System.IO.Path]::GetTempPath() }
if ([string]::IsNullOrWhiteSpace($tempBase)) {
    throw 'Test workspace is unavailable.'
}
$testRoot = Join-Path $tempBase ('km-cross-' + [guid]::NewGuid().ToString('N').Substring(0,12))
New-Item -ItemType Directory -Path $testRoot | Out-Null
$setup = Join-Path $inputs $setupName
$extractRoot = Join-Path $testRoot 'portable'
$portableApp = Join-Path $extractRoot "$base-portable"
$installed = Join-Path $testRoot 'Custom folder with spaces'
$refused = Join-Path $testRoot 'Unrelated folder'
New-Item -ItemType Directory -Path $refused | Out-Null
$sentinel = Join-Path $refused 'leave-me.txt'
Set-Content -LiteralPath $sentinel -Value 'Unrelated fixture must survive'

$envNames = @(
    'KEENETIC_MANAGER_RELEASE_SMOKE_TEST_MS', 'KEENETIC_MANAGER_DATA_DIR',
    'KEENETIC_MANAGER_SETTINGS_FILE', 'KEENETIC_MANAGER_PROFILE',
    'QT_QPA_PLATFORM', 'QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH'
)
$previousEnv = @{}
foreach ($name in $envNames) {
    $previousEnv[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    [Environment]::SetEnvironmentVariable($name, $null, 'Process')
}
$env:KEENETIC_MANAGER_RELEASE_SMOKE_TEST_MS = '700'

function Get-PayloadHashes([string]$AppDir, [string[]]$Exclude) {
    $hashes = [System.Collections.Generic.Dictionary[string, string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($file in Get-ChildItem -LiteralPath $AppDir -File -Recurse -Force) {
        $relative = [System.IO.Path]::GetRelativePath($AppDir, $file.FullName).Replace('\', '/')
        if ($relative -in $Exclude) { continue }
        if ($file.Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
            throw "Unexpected link in package payload: $relative"
        }
        $hashes.Add($relative, (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash)
    }
    return ,$hashes
}

function Assert-InstalledPayload([string]$AppDir, [string[]]$ExtraFiles = @()) {
    $actual = Get-PayloadHashes $AppDir (@('Uninstall.exe', '.keenetic-manager-preview-install') + $ExtraFiles)
    foreach ($relative in $portableHashes.Keys) {
        if (-not $actual.ContainsKey($relative) -or $actual[$relative] -ne $portableHashes[$relative]) {
            throw "Installed payload missing or different from portable: $relative"
        }
    }
    foreach ($relative in $actual.Keys) {
        if (-not $portableHashes.ContainsKey($relative)) {
            throw "Unexpected installed payload: $relative"
        }
    }
}

function Assert-AppDb([string]$AppDir, [string]$ProfileDir, [string]$Mode = 'empty') {
    $database = Join-Path $ProfileDir 'database/routers.db'
    if (-not (Test-Path -LiteralPath $database -PathType Leaf)) {
        throw 'Expected SQLite database is missing from the separate profile.'
    }
    $dbProbe = @'
import sqlite3, sys
from pathlib import Path

mode = sys.argv[2]
uri = Path(sys.argv[1]).resolve().as_uri() + ("?mode=rw" if mode == "seed" else "?mode=ro")
con = sqlite3.connect(uri, uri=True)
try:
    fixture = ("genuine-profile-db-survived",)
    if con.execute("SELECT COUNT(*) FROM routers").fetchone() != (0,):
        raise SystemExit("Expected an empty disposable test profile")
    if mode == "seed":
        con.execute("CREATE TABLE release_smoke_fixture (value TEXT NOT NULL)")
        con.execute("INSERT INTO release_smoke_fixture VALUES (?)", fixture)
        con.commit()
    elif mode == "retained":
        if con.execute("SELECT value FROM release_smoke_fixture").fetchall() != [fixture]:
            raise SystemExit("The profile database lost its test data")
finally:
    con.close()
'@
    $probePath = Join-Path $testRoot 'check-profile-db.py'
    Set-Content -LiteralPath $probePath -Value $dbProbe -Encoding utf8
    Assert-ExitZero (Join-Path $AppDir 'runtime/python.exe') ('"{0}" "{1}" {2}' -f $probePath, $database, $Mode)
}

function Uninstall-Checked([string]$AppDir) {
    $installedExe = Join-Path $AppDir 'KeeneticManager.exe'
    $runtimeExe = Join-Path $AppDir 'runtime/pythonw.exe'
    Assert-ExitZero (Join-Path $AppDir 'Uninstall.exe') '/S'
    # Normal NSIS uninstall may continue from its temporary copy.
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while (((Get-RegisterValue InstallLocation) -or (Test-Path -LiteralPath $installedExe)) -and
            [DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 200
    }
    Assert-NoRegistration
    if ((Test-Path -LiteralPath $installedExe) -or (Test-Path -LiteralPath $runtimeExe) -or
        (Test-Path -LiteralPath $shortcut)) {
        throw 'Uninstall did not remove the app or its shortcut.'
    }
    foreach ($relative in $portableHashes.Keys) {
        if (Test-Path -LiteralPath (Join-Path $AppDir $relative)) {
            throw "Uninstall left a distributed file in place: $relative"
        }
    }
}

try {
    $portableZip = Join-Path $inputs $portableName
    $archive = [System.IO.Compression.ZipFile]::OpenRead($portableZip)
    try {
        $entries = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
        foreach ($entry in $archive.Entries) {
            $n = $entry.FullName
            if (-not $n.StartsWith("$base-portable/", [StringComparison]::Ordinal) -or
                $n -match '(^|/)\.\.?(/|$)|[\\:]' -or -not $entries.Add($n)) {
                throw 'Unsafe, duplicate or unexpected path in portable archive.'
            }
        }
    } finally { $archive.Dispose() }
    Expand-Archive -LiteralPath $portableZip -DestinationPath $extractRoot
    $portableHashes = Get-PayloadHashes $portableApp @('portable.flag', 'portable_profile.json')
    $launcher = Join-Path $portableApp 'KeeneticManager.exe'
    if ((Get-Item -LiteralPath $launcher).VersionInfo.ProductVersion -ne $version -or
        (Get-Item -LiteralPath $setup).VersionInfo.ProductVersion -ne $version) {
        throw 'Executable product version does not match the matching source checkout.'
    }
    Assert-ExitZero $launcher
    Assert-AppDb $portableApp (Join-Path $portableApp 'data')
    if (Test-Path -LiteralPath $profile) { throw 'Portable leaked into the installed Preview profile.' }

    if ((Invoke-Executable $setup "/S /D=$refused") -eq 0 -or
        (Get-Content -LiteralPath $sentinel -Raw).Trim() -cne 'Unrelated fixture must survive' -or
        (Test-Path -LiteralPath (Join-Path $refused 'KeeneticManager.exe'))) {
        throw 'Installer did not safely reject an unrelated nonempty directory.'
    }
    Assert-NoRegistration
    # Exercise a truly new destination: creating it here used to hide a
    # path-validation error that rejected the folder on a fresh install.
    if (Test-Path -LiteralPath $installed) { throw 'The fresh-install target must not exist yet.' }
    # NSIS takes /D= as the last argument, with raw spaces and no quotes.
    Assert-ExitZero $setup "/S /D=$installed"
    if ((Test-Path -LiteralPath $desktopShortcut) -or (Get-RegisterValue DesktopShortcut)) {
        throw 'Silent setup unexpectedly opted into the desktop shortcut.'
    }
    $installedLauncher = Join-Path $installed 'KeeneticManager.exe'
    $uninstall = Join-Path $installed 'Uninstall.exe'
    if ((Get-RegisterValue InstallLocation) -ne $installed -or
        -not (Test-Path -LiteralPath $uninstall -PathType Leaf) -or
        -not (Test-Path -LiteralPath $shortcut -PathType Leaf) -or
        (Test-Path -LiteralPath (Join-Path $installed 'portable.flag')) -or
        (Test-Path -LiteralPath $defaultInstall)) {
        throw 'Setup did not honor its custom path, registration or installed profile.'
    }
    Assert-InstalledPayload $installed
    Assert-ExitZero $installedLauncher
    Assert-AppDb $installed $profile 'seed'
    $keepData = Join-Path $profile 'profile-fixture.txt'
    $keepFile = Join-Path $installed 'unrelated-fixture.txt'
    Set-Content -LiteralPath $keepData -Value 'Keep profile file'
    Set-Content -LiteralPath $keepFile -Value 'Keep unrelated install-folder file'
    $expectedProfileHash = (Get-FileHash -LiteralPath $keepData).Hash
    $expectedFileHash = (Get-FileHash -LiteralPath $keepFile).Hash

    # Simulate an in-use bundled executable without ever killing real programs.
    $runtime = Join-Path $installed 'runtime/pythonw.exe'
    $fileHashBefore = (Get-FileHash -LiteralPath $runtime).Hash
    $lock = [System.IO.File]::Open($runtime, 'Open', 'Read', 'None')
    try {
        if ((Invoke-Executable $setup '/S') -eq 0) {
            throw 'Setup unexpectedly overwrote a locked application.'
        }
    } finally { $lock.Dispose() }
    if ((Get-FileHash -LiteralPath $runtime).Hash -ne $fileHashBefore) {
        throw 'The rejected update changed a locked file.'
    }
    Assert-ExitZero $setup '/S'
    if ((Get-RegisterValue InstallLocation) -ne $installed -or
        (Get-FileHash -LiteralPath $keepData).Hash -ne $expectedProfileHash -or
        (Get-FileHash -LiteralPath $keepFile).Hash -ne $expectedFileHash) {
        throw 'Updating did not preserve the registered path or existing data.'
    }
    Assert-InstalledPayload $installed @('unrelated-fixture.txt')
    Assert-ExitZero $installedLauncher
    Assert-AppDb $installed $profile 'retained'

    Uninstall-Checked $installed
    Assert-AppDb $portableApp $profile 'retained'
    if ((Get-FileHash -LiteralPath $keepData).Hash -ne $expectedProfileHash -or
        (Get-FileHash -LiteralPath $keepFile).Hash -ne $expectedFileHash) {
        throw 'Uninstall removed or changed unrelated files.'
    }

    if ($PreviousSetup) {
        # The custom-path scenario has completed. RC1 has no folder chooser
        # or ownership marker and installs to the original default location.
        if (Test-Path -LiteralPath $defaultInstall) {
            throw 'The default folder was unexpectedly used in the custom-path scenario.'
        }
        Assert-ExitZero $PreviousSetup '/S'
        $oldLauncher = Join-Path $defaultInstall 'KeeneticManager.exe'
        $marker = Join-Path $defaultInstall '.keenetic-manager-preview-install'
        if ((Get-RegisterValue InstallLocation) -ne $defaultInstall -or
            (Get-RegisterValue DisplayVersion) -ne '1.1.0-rc1' -or
            (Test-Path -LiteralPath $marker)) {
            throw 'Did not establish the legacy RC1 installation scenario.'
        }
        Assert-ExitZero $oldLauncher
        Assert-ExitZero $setup '/S'
        if ((Get-RegisterValue InstallLocation) -ne $defaultInstall -or
            (Get-RegisterValue DisplayVersion) -ne $version -or
            -not (Test-Path -LiteralPath $marker -PathType Leaf) -or
            (Get-FileHash -LiteralPath $keepData).Hash -ne $expectedProfileHash) {
            throw 'Upgrade from the published RC1 failed or changed the Preview profile.'
        }
        Assert-InstalledPayload $defaultInstall
        Assert-ExitZero $oldLauncher
        Assert-AppDb $defaultInstall $profile 'retained'
        Uninstall-Checked $defaultInstall
        Assert-AppDb $portableApp $profile 'retained'
        if ((Get-FileHash -LiteralPath $keepData).Hash -ne $expectedProfileHash) {
            throw 'Uninstall after the RC1 migration changed the Preview profile.'
        }
        Write-Host 'Checked upgrade from the exact published 1.1.0-rc1 Setup without moving the install or deleting profile data.'
    }
    Assert-ArtifactHashes
    Write-Host "Exact published-package smoke passed: $portableName and $setupName."
    Write-Host 'Checked native x64 launch, custom install, all installed file hashes, locked-update rejection, reinstall and SQLite profile preservation.'
} finally {
    foreach ($name in $envNames) {
        [Environment]::SetEnvironmentVariable($name, $previousEnv[$name], 'Process')
    }
    $userKey.Dispose()
}
