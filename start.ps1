# One-click local launcher for hh-agent v1.0.0 (Web Control Center + MCP).
# PowerShell: .\start.ps1  (optional: -SeedDemo, -NoBrowser)
# Explorer: double-click start.bat
param(
    [switch]$SeedDemo,
    [switch]$NoBrowser,
    [int]$Port = 8787
)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host "Creating .venv (Python 3.12+)..."
    python -m venv .venv
    & $venvPython -m pip install -e . --no-deps
}

& $venvPython -m hh_agent init
$policyPath = "config/config.local.toml"
$profilePath = "data/private/candidate_profile.json"
$dbPath = "outputs/hh_agent.db"

if ($SeedDemo -and -not (Test-Path -LiteralPath $dbPath)) {
    Write-Host "Seeding local demo database..."
    & $venvPython -m hh_agent demo --policy $policyPath --profile $profilePath --db $dbPath --review-dir outputs/review_queue
}

& $venvPython -m hh_agent doctor --policy $policyPath --profile $profilePath --db $dbPath

$serveArgs = @("-m", "hh_agent", "serve", "--host", "127.0.0.1", "--port", "$Port", "--policy", $policyPath, "--profile", $profilePath, "--db", $dbPath, "--with-mcp")
if (-not $NoBrowser) {
    $serveArgs += "--open-browser"
}
Write-Host "Starting hh-agent Control Center at http://127.0.0.1:$Port/ (MCP: /mcp)"
& $venvPython @serveArgs
exit $LASTEXITCODE
