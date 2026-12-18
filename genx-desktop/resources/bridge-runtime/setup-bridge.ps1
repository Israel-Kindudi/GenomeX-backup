param(
  [string]$VenvPath = (Join-Path (Get-Location) '.venv'),
  [string]$RequirementsPath = (Join-Path $PSScriptRoot '..\requirements-bridge.txt')
)

$ErrorActionPreference = 'Stop'

python -m venv $VenvPath
if ($LASTEXITCODE -ne 0) {
  throw 'Could not create the bridge Python environment. Install Python 3.14 and try again.'
}

$pythonPath = Join-Path $VenvPath 'Scripts\python.exe'
& $pythonPath -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) {
  throw 'Could not upgrade pip.'
}

& $pythonPath -m pip install -r $RequirementsPath
if ($LASTEXITCODE -ne 0) {
  throw 'Could not install the MT5 bridge Python dependencies.'
}

Write-Host "Bridge Python dependencies installed in $VenvPath."
