param(
    [string]$Python = $env:CHEMCLAW_RUNTIME_PYTHON,
    [string]$Archive
)

$ErrorActionPreference = 'Stop'
$archivePath = if ($Archive) { (Resolve-Path -LiteralPath $Archive).Path }
if (-not $archivePath -and -not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'baseline\frozen_v041b.json'))) {
    throw 'Supply the accepted Agent Runtime ZIP using -Archive.'
}
$previousPythonPath = $env:PYTHONPATH
Push-Location $PSScriptRoot
try {
    $environmentPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $environmentPython -PathType Leaf)) {
        if ($Python) {
            & $Python -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))"
            if ($LASTEXITCODE -ne 0) { throw 'The supplied interpreter must be Python 3.12.' }
            & $Python -m venv .venv
        } else {
            $command = Get-Command python -ErrorAction SilentlyContinue
            if ($command) {
                & $command.Source -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))"
            }
            if ($command -and $LASTEXITCODE -eq 0) {
                & $command.Source -m venv .venv
            } else {
                & py -3.12 -m venv .venv
            }
        }
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 is required. Use -Python with its executable path.' }
    }
    if ($archivePath) {
        & $environmentPython -B -X utf8 tools/hydrate_release.py $archivePath
        if ($LASTEXITCODE -ne 0) { throw 'Frozen runtime asset verification failed.' }
    }
    & $environmentPython -m pip install -r requirements-agent.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    $env:PYTHONPATH = "$PSScriptRoot\source;$PSScriptRoot;$env:PYTHONPATH"
    & $environmentPython -B -X utf8 -m chemclaw_agent doctor
    if ($LASTEXITCODE -ne 0) { throw 'One or more runtime checks failed.' }
} finally {
    $env:PYTHONPATH = $previousPythonPath
    Pop-Location
}
