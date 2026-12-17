# Copyright (c) 2026 OpenStorey LLC. All rights reserved.
# Licensed under the AutoYou Source-Available License.
# See LICENSE in the project root for license information.

[CmdletBinding()]
param(
    [ValidateSet("cpu", "nvidia", "host")]
    [string]$GpuProfile = "cpu"
)

$ErrorActionPreference = "Stop"
$bundleRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$archivePath = Join-Path $bundleRoot "autoyou-server.oci.tar"
$envPath = Join-Path $bundleRoot ".env.docker"
$envExamplePath = Join-Path $bundleRoot "docker.env.example"

if (-not (Test-Path -LiteralPath $archivePath -PathType Leaf)) {
    throw "Missing autoyou-server.oci.tar beside this installer."
}
if (-not (Test-Path -LiteralPath $envExamplePath -PathType Leaf)) {
    throw "Missing docker.env.example beside this installer."
}
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker Desktop is required. Install and start Docker Desktop, then run this installer again."
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    throw "Docker is installed but its engine is not ready. Start Docker Desktop, then run this installer again."
}

$platform = switch ([Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()) {
    "Arm64" { "linux/arm64"; break }
    "X64" { "linux/amd64"; break }
    default { throw "Unsupported Windows CPU architecture: $([Runtime.InteropServices.RuntimeInformation]::OSArchitecture)" }
}

if (-not (Test-Path -LiteralPath $envPath -PathType Leaf)) {
    $securePassword = Read-Host "Set the AutoYou server password; it will be saved in .env.docker" -AsSecureString
    if ($securePassword.Length -lt 12) {
        throw "Use a password with at least 12 characters."
    }
    $passwordPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
    try {
        $plainPassword = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($passwordPointer)
        if ($plainPassword -notmatch '^[A-Za-z0-9._~-]{12,128}$') {
            throw "Use 12 to 128 ASCII letters, digits, periods, underscores, tildes, or hyphens."
        }
        $envText = [IO.File]::ReadAllText($envExamplePath)
        $envText = $envText.Replace("replace-with-a-long-unique-password", $plainPassword)
        [IO.File]::WriteAllText($envPath, $envText, [Text.UTF8Encoding]::new($false))
        $acl = Get-Acl -LiteralPath $envPath
        $acl.SetAccessRuleProtection($true, $false)
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        $rule = New-Object System.Security.AccessControl.FileSystemAccessRule($identity, "FullControl", "Allow")
        $acl.SetAccessRule($rule)
        Set-Acl -LiteralPath $envPath -AclObject $acl
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($passwordPointer)
        $plainPassword = $null
    }
}
else {
    $existingEnv = [IO.File]::ReadAllText($envPath)
    if ($existingEnv -match 'AUTOYOU_SERVER_PASSWORD=replace-with-a-long-unique-password') {
        throw "Replace the password placeholder in .env.docker before continuing."
    }
}

$composeFiles = @("-f", "docker-compose.yml")
if ($GpuProfile -eq "host") {
    $composeFiles += @("-f", "docker-compose.embedded-host.yml")
}
else {
    $composeFiles += @("-f", "docker-compose.embedded.yml")
    if ($GpuProfile -eq "nvidia") {
        $composeFiles += @("-f", "docker-compose.embedded-nvidia.yml")
    }
}
$composeFiles += @("-f", "docker-compose.embedded-local.yml")

Push-Location $bundleRoot
try {
    docker image load --input $archivePath --platform $platform
    if ($LASTEXITCODE -ne 0) { throw "Docker could not load the $platform image archive." }

    docker compose --project-name autoyou-server --env-file $envPath @composeFiles up --no-build -d
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose could not start AutoYou." }

    Write-Host "Waiting for AutoYou and first-run model setup at http://127.0.0.1:28001/ ..."
    $deadline = [DateTime]::UtcNow.AddHours(6)
    $ready = $false
    while ([DateTime]::UtcNow -lt $deadline) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:28001/" -TimeoutSec 5
            if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 500) {
                $ready = $true
                break
            }
        }
        catch { }
        Start-Sleep -Seconds 5
    }
    if (-not $ready) {
        throw "AutoYou did not answer within six hours. Check 'docker compose logs' in $bundleRoot."
    }
    Write-Host "AutoYou is running at http://127.0.0.1:28001/login"
    Write-Host "Review the displayed Terms and unlock the server in your browser."
}
finally {
    Pop-Location
}
