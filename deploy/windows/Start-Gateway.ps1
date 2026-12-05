# Environment is supplied by the caller/task identity. No secrets in arguments.
[CmdletBinding()]
param(
    [string]$RepoRoot = (Join-Path $PSScriptRoot '..\..'),
    [string]$PythonPath = '',
    [switch]$Once,
    [switch]$OwnerConfirmedLive
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path
$entrypoint = Join-Path $RepoRoot 'mt5-gateway\run_gateway.py'
if (-not (Test-Path -LiteralPath $entrypoint -PathType Leaf)) {
    throw 'Gateway entrypoint not found. Supply -RepoRoot for a complete checkout.'
}
if (-not $PythonPath) {
    $PythonPath = Join-Path $RepoRoot '.venv-gateway\Scripts\python.exe'
}
if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw 'Python not found. Create .venv-gateway or supply an absolute -PythonPath.'
}
$PythonPath = (Resolve-Path -LiteralPath $PythonPath).Path

# Pin defaults before Python can load a root/backend .env. Blank DRY_RUN values
# are unsafe in some parsers, so normalize them to the explicit safe value.
if ([string]::IsNullOrWhiteSpace($env:GOLDQUANT_LIVE)) {
    Remove-Item Env:GOLDQUANT_LIVE -ErrorAction SilentlyContinue
}
if ([string]::IsNullOrWhiteSpace($env:GOLDQUANT_MASTER_LIVE_ENABLED)) {
    $env:GOLDQUANT_MASTER_LIVE_ENABLED = '0'
}
if ([string]::IsNullOrWhiteSpace($env:GOLDQUANT_DRY_RUN)) {
    $env:GOLDQUANT_DRY_RUN = '1'
}

# Any attempted safety override must be deliberate and complete.
$liveAttempt = (($env:GOLDQUANT_LIVE -and $env:GOLDQUANT_LIVE -ne '0') -or
    $env:GOLDQUANT_MASTER_LIVE_ENABLED -ne '0' -or
    $env:GOLDQUANT_DRY_RUN -ne '1')
if ($liveAttempt) {
    if ($env:GOLDQUANT_LIVE -ne '1' -or
        $env:GOLDQUANT_MASTER_LIVE_ENABLED -ne '1' -or
        $env:GOLDQUANT_DRY_RUN -ne '0') {
        throw 'Live attempt refused: require LIVE=1, MASTER_LIVE_ENABLED=1, DRY_RUN=0 exactly.'
    }
    if (-not $OwnerConfirmedLive) {
        throw 'Live attempt refused: obtain owner approval, then pass -OwnerConfirmedLive.'
    }
} else {
    # Explicit process-only 0 also prevents Python dotenv loading LIVE=1 later.
    $env:GOLDQUANT_LIVE = '0'
}

if ($liveAttempt) {
    & $PythonPath -c 'import MetaTrader5, pandas, numpy'
    if ($LASTEXITCODE -ne 0) { throw 'Live dependencies unavailable; refusing stub fallback.' }
    foreach ($name in @('GOLDQUANT_MT5_SERVER', 'GOLDQUANT_MT5_LOGIN',
                        'GOLDQUANT_MT5_PASSWORD', 'GOLDQUANT_MT5_TERMINAL_PATH')) {
        if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name, 'Process'))) {
            throw "Required live environment variable missing: $name"
        }
    }
    if (-not (Test-Path -LiteralPath $env:GOLDQUANT_MT5_TERMINAL_PATH -PathType Leaf)) {
        throw 'MT5 terminal executable not found.'
    }
}

$gatewayArgs = @($entrypoint)
if ($Once) { $gatewayArgs += '--once' }
Push-Location -LiteralPath $RepoRoot
try {
    Write-Host 'Starting gateway. Verify mode, terminal connection and account in its output.'
    & $PythonPath @gatewayArgs
    $gatewayExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $gatewayExitCode
