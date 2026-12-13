$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command py -ErrorAction SilentlyContinue }
if (-not $py) {
    Write-Error "Python 3.11+ is required. Install via winget install Python.Python.3.12"
    exit 1
}

& $py.Source -m tooling bootstrap @args
