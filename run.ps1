# Start VOIDRUSH Video Maker and open it in the browser (Windows).
Set-Location $PSScriptRoot
$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "Not set up yet. Run .\setup.ps1 (or double-click setup.bat) first." -ForegroundColor Red
    exit 1
}
& $venvPy -m app
