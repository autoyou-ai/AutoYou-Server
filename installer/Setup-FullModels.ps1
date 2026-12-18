[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$AppRoot
)

$ErrorActionPreference = "Stop"
$resolvedAppRoot = (Resolve-Path -LiteralPath $AppRoot).Path
$backend = Join-Path $resolvedAppRoot "Backend\AutoYou.exe"
if (-not (Test-Path -LiteralPath $backend -PathType Leaf)) {
    throw "Packaged backend was not found: $backend"
}

$localAppData = $env:LOCALAPPDATA
if ([string]::IsNullOrWhiteSpace($localAppData)) {
    $localAppData = Join-Path $env:USERPROFILE "AppData\Local"
}
function Get-UserSetting([string]$Name) {
    $value = [Environment]::GetEnvironmentVariable($Name, "Process")
    if ([string]::IsNullOrWhiteSpace($value)) {
        $value = [Environment]::GetEnvironmentVariable($Name, "User")
    }
    if ([string]::IsNullOrWhiteSpace($value)) {
        return $null
    }
    return [Environment]::ExpandEnvironmentVariables($value)
}

$modelRoot = Get-UserSetting "AUTOYOU_MODEL_DATA_DIR"
if ([string]::IsNullOrWhiteSpace($modelRoot)) {
    $modelRoot = Join-Path $localAppData "AutoYou\models"
}
$env:AUTOYOU_MODEL_DATA_DIR = $modelRoot
$ollamaModels = Get-UserSetting "OLLAMA_MODELS"
if (-not [string]::IsNullOrWhiteSpace($ollamaModels)) {
    $env:OLLAMA_MODELS = $ollamaModels
}
$ttsModels = Get-UserSetting "AUTOYOU_TTS_MODEL_DIR"
if ([string]::IsNullOrWhiteSpace($ttsModels)) {
    $ttsModels = Join-Path $modelRoot "tts"
}
$env:AUTOYOU_TTS_MODEL_DIR = $ttsModels
$ollamaModel = Get-UserSetting "OLLAMA_MODEL"
if (-not [string]::IsNullOrWhiteSpace($ollamaModel)) {
    $env:OLLAMA_MODEL = $ollamaModel
}

$logPath = Join-Path $localAppData "AutoYou\setup\model-preload.log"
$logDirectory = Split-Path -Parent $logPath
New-Item -ItemType Directory -Force -Path $logDirectory | Out-Null
Remove-Item -LiteralPath $logPath -Force -ErrorAction SilentlyContinue
$env:AUTOYOU_MODEL_SETUP_LOG = $logPath

Write-Host "AutoYou full local model setup"
Write-Host "Model files: $modelRoot"
Write-Host "Expected download: up to about 50 GB depending on the selected model. Internet connection required"
Write-Host "The setup can be retried later from the AutoYou Start menu folder."
Write-Host ""

$process = Start-Process -FilePath $backend -ArgumentList "--preload-models" -WorkingDirectory $resolvedAppRoot -WindowStyle Hidden -PassThru
$lastLength = 0
while ($true) {
    if (Test-Path -LiteralPath $logPath -PathType Leaf) {
        $content = [System.IO.File]::ReadAllText($logPath)
        if ($content.Length -gt $lastLength) {
            $newText = $content.Substring($lastLength)
            [Console]::Write($newText)
            $lastLength = $content.Length
        }
    }
    $process.Refresh()
    if ($process.HasExited) {
        break
    }
    Start-Sleep -Seconds 1
}

if (Test-Path -LiteralPath $logPath -PathType Leaf) {
    $content = [System.IO.File]::ReadAllText($logPath)
    if ($content.Length -gt $lastLength) {
        [Console]::Write($content.Substring($lastLength))
    }
}

if ($process.ExitCode -ne 0) {
    Write-Host ""
    Write-Host "Model setup stopped with exit code $($process.ExitCode). AutoYou is installed."
    Write-Host "Fix the reported issue, then run Download or repair local AI models from the Start menu."
    Write-Host "Setup log: $logPath"
    exit $process.ExitCode
}

Write-Host ""
Write-Host "All local AI models are ready."
exit 0
