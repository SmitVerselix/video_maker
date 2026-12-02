# VOIDRUSH Video Maker setup for Windows (PowerShell).
# Creates .venv, installs Python packages (FFmpeg + Hindi text shaping come via pip),
# creates .env, and runs the health check.
# If scripts are blocked, double-click setup.bat instead (it bypasses the policy for this run only).

Set-Location $PSScriptRoot

function Fail($msg) { Write-Host $msg -ForegroundColor Red; exit 1 }

$py = $null
foreach ($cand in @("py -3.13", "py -3.12", "py -3.11", "python", "python3")) {
    $parts = $cand.Split(" ")
    $exe = $parts[0]
    $pre = @($parts | Select-Object -Skip 1)
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    & $exe @pre -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" *> $null
    if ($LASTEXITCODE -eq 0) { $py = @($exe) + $pre; break }
}
if (-not $py) {
    Fail "Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH') or run: winget install Python.Python.3.12"
}
$pyExe = $py[0]
$pyArgs = @($py | Select-Object -Skip 1)
Write-Host "==> Using $(& $pyExe @pyArgs --version)"

$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "==> Creating virtual environment (.venv)"
    & $pyExe @pyArgs -m venv .venv
    if ($LASTEXITCODE -ne 0) { Fail "Could not create the virtual environment." }
}

Write-Host "==> Installing Python packages (first run takes a minute)"
& $venvPy -m pip install --upgrade pip --quiet
if ($LASTEXITCODE -ne 0) { Fail "pip upgrade failed." }
& $venvPy -m pip install -r requirements.txt --quiet
if ($LASTEXITCODE -ne 0) { Fail "Package install failed." }

Write-Host "==> Configuring .env"
& $venvPy -m app.setup_keys
if ($LASTEXITCODE -ne 0) { Fail "Could not create .env." }

Write-Host "==> Health check"
& $venvPy -m app.doctor
if ($LASTEXITCODE -ne 0) { Fail "Health check failed (see above)." }

Write-Host ""
Write-Host "Setup complete. Start the app with:  .\run.ps1   (or double-click run.bat)" -ForegroundColor Green
