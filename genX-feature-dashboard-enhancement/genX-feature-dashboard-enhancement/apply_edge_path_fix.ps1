# apply_edge_path_fix_v2.ps1
$ErrorActionPreference = "Stop"

$ProjectRoot    = "C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement"
$LiveTradingDir = Join-Path $ProjectRoot "live_trading"
$FeatureDir     = Join-Path $ProjectRoot "feature"
$EngineFile     = Join-Path $LiveTradingDir "live_trading_ml_gate_v2.py"
$LauncherFile   = Join-Path $FeatureDir "run_live_gate.py"

$Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$BackupDir = Join-Path $ProjectRoot "_backups_$Timestamp"

function Write-Section($t) {
    Write-Host ""
    Write-Host ("=" * 78) -ForegroundColor Cyan
    Write-Host "  $t" -ForegroundColor Cyan
    Write-Host ("=" * 78) -ForegroundColor Cyan
}
function Write-OK($t)   { Write-Host "  [OK] $t" -ForegroundColor Green }
function Write-Warn($t) { Write-Host "  [!!] $t" -ForegroundColor Yellow }
function Write-Err($t)  { Write-Host "  [XX] $t" -ForegroundColor Red }
function Write-Info($t) { Write-Host "       $t" -ForegroundColor Gray }

Write-Section "STEP 0 - Sanity"
if (-not (Test-Path $EngineFile))   { Write-Err "Engine missing";   exit 1 }
if (-not (Test-Path $LauncherFile)) { Write-Err "Launcher missing"; exit 1 }
Write-OK "Both files exist"

Write-Section "STEP 1 - Backups"
New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
Copy-Item $EngineFile   (Join-Path $BackupDir "live_trading_ml_gate_v2.py.bak") -Force
Copy-Item $LauncherFile (Join-Path $BackupDir "run_live_gate.py.bak") -Force
Write-OK "Backups: $BackupDir"

Write-Section "STEP 2 - Patch engine"

$engine = Get-Content $EngineFile -Raw
$original = $engine

# 2.1 - Add `from pathlib import Path`
if ($engine -notmatch "(?m)^\s*from pathlib import Path") {
    $engine = $engine -replace "(?m)(from typing import [^\r\n]+)", "`$1`r`nfrom pathlib import Path"
    Write-OK "Added: from pathlib import Path"
} else {
    Write-Info "pathlib already imported"
}

# 2.2 - Change edge_rotation_path signature
$pattern = 'edge_rotation_path:\s*str\s*=\s*"optimized_strategies/matrix_rotation\.json"'
if ($engine -match $pattern) {
    $engine = $engine -replace $pattern, 'edge_rotation_path: Optional[str] = None'
    Write-OK "Changed edge_rotation_path signature"
} elseif ($engine -match 'edge_rotation_path:\s*Optional\[str\]\s*=\s*None') {
    Write-Info "edge_rotation_path already Optional"
}

# 2.3 - Add edge_matrix_dir parameter — FIXED: parentheses around replacement
if ($engine -notmatch 'edge_matrix_dir:\s*Optional\[str\]') {
    $replacement = '$1' + "`r`n                 edge_matrix_dir: Optional[str] = None,"
    $engine = $engine -replace '(edge_rotation_path:\s*Optional\[str\]\s*=\s*None,?)', $replacement
    if ($engine -match 'edge_matrix_dir:\s*Optional\[str\]') {
        Write-OK "Added edge_matrix_dir parameter"
    }
} else {
    Write-Info "edge_matrix_dir already present"
}

# 2.4 - Insert path resolution block AFTER max_size_multiplier assignment
if ($engine -notmatch "# ---- Resolve edge matrix paths absolutely ----") {
    $block = "`r`n        # ---- Resolve edge matrix paths absolutely ----`r`n" +
             "        _engine_dir = Path(__file__).resolve().parent`r`n" +
             "        _project_root = _engine_dir.parent`r`n" +
             "        _matrix_default = _project_root / `"optimized_strategies`"`r`n" +
             "`r`n" +
             "        if edge_rotation_path is None:`r`n" +
             "            _cand = _matrix_default / `"matrix_rotation.json`"`r`n" +
             "            edge_rotation_path = str(_cand) if _cand.exists() else `"optimized_strategies/matrix_rotation.json`"`r`n" +
             "`r`n" +
             "        if edge_matrix_dir is None:`r`n" +
             "            edge_matrix_dir = str(_matrix_default) if _matrix_default.exists() else `"optimized_strategies`"`r`n" +
             "`r`n" +
             "        print(f`"[ENGINE] Edge matrix dir resolved: {edge_matrix_dir}`")`r`n" +
             "        print(f`"[ENGINE] Edge rotation resolved:  {edge_rotation_path}`")`r`n"
    
    $engine = $engine -replace '(self\.max_size_multiplier\s*=\s*max_size_multiplier)', ($matches[1] + $block)
    if ($engine -match "# ---- Resolve edge matrix paths absolutely ----") {
        Write-OK "Inserted path resolution block"
    } else {
        Write-Warn "Could not insert path resolution block"
    }
} else {
    Write-Info "Path resolution already present"
}

# 2.5 - Change matrix_dir to use edge_matrix_dir
if ($engine -match 'matrix_dir="optimized_strategies"') {
    $engine = $engine -replace 'matrix_dir="optimized_strategies"', 'matrix_dir=edge_matrix_dir'
    Write-OK "Router now uses edge_matrix_dir"
} else {
    Write-Info "Router matrix_dir already patched"
}

# Write engine
if ($engine -ne $original) {
    Set-Content -Path $EngineFile -Value $engine -Encoding UTF8
    Write-OK "Engine file written"
} else {
    Write-Warn "Engine unchanged"
}

Write-Section "STEP 3 - Patch launcher"

$launcher = Get-Content $LauncherFile -Raw
$originalL = $launcher

# Add enable_edge_router to engine_kwargs
if ($launcher -notmatch '"enable_edge_router":\s*merged\.get') {
    $engine_kwargs_pattern = '("max_size_multiplier":\s*merged\.get\("max_size_multiplier",\s*1\.5\),)'
    if ($launcher -match $engine_kwargs_pattern) {
        $replacement = '$1' + "`r`n        `"enable_edge_router`": merged.get(`"enable_edge_router`", True),"
        $launcher = $launcher -replace $engine_kwargs_pattern, $replacement
        Write-OK "Added enable_edge_router to engine_kwargs"
    }
} else {
    Write-Info "enable_edge_router already present"
}

# Add conditional forwarding
if ($launcher -notmatch 'Forward optional edge path overrides') {
    $forwardBlock = "`r`n    # Forward optional edge path overrides from config`r`n" +
                    "    if merged.get(`"edge_rotation_path`"):`r`n" +
                    "        engine_kwargs[`"edge_rotation_path`"] = merged[`"edge_rotation_path`"]`r`n" +
                    "    if merged.get(`"edge_matrix_dir`"):`r`n" +
                    "        engine_kwargs[`"edge_matrix_dir`"] = merged[`"edge_matrix_dir`"]`r`n"
    
    $launcher = $launcher -replace '(engine_kwargs\s*=\s*\{[^}]+\})', ($matches[1] + $forwardBlock)
    if ($launcher -match 'Forward optional edge path overrides') {
        Write-OK "Added config forwarding block"
    }
} else {
    Write-Info "Forwarding already present"
}

if ($launcher -ne $originalL) {
    Set-Content -Path $LauncherFile -Value $launcher -Encoding UTF8
    Write-OK "Launcher file written"
} else {
    Write-Warn "Launcher unchanged"
}

Write-Section "STEP 4 - Clear pycache"
$cacheDirs = Get-ChildItem -Path $ProjectRoot -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue
if ($cacheDirs) {
    $cacheDirs | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Write-OK "Removed $($cacheDirs.Count) pycache dirs"
}

Write-Section "STEP 5 - Verify"
$verifyCode = @'
import sys
from pathlib import Path
PROJECT_ROOT = Path(r"__ROOT__")
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "live_trading"))
from live_trading_ml_gate_v2 import LiveTradingEngine
e = LiveTradingEngine(symbols=["BreakX 1200"], demo_mode=True, verbose=True, enable_edge_router=True)
print()
print("RESULT:", e._edge_router_enabled)
sys.exit(0 if e._edge_router_enabled else 4)
'@
$verifyCode = $verifyCode.Replace('__ROOT__', $ProjectRoot)
$verifyFile = Join-Path $ProjectRoot "verify.py"
Set-Content -Path $verifyFile -Value $verifyCode -Encoding UTF8

Push-Location $LiveTradingDir
try { python $verifyFile; $exit = $LASTEXITCODE }
finally { Pop-Location; Remove-Item $verifyFile -ErrorAction SilentlyContinue }

Write-Section "STEP 6 - Result"
if ($exit -eq 0) {
    Write-OK "PATCH SUCCESSFUL"
    Write-Host ""
    Write-Host "  Restart engine:" -ForegroundColor Cyan
    Write-Host "    cd `"$ProjectRoot`"" -ForegroundColor Gray
    Write-Host "    python feature\run_live_gate.py -c config_safe_start.json" -ForegroundColor Gray
} else {
    Write-Err "VERIFICATION FAILED (exit $exit)"
    Write-Host "  Rolling back..." -ForegroundColor Yellow
    Copy-Item (Join-Path $BackupDir "live_trading_ml_gate_v2.py.bak") $EngineFile -Force
    Copy-Item (Join-Path $BackupDir "run_live_gate.py.bak") $LauncherFile -Force
    Write-OK "Restored from backup"
    exit 1
}