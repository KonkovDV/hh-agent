param(
    [switch]$SeedDemo,
    [switch]$NoBrowser,
    [switch]$ConnectAgents,
    [ValidateRange(1, 65535)][int]$Port = 8787,
    [switch]$CheckOnly,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$DoctorArgs
)
$ErrorActionPreference = "Stop"
$launcher = Join-Path $PSScriptRoot "scripts\launch.py"
$arguments = @("-X", "utf8", "-B", $launcher, "--port", "$Port")
if ($SeedDemo) { $arguments += "--demo" }
if ($ConnectAgents) { $arguments += "--connect-agents" }
if ($CheckOnly) {
    $arguments += "--check"
    $arguments += $DoctorArgs
} elseif ($DoctorArgs) {
    throw "Unknown option. Use -SeedDemo, -NoBrowser or -Port."
} elseif (-not $NoBrowser) {
    $arguments += "--open-browser"
}

$venv = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venv -PathType Leaf) {
    & $venv @arguments
} elseif (Get-Command py.exe -ErrorAction SilentlyContinue) {
    & py.exe -3 @arguments
} elseif (Get-Command python.exe -ErrorAction SilentlyContinue) {
    & python.exe @arguments
} else {
    throw "Install Python 3.12 or later and restart this script."
}
exit $LASTEXITCODE
