# One-click hardened Docker launcher for hh-agent v1.1.0 (Career OS Web UI + co-hosted MCP).
# PowerShell: .\start-docker.ps1
# Optional: .\start-docker.ps1 -WithTelegram
param(
    [switch]$WithTelegram,
    [switch]$NoBuild
)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$envPath = Join-Path $PSScriptRoot ".env"
$envExample = Join-Path $PSScriptRoot ".env.example"
if (-not (Test-Path -LiteralPath $envPath)) {
    Copy-Item -LiteralPath $envExample -Destination $envPath
    Write-Host "Created local .env from .env.example (gitignored)."
}

# Generate HH_AGENT_MCP_TOKEN if missing or empty (never printed to stdout).
$lines = Get-Content -LiteralPath $envPath -Encoding UTF8
$hasNonEmptyToken = $false
$updatedLines = New-Object System.Collections.Generic.List[string]
foreach ($line in $lines) {
    if ($line -match '^\s*HH_AGENT_MCP_TOKEN\s*=\s*(.*)$') {
        $val = $Matches[1].Trim()
        if ($val.Length -gt 0) {
            $hasNonEmptyToken = $true
            $updatedLines.Add($line)
        }
    } else {
        $updatedLines.Add($line)
    }
}
if (-not $hasNonEmptyToken) {
    $bytes = New-Object byte[] 16
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $generated = ([System.BitConverter]::ToString($bytes) -replace "-", "").ToLowerInvariant()
    $updatedLines.Add("HH_AGENT_MCP_TOKEN=$generated")
    [System.IO.File]::WriteAllLines($envPath, $updatedLines, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "Generated random HH_AGENT_MCP_TOKEN and saved it in .env (value not printed)."
}

$composeArgs = @("compose", "-f", "deploy/docker-compose.yml")
if ($WithTelegram) {
    $composeArgs += @("--profile", "telegram")
}
$composeArgs += @("up", "-d", "--wait")
if (-not $NoBuild) {
    $composeArgs += "--build"
}
$composeArgs += "hh-agent-web"
if ($WithTelegram) {
    $composeArgs += "hh-agent-bot"
}

Write-Host "Starting hh-agent Career OS in Docker..."
& docker @composeArgs
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$health = Invoke-RestMethod -Uri "http://127.0.0.1:8787/health" -TimeoutSec 10
Write-Host ""
Write-Host "hh-agent Docker stack is UP and HEALTHY:"
Write-Host "  Control Center UI : http://127.0.0.1:8787/"
Write-Host "  Co-hosted MCP     : http://127.0.0.1:8787/mcp (Authorization: Bearer <HH_AGENT_MCP_TOKEN from .env>)"
Write-Host "  A2A Agent Card    : http://127.0.0.1:8787/.well-known/agent.json"
Write-Host "  Health            : version=$($health.version) mcp=$($health.mcp_enabled) auth_required=$($health.auth_required)"
Write-Host "  Token location    : .env -> HH_AGENT_MCP_TOKEN (copy into browser unlock bar once)"
exit 0
