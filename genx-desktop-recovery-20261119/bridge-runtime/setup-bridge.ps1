param(
  [string]$BasePythonPath = 'python',
  [string]$BundledPythonPath = '',
  [string]$VenvPath = (Join-Path (Get-Location) '.venv'),
  [string]$RequirementsPath = (Join-Path $PSScriptRoot '..\requirements-bridge.txt')
)

$ErrorActionPreference = 'Stop'
$minimumPythonMinor = 10
$maximumPythonMinor = 14

function Get-PythonRuntimeInfo {
  param([string]$Executable)

  $previousErrorActionPreference = $ErrorActionPreference
  $ErrorActionPreference = 'Continue'
  try {
    $output = & $Executable -c "import json, struct, sys; print(json.dumps({'executable': sys.executable, 'major': sys.version_info.major, 'minor': sys.version_info.minor, 'version': sys.version.split()[0], 'bits': struct.calcsize('P') * 8}))" 2>$null
    if ($LASTEXITCODE -ne 0) {
      return $null
    }
    return ($output | Select-Object -Last 1) | ConvertFrom-Json
  } catch {
    return $null
  } finally {
    $ErrorActionPreference = $previousErrorActionPreference
  }
}

function Test-SupportedPython {
  param($Runtime)

  return $null -ne $Runtime -and
    $Runtime.major -eq 3 -and
    $Runtime.minor -ge $minimumPythonMinor -and
    $Runtime.minor -le $maximumPythonMinor -and
    $Runtime.bits -eq 64
}

if ($BundledPythonPath) {
  if (-not (Test-Path -LiteralPath $BundledPythonPath -PathType Leaf)) {
    throw "The bundled bridge Python runtime is missing: $BundledPythonPath"
  }

  $bundledRuntime = Get-PythonRuntimeInfo -Executable $BundledPythonPath
  if (-not (Test-SupportedPython -Runtime $bundledRuntime) -or $bundledRuntime.minor -ne 14) {
    throw "The bundled bridge runtime must be 64-bit Python 3.14: $BundledPythonPath"
  }

  & $BundledPythonPath -c "import sys, MetaTrader5, websockets; print(sys.executable, sys.version.split()[0], MetaTrader5.__version__, websockets.__version__)"
  if ($LASTEXITCODE -ne 0) {
    throw "Bundled bridge dependencies failed verification using '$BundledPythonPath'."
  }

  Write-Host "Bundled Python bridge runtime and dependencies verified."
  return
}

$pythonPath = Join-Path $VenvPath 'Scripts\python.exe'
$selectedRuntime = $null

if (Test-Path -LiteralPath $pythonPath -PathType Leaf) {
  $existingRuntime = Get-PythonRuntimeInfo -Executable $pythonPath
  if (Test-SupportedPython -Runtime $existingRuntime) {
    $selectedRuntime = $existingRuntime
  } else {
    $backupPath = "$VenvPath.unsupported-$(Get-Date -Format 'yyyyMMddHHmmssfff')"
    Move-Item -LiteralPath $VenvPath -Destination $backupPath
    Write-Host "Preserved incompatible bridge Python environment at $backupPath."
  }
}

if (-not $selectedRuntime) {
  $pythonCandidates = @()
  $usesDefaultPython = $BasePythonPath -eq 'python'

  if ($usesDefaultPython) {
    $pythonCommand = Get-Command -Name 'python' -ErrorAction SilentlyContinue
    if ($pythonCommand -and $pythonCommand.Source) {
      $pythonCandidates += $pythonCommand.Source
    }

    $launcher = Get-Command -Name 'py' -ErrorAction SilentlyContinue
    if ($launcher -and $launcher.Source) {
      for ($minor = $maximumPythonMinor; $minor -ge $minimumPythonMinor; $minor--) {
        $previousErrorActionPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
          $resolvedPath = & $launcher.Source "-3.$minor" -c "import sys; print(sys.executable)" 2>$null
          $launcherExitCode = $LASTEXITCODE
        } finally {
          $ErrorActionPreference = $previousErrorActionPreference
        }
        if ($launcherExitCode -eq 0 -and $resolvedPath) {
          $pythonCandidates += [string]($resolvedPath | Select-Object -Last 1)
        }
      }
    }
  } else {
    $pythonCandidates += $BasePythonPath
  }

  $supportedRuntimes = @()
  foreach ($candidate in ($pythonCandidates | Select-Object -Unique)) {
    $runtime = Get-PythonRuntimeInfo -Executable $candidate
    if (Test-SupportedPython -Runtime $runtime) {
      $supportedRuntimes += $runtime
    }
  }

  $selectedRuntime = $supportedRuntimes |
    Sort-Object -Property minor -Descending |
    Select-Object -First 1

  if (-not $selectedRuntime) {
    $requestedPython = if ($usesDefaultPython) { 'Python 3.10 through 3.14, 64-bit' } else { $BasePythonPath }
    throw "No compatible bridge Python runtime found. MetaTrader5==5.0.6180 requires a 64-bit Python 3.10-3.14 wheel; Python 3.15 is not supported. Install a supported Python runtime or set GENX_PYTHON to its executable. Requested: $requestedPython."
  }

  Write-Host "Using Python $($selectedRuntime.version) ($($selectedRuntime.bits)-bit) from $($selectedRuntime.executable)."
  & $selectedRuntime.executable -m venv $VenvPath
  if ($LASTEXITCODE -ne 0) {
    throw "Could not create the bridge Python environment with '$($selectedRuntime.executable)'."
  }

  $pythonPath = Join-Path $VenvPath 'Scripts\python.exe'
  if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
    throw "The bridge Python environment was not created: $pythonPath"
  }
}

$venvRuntime = Get-PythonRuntimeInfo -Executable $pythonPath
if (-not (Test-SupportedPython -Runtime $venvRuntime)) {
  throw "The bridge virtual environment has an unsupported Python runtime: $pythonPath"
}

& $pythonPath -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) {
  throw 'Could not upgrade pip.'
}

& $pythonPath -m pip install -r $RequirementsPath
if ($LASTEXITCODE -ne 0) {
  throw "Could not install bridge dependencies using Python $($venvRuntime.version). Check network access and the Python runtime."
}

& $pythonPath -c "import sys, MetaTrader5, websockets; print(sys.executable, sys.version.split()[0], MetaTrader5.__version__, websockets.__version__)"
if ($LASTEXITCODE -ne 0) {
  throw "Bridge dependency verification failed using '$pythonPath'. See the import error above."
}

Write-Host "Bridge Python dependencies installed and verified in $VenvPath."
