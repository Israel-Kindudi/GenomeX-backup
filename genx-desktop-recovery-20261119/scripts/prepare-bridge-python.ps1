$ErrorActionPreference = 'Stop'

$pythonVersion = '3.14.10'
$pythonArchiveName = "python-$pythonVersion-embed-amd64.zip"
$pythonArchiveUrl = "https://www.python.org/ftp/python/$pythonVersion/$pythonArchiveName"
$pythonArchiveSha256 = '90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159'
$projectRoot = Split-Path -Parent $PSScriptRoot
$requirementsPath = Join-Path $projectRoot 'bridge-runtime\requirements-bridge.txt'
$outputPath = Join-Path $projectRoot "build\bridge-python-$pythonVersion-win_amd64"
$launcher = Get-Command -Name 'py.exe' -ErrorAction SilentlyContinue

if (-not $launcher -or -not $launcher.Source) {
  throw 'Building the bundled MT5 runtime requires the Windows Python launcher and Python 3.14 on the build machine.'
}
if (-not (Test-Path -LiteralPath $requirementsPath -PathType Leaf)) {
  throw "Bridge requirements file is missing: $requirementsPath"
}

$buildPython = & $launcher.Source '-3.14' -c 'import sys; print(sys.executable)'
if ($LASTEXITCODE -ne 0 -or -not $buildPython) {
  throw 'Building the bundled MT5 runtime requires Python 3.14 on the build machine. Install it, then rerun the build.'
}
$buildPython = [string]($buildPython | Select-Object -Last 1)

$workRoot = Join-Path ([System.IO.Path]::GetTempPath()) "genx-bridge-python-$([guid]::NewGuid().ToString('N'))"
$archivePath = Join-Path $workRoot $pythonArchiveName
$stagePath = Join-Path $workRoot "python-$pythonVersion"
$runtimePath = Join-Path $stagePath 'python'
$sitePackagesPath = Join-Path $runtimePath 'Lib\site-packages'

try {
  New-Item -ItemType Directory -Path $runtimePath -Force | Out-Null
  Invoke-WebRequest -Uri $pythonArchiveUrl -OutFile $archivePath

  $actualHash = (Get-FileHash -LiteralPath $archivePath -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($actualHash -ne $pythonArchiveSha256) {
    throw "Official CPython archive hash mismatch. Expected $pythonArchiveSha256, received $actualHash."
  }

  Expand-Archive -LiteralPath $archivePath -DestinationPath $runtimePath
  $pthPath = Join-Path $runtimePath 'python314._pth'
  if (-not (Test-Path -LiteralPath $pthPath -PathType Leaf)) {
    throw 'The downloaded CPython archive is missing python314._pth.'
  }
  @(
    'python314.zip'
    '.'
    'Lib\site-packages'
    'import site'
  ) | Set-Content -LiteralPath $pthPath -Encoding ASCII

  New-Item -ItemType Directory -Path $sitePackagesPath -Force | Out-Null
  & $buildPython -m pip install `
    --disable-pip-version-check `
    --only-binary=:all: `
    --platform win_amd64 `
    --python-version 3.14 `
    --implementation cp `
    --abi cp314 `
    --target $sitePackagesPath `
    -r $requirementsPath
  if ($LASTEXITCODE -ne 0) {
    throw "Could not stage bridge wheels for the bundled Python runtime using '$buildPython'."
  }

  $bundledPython = Join-Path $runtimePath 'python.exe'
  $verification = & $bundledPython -c "import json, struct, sys, MetaTrader5, websockets; print(json.dumps({'version': sys.version.split()[0], 'bits': struct.calcsize('P') * 8, 'metatrader5': MetaTrader5.__version__, 'websockets': websockets.__version__}))"
  if ($LASTEXITCODE -ne 0) {
    throw 'The staged CPython runtime could not import all required bridge packages.'
  }
  $runtimeInfo = ($verification | Select-Object -Last 1) | ConvertFrom-Json
  if ($runtimeInfo.version -ne $pythonVersion -or $runtimeInfo.bits -ne 64) {
    throw "Unexpected bundled runtime: Python $($runtimeInfo.version), $($runtimeInfo.bits)-bit."
  }

  New-Item -ItemType Directory -Path (Split-Path -Parent $outputPath) -Force | Out-Null
  if (Test-Path -LiteralPath $outputPath) {
    $backupPath = "$outputPath.previous-$(Get-Date -Format 'yyyyMMddHHmmssfff')"
    Move-Item -LiteralPath $outputPath -Destination $backupPath
    Write-Host "Preserved previous bundled runtime at $backupPath."
  }
  Move-Item -LiteralPath $runtimePath -Destination $outputPath
  Write-Host "Bundled CPython $($runtimeInfo.version) with MetaTrader5 $($runtimeInfo.metatrader5) and websockets $($runtimeInfo.websockets) at $outputPath."
} finally {
  if (Test-Path -LiteralPath $workRoot) {
    Remove-Item -LiteralPath $workRoot -Recurse -Force
  }
}
