$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

foreach ($name in @('python', 'py')) {
    $py = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue
    if (-not $py) { continue }
    try {
        & $py.Source -c "import sys; sys.exit(sys.version_info < (3, 11))"
    } catch {
        continue
    }
    if ($LASTEXITCODE -eq 0) {
        & $py.Source -m tooling bootstrap @args
        exit $LASTEXITCODE
    }
}

Write-Error "Python 3.11+ is required. Install via winget install Python.Python.3.12"
exit 1
