# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

[CmdletBinding()]
param(
    [switch]$SkipBuild,
    [ValidateSet("clang", "msvc", "zig")]
    [string]$BackendCompiler = "clang",
    [string]$InnoSetupCompiler,
    [string]$Version,
    [int]$JobCount = 0
)

$ErrorActionPreference = "Stop"
$serverRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))
$distRoot = Join-Path $PSScriptRoot "dist\AutoYou-win-x64"
$outputRoot = Join-Path $PSScriptRoot "dist\unofficial"
$installerScript = Join-Path $serverRoot "installer\AutoYouInstaller.iss"
$modelNotices = Join-Path $serverRoot "installer\MODEL-LICENSES.txt"

function Resolve-PythonExe {
    $venvPython = Join-Path $serverRoot ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
        return $venvPython
    }
    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($python) {
        return $python.Source
    }
    throw "Python was not found. Create AutoYou-Server\.venv or install Python 3.12+ before packaging."
}

function Resolve-InnoCompiler {
    if (-not [string]::IsNullOrWhiteSpace($InnoSetupCompiler)) {
        if (-not (Test-Path -LiteralPath $InnoSetupCompiler -PathType Leaf)) {
            throw "Inno Setup compiler was not found at '$InnoSetupCompiler'."
        }
        return [System.IO.Path]::GetFullPath($InnoSetupCompiler)
    }
    foreach ($name in @("ISCC.exe", "ISCC")) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($command) {
            return $command.Source
        }
    }
    foreach ($path in @(
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Antigravity IDE\resources\app\node_modules\innosetup\bin\ISCC.exe")
    )) {
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            return $path
        }
    }
    throw "Inno Setup 6 was not found. Install it, then rerun this script or pass -InnoSetupCompiler <path>."
}

function Get-GitValue {
    param([string]$Path, [string[]]$Arguments)
    $value = & git -C $Path @Arguments 2>$null
    if ($LASTEXITCODE -ne 0) {
        return "unknown"
    }
    return (($value | Out-String).Trim())
}

# A standalone Server checkout must never run a script from an unrelated parent directory.
$superproject = Get-GitValue -Path $serverRoot -Arguments @("rev-parse", "--show-superproject-working-tree")
$repoRoot = if ($superproject -and $superproject -ne "unknown") { $superproject } else { $serverRoot }
# Capture the input tree before the build refreshes generated legal metadata.
$source = [ordered]@{
    rootCommit = Get-GitValue -Path $repoRoot -Arguments @("rev-parse", "HEAD")
    serverCommit = Get-GitValue -Path $serverRoot -Arguments @("rev-parse", "HEAD")
    rootDirty = [bool](Get-GitValue -Path $repoRoot -Arguments @("status", "--porcelain"))
    serverDirty = [bool](Get-GitValue -Path $serverRoot -Arguments @("status", "--porcelain"))
}

if (-not $SkipBuild) {
    $buildScript = Join-Path $PSScriptRoot "build-all.ps1"
    $buildArguments = @{
        Configuration = "Debug"
        ReleaseProfile = "connector-full"
        BackendCompiler = $BackendCompiler
        SkipReleaseLegalGate = $true
    }
    if ($JobCount -gt 0) {
        $buildArguments["JobCount"] = $JobCount
    }
    if (-not [string]::IsNullOrWhiteSpace($Version)) {
        $buildArguments["Version"] = $Version
    }
    Write-Host "Building the unofficial Windows x64 connector-full distribution..."
    & $buildScript @buildArguments
    if (-not $?) {
        throw "Windows desktop build failed."
    }
}

foreach ($required in @(
    (Join-Path $distRoot "AutoYou.exe"),
    (Join-Path $distRoot "Backend\AutoYou.exe"),
    (Join-Path $distRoot "Backend\runtime_integrity.json"),
    (Join-Path $distRoot "release-profile.json"),
    (Join-Path $distRoot "Legal\LICENSE"),
    (Join-Path $distRoot "Legal\NOTICE.txt"),
    (Join-Path $distRoot "Legal\THIRD-PARTY-NOTICES.md"),
    (Join-Path $distRoot "Legal\sbom.cdx.json"),
    $installerScript,
    $modelNotices
)) {
    if (-not (Test-Path -LiteralPath $required)) {
        throw "Required distribution file is missing: $required"
    }
}

$pythonExe = Resolve-PythonExe
$backend = Join-Path $distRoot "Backend"
if ($repoRoot -ne $serverRoot) {
    $auditScript = Join-Path $repoRoot "scripts\audit_distribution_boundaries.py"
    & $pythonExe $auditScript --backend-bundle $backend
    if ($LASTEXITCODE -ne 0) {
        throw "Distribution boundary audit failed."
    }
} elseif ($SkipBuild) {
    # Fresh standalone builds already run this check in build-backend.ps1.
    $integrity = Get-Content -Raw -LiteralPath (Join-Path $backend "runtime_integrity.json") | ConvertFrom-Json
    $checks = @("--bundle-root", $backend, "--repo-root", $serverRoot,
        "--allow-source-dir", "runtime_stdlib", "--allow-source-dir", "runtime_site_packages",
        "--skip-dir", "node", "--skip-dir", "runtime/node", "--skip-dir", "runtime/playwright",
        "--skip-dir", "runtime/tunnelmole")
    foreach ($path in $integrity.allowed_python_files) { $checks += @("--allow-source-file", $path) }
    & $pythonExe (Join-Path $serverRoot "scripts\verify_backend_hardening.py") @checks
    if ($LASTEXITCODE -ne 0) { throw "Backend hardening check failed." }
}

$versionPath = Join-Path $serverRoot "VERSION"
$resolvedVersion = if ([string]::IsNullOrWhiteSpace($Version)) {
    (Get-Content -Raw -LiteralPath $versionPath).Trim()
} else {
    $Version
}
$profile = Get-Content -Raw -LiteralPath (Join-Path $distRoot "release-profile.json") | ConvertFrom-Json
if ($profile.releaseProfile -ne "connector-full" -or $profile.version -ne $resolvedVersion -or
    $profile.commit -ne $source.serverCommit) {
    throw "The packaged server does not match the selected version, profile or Git revision. Rebuild first."
}
$buildMetadata = [ordered]@{
    distribution = "unofficial-user-build"
    platform = "windows-x64"
    configuration = "Debug"
    releaseProfile = "connector-full"
    version = $resolvedVersion
    official = $false
    signed = $false
    models = "downloaded during setup"
    modelSetupCommand = "AutoYou.exe --preload-models"
    modelDataDefault = "%LOCALAPPDATA%\AutoYou\models"
    qwenModelStorageDefault = "%USERPROFILE%\.ollama\models"
    modelDownloadApproxBytes = 50000000000
    source = $source
}
$buildMetadataPath = Join-Path $distRoot "unofficial-build.json"
$buildMetadata | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $buildMetadataPath -Encoding utf8

New-Item -ItemType Directory -Force -Path $outputRoot | Out-Null
$compiler = Resolve-InnoCompiler
$userProfileRoot = [System.IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd(
    [System.IO.Path]::DirectorySeparatorChar,
    [System.IO.Path]::AltDirectorySeparatorChar
)
$shortPayloadRoot = Join-Path $userProfileRoot ("AYPKG-" + [guid]::NewGuid().ToString("N").Substring(0, 10))
$resolvedShortPayloadRoot = [System.IO.Path]::GetFullPath($shortPayloadRoot).TrimEnd(
    [System.IO.Path]::DirectorySeparatorChar,
    [System.IO.Path]::AltDirectorySeparatorChar
)
$expectedPayloadPrefix = $userProfileRoot + [System.IO.Path]::DirectorySeparatorChar
$pathComparison = [System.StringComparison]::OrdinalIgnoreCase
if (-not $resolvedShortPayloadRoot.StartsWith($expectedPayloadPrefix, $pathComparison) -or
    (Split-Path -Leaf $resolvedShortPayloadRoot) -notmatch "^AYPKG-[0-9a-f]{10}$") {
    throw "Refusing to stage the installer payload outside the expected short user-profile path."
}
if (Test-Path -LiteralPath $resolvedShortPayloadRoot) {
    throw "Short installer payload staging path already exists: $resolvedShortPayloadRoot"
}
$fastCopyScript = Join-Path $serverRoot "scripts\copy_payload_fast.py"
$installerName = "AutoYouSetup-win-x64-unofficial"
$compilerArguments = @(
    "/DMyAppName=AutoYou (Unofficial)",
    "/DMyAppVersion=$resolvedVersion",
    "/DMyPublisher=Unofficial user build",
    "/DMyDistDir=$resolvedShortPayloadRoot",
    "/DMyOutputDir=$outputRoot",
    "/DMyOutputBaseFilename=$installerName",
    $installerScript
)
try {
    Write-Host "Staging installer payload at short path $resolvedShortPayloadRoot..."
    & $pythonExe $fastCopyScript $distRoot $resolvedShortPayloadRoot
    if ($LASTEXITCODE -ne 0) {
        throw "Could not stage the Windows installer payload."
    }

    Write-Host "Compiling $installerName.exe with Inno Setup..."
    & $compiler @compilerArguments
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup compilation failed."
    }
}
finally {
    if (Test-Path -LiteralPath $resolvedShortPayloadRoot) {
        $stagingInfo = Get-Item -LiteralPath $resolvedShortPayloadRoot -Force
        if (-not $stagingInfo.FullName.Equals($resolvedShortPayloadRoot, $pathComparison) -or
            -not $stagingInfo.FullName.StartsWith($expectedPayloadPrefix, $pathComparison) -or
            (Split-Path -Leaf $stagingInfo.FullName) -notmatch "^AYPKG-[0-9a-f]{10}$" -or
            ($stagingInfo.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing to recursively remove an unexpected installer payload staging path."
        }

        Remove-Item -LiteralPath $resolvedShortPayloadRoot -Recurse -Force
        Write-Host "Removed temporary installer payload staging directory."
    }
}

$installerPath = Join-Path $outputRoot "$installerName.exe"
if (-not (Test-Path -LiteralPath $installerPath -PathType Leaf)) {
    throw "Inno Setup completed without producing '$installerPath'."
}
$installerHash = (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash.ToLowerInvariant()
$manifest = [ordered]@{
    distribution = "unofficial-user-build"
    platform = "windows-x64"
    version = $resolvedVersion
    installer = [ordered]@{
        filename = Split-Path -Leaf $installerPath
        sizeBytes = (Get-Item -LiteralPath $installerPath).Length
        sha256 = $installerHash
    }
    source = $buildMetadata.source
}
$manifestPath = Join-Path $outputRoot "BUILD-MANIFEST.json"
$manifest | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $manifestPath -Encoding utf8
Set-Content -LiteralPath (Join-Path $outputRoot "SHA256SUMS.txt") -Value "$installerHash *$installerName.exe" -Encoding ascii

Write-Host "Unofficial Windows installer ready: $installerPath"
Write-Host "SHA256: $installerHash"
Write-Host "Build manifest: $manifestPath"
