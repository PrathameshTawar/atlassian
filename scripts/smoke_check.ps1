$ErrorActionPreference = "Stop"

Write-Host "Running Release Gate pytest suite..."
Push-Location "$PSScriptRoot\..\backend"
try {
    python -m pytest -v
}
finally {
    Pop-Location
}
