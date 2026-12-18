# ============================================================================
# apply_and_diagnose.ps1
# Fix matrix files, clear cache, verify engine, run Python diagnostic
# ============================================================================

$ErrorActionPreference = "Continue"

$ProjectRoot    = "C:\Users\PC\GenomeX\genX-feature-dashboard-enhancement\genX-feature-dashboard-enhancement"
$MatrixSrcDir   = Join-Path $ProjectRoot "rotation_matrices_v2"
$MatrixDstDir   = Join-Path $ProjectRoot "optimized_strategies"
$LiveTradingDir = Join-Path $ProjectRoot "live_trading"
$FeatureDir     = Join-Path $ProjectRoot "feature"
$EngineFile     = Join-Path $LiveTradingDir "live_trading_ml_gate_v2.py"
$RouterFile     = Join-Path $LiveTradingDir "edge_matrix_router.py"
$LoaderFile     = Join-Path $LiveTradingDir "strategy_loader.py"
$LauncherFile   = Join-Path $FeatureDir "run_live_gate.py"

function Write-Section($text) {
    Write-Host ""
    Write-Host ("=" * 78) -ForegroundColor Cyan
    Write-Host "  $text" -ForegroundColor Cyan
    Write-Host ("=" * 78) -ForegroundColor Cyan
}
function Write-OK($text)   { Write-Host "  [OK] $text" -ForegroundColor Green }
function Write-Warn($text) { Write-Host "  [!!] $text" -ForegroundColor Yellow }
function Write-Err($text)  { Write-Host "  [XX] $text" -ForegroundColor Red }
function Write-Info($text) { Write-Host "       $text" -ForegroundColor Gray }

$script:Failures = 0

function Test-Critical($condition, $successMsg, $failMsg) {
    if ($condition) {
        Write-OK $successMsg
    } else {
        Write-Err $failMsg
        $script:Failures++
    }
}

# ---------------------------------------------------------------------------
# STEP 0
# ---------------------------------------------------------------------------
Write-Section "STEP 0 - Sanity: project paths"
Test-Critical (Test-Path $ProjectRoot)    "Project root exists"  "MISSING: $ProjectRoot"
Test-Critical (Test-Path $LiveTradingDir) "live_trading/ exists" "MISSING: $LiveTradingDir"
Test-Critical (Test-Path $FeatureDir)     "feature/ exists"      "MISSING: $FeatureDir"

if ($script:Failures -gt 0) {
    Write-Host ""
    Write-Err "Cannot proceed - project structure broken"
    exit 1
}

# ---------------------------------------------------------------------------
# STEP 1 - Copy matrix files
# ---------------------------------------------------------------------------
Write-Section "STEP 1 - Copy matrix files"

if (-not (Test-Path $MatrixDstDir)) {
    New-Item -ItemType Directory -Path $MatrixDstDir | Out-Null
    Write-Info "Created $MatrixDstDir"
}

if (-not (Test-Path $MatrixSrcDir)) {
    Write-Err "Source dir missing: $MatrixSrcDir"
    $script:Failures++
} else {
    $srcFiles = Get-ChildItem "$MatrixSrcDir\*.json" -ErrorAction SilentlyContinue
    Write-Info "Source: $($srcFiles.Count) JSON files"

    $copied = 0
    foreach ($f in $srcFiles) {
        $target = Join-Path $MatrixDstDir $f.Name
        if (-not (Test-Path $target)) {
            Copy-Item $f.FullName $target
            $copied++
        }
    }
    if ($copied -gt 0) {
        Write-OK "Copied $copied new file(s)"
    } else {
        Write-OK "All files already present"
    }

    $rotTarget = Join-Path $MatrixDstDir "matrix_rotation.json"
    $schedSrc  = Join-Path $MatrixDstDir "rotation_schedule.json"
    if (-not (Test-Path $rotTarget) -and (Test-Path $schedSrc)) {
        Copy-Item $schedSrc $rotTarget
        Write-OK "Created matrix_rotation.json from rotation_schedule.json"
    }
}

$requiredMatrices = @(
    "matrix_rotation.json",
    "legacy__strong__WEAK_TREND__allow.json",
    "legacy__strong__WEAK_TREND__prob.json",
    "legacy__weak__WEAK_TREND__allow.json",
    "legacy__weak__WEAK_TREND__prob.json",
    "quantX__strong__WEAK_TREND__allow.json",
    "quantX__strong__WEAK_TREND__prob.json",
    "quantX__weak__WEAK_TREND__allow.json",
    "quantX__weak__WEAK_TREND__prob.json"
)
$missing = @()
foreach ($m in $requiredMatrices) {
    if (-not (Test-Path (Join-Path $MatrixDstDir $m))) { $missing += $m }
}
if ($missing.Count -gt 0) {
    Write-Err "Missing: $($missing -join ', ')"
    $script:Failures++
} else {
    Write-OK "All required matrix files present"
}

# ---------------------------------------------------------------------------
# STEP 2 - Clear cache
# ---------------------------------------------------------------------------
Write-Section "STEP 2 - Clear __pycache__"

$cacheDirs = Get-ChildItem -Path $ProjectRoot -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue
if ($cacheDirs) {
    $cacheDirs | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Write-OK "Removed $($cacheDirs.Count) __pycache__ dir(s)"
} else {
    Write-OK "No __pycache__ dirs"
}

# ---------------------------------------------------------------------------
# STEP 3 - Verify source files
# ---------------------------------------------------------------------------
Write-Section "STEP 3 - Verify source files"
Test-Critical (Test-Path $EngineFile)   "Engine present"   "MISSING: $EngineFile"
Test-Critical (Test-Path $RouterFile)   "Router present"   "MISSING: $RouterFile"
Test-Critical (Test-Path $LoaderFile)   "Loader present"   "MISSING: $LoaderFile"
Test-Critical (Test-Path $LauncherFile) "Launcher present" "MISSING: $LauncherFile"

# ---------------------------------------------------------------------------
# STEP 4 - Engine has edge integration
# ---------------------------------------------------------------------------
Write-Section "STEP 4 - Verify engine integration"

if (Test-Path $EngineFile) {
    $engineContent = Get-Content $EngineFile -Raw

    $checks = @(
        @{ Name = "Imports EdgeMatrixRouter";          Pattern = "EdgeMatrixRouter" },
        @{ Name = "Has enable_edge_router param";      Pattern = "enable_edge_router" },
        @{ Name = "Has edge_multiplier in open_position"; Pattern = "edge_multiplier" },
        @{ Name = "Calls edge_router.decide()";        Pattern = "edge_router\.decide" },
        @{ Name = "Logs EDGE-BLOCKED";                 Pattern = "EDGE-BLOCKED" }
    )
    foreach ($check in $checks) {
        if ($engineContent -match $check.Pattern) {
            Write-OK $check.Name
        } else {
            Write-Err "MISSING: $($check.Name)"
            $script:Failures++
        }
    }

    if ($engineContent -match 'matrix_source\s*=\s*"default"') {
        Write-Warn "Engine contains 'matrix_source = default' fallback (OLD bug)"
    }
} else {
    Write-Err "Cannot verify engine - file missing"
}

# ---------------------------------------------------------------------------
# STEP 5 - Router has ROLE_TO_PHASE
# ---------------------------------------------------------------------------
Write-Section "STEP 5 - Verify router fix"

if (Test-Path $RouterFile) {
    $routerContent = Get-Content $RouterFile -Raw

    $routerChecks = @(
        @{ Name = "Has ROLE_TO_PHASE dict";       Pattern = "ROLE_TO_PHASE" },
        @{ Name = "Maps primary to strong";       Pattern = '"primary"\s*:\s*"strong"' },
        @{ Name = "Maps secondary to weak";       Pattern = '"secondary"\s*:\s*"weak"' },
        @{ Name = "Searches rotation_matrices_v2"; Pattern = "rotation_matrices_v2" }
    )
    foreach ($check in $routerChecks) {
        if ($routerContent -match $check.Pattern) {
            Write-OK $check.Name
        } else {
            Write-Err "MISSING: $($check.Name)"
            $script:Failures++
        }
    }
} else {
    Write-Err "Cannot verify router - file missing"
}

# ---------------------------------------------------------------------------
# STEP 6 - Python diagnostic (single-quoted here-string, no interpolation)
# ---------------------------------------------------------------------------
Write-Section "STEP 6 - Python diagnostic"

$diagFile = Join-Path $ProjectRoot "diag_edge_router.py"

# Use SINGLE-quoted here-string @'...'@ — NO variable expansion, safe for Python
$pythonCode = @'
import sys
from pathlib import Path
from datetime import datetime

PROJECT_ROOT = Path(r"__PROJECT_ROOT_PLACEHOLDER__")
MATRIX_DIR = PROJECT_ROOT / "optimized_strategies"
ROTATION_FILE = MATRIX_DIR / "matrix_rotation.json"

print("Project root:", PROJECT_ROOT)
print("Matrix dir:  ", MATRIX_DIR)
print("Rotation:    ", ROTATION_FILE)
print()

print("=== File check ===")
print("  rotation exists:", ROTATION_FILE.exists(), "(", ROTATION_FILE.stat().st_size if ROTATION_FILE.exists() else 0, "bytes )")
print("  matrix dir files:", len(list(MATRIX_DIR.glob("*.json"))))
print()

sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "live_trading"))

try:
    from edge_matrix_router import EdgeMatrixRouter
    print("[OK] EdgeMatrixRouter imported")
except Exception as e:
    print("[XX] Import failed:", e)
    sys.exit(1)

router = EdgeMatrixRouter(
    rotation_path=str(ROTATION_FILE),
    matrix_dir=str(MATRIX_DIR),
    verbose=True,
)
if not router.load():
    print("[XX] Router failed to load")
    sys.exit(1)

stats = router.stats()
print()
print("=== Matrix load stats ===")
print("  matrices_loaded:", stats["matrices_loaded"])
print("  prob_loaded:    ", stats["prob_loaded"])
print("  allow_loaded:   ", stats["allow_loaded"])
print("  prob_missing:   ", len(stats["prob_missing"]))
print("  allow_missing:  ", len(stats["allow_missing"]))
print()

if stats["prob_loaded"] == 0 or stats["allow_loaded"] == 0:
    print("[XX] CRITICAL: Prob/allow matrices did NOT load")
    print("  -> Edge filtering will be permissive")
    sys.exit(2)

now = datetime.now()
day, phases = router._resolve_day_and_phases(now)
print("=== Today:", day, "phases:", phases, "===")
print()

decision = router.decide(
    strategy="quantX: adx_trend",
    symbol="BreakX 1200",
    regime="STRONG_TREND_UP",
    session="LONDON",
    timestamp=now,
)
print("=== Sample: quantX: adx_trend / STRONG_TREND_UP ===")
print("  allowed:   ", decision.allowed)
print("  multiplier:", decision.multiplier)
print("  matrix:    ", decision.matrix_name)
print("  phase:     ", decision.day_phase)
print("  engine:    ", decision.engine)
print("  reason:    ", decision.reason)
print()

decision2 = router.decide(
    strategy="Scalping (default)",
    symbol="MAX PainX 2000",
    regime="WEAK_TREND",
    session="LONDON",
    timestamp=now,
)
print("=== Sample: Scalping (default) / WEAK_TREND ===")
print("  allowed:   ", decision2.allowed)
print("  multiplier:", decision2.multiplier)
print("  matrix:    ", decision2.matrix_name)
print("  phase:     ", decision2.day_phase)
print("  engine:    ", decision2.engine)
print("  reason:    ", decision2.reason)
print()

print("=" * 60)
if decision.allowed and decision2.allowed and decision.matrix_name:
    print("[OK][OK][OK] ROUTER WORKING CORRECTLY [OK][OK][OK]")
    print("  - Matrices loaded")
    print("  - Decisions authorized by edge schedule")
    sys.exit(0)
else:
    print("[XX] ROUTER LOADED BUT DECISIONS FAIL")
    sys.exit(3)
'@

# Replace placeholder with actual path (safe — path has no quotes)
$pythonCode = $pythonCode.Replace('__PROJECT_ROOT_PLACEHOLDER__', $ProjectRoot)

Set-Content -Path $diagFile -Value $pythonCode -Encoding UTF8

Write-Info "Running diagnostic..."
Write-Host ""

Push-Location $ProjectRoot
try {
    python $diagFile
    $diagExitCode = $LASTEXITCODE
} finally {
    Pop-Location
    Remove-Item $diagFile -ErrorAction SilentlyContinue
}

Write-Host ""
if ($diagExitCode -eq 0) {
    Write-OK "Python diagnostic PASSED"
} else {
    Write-Err "Python diagnostic FAILED (exit $diagExitCode)"
    $script:Failures++
}

# ---------------------------------------------------------------------------
# STEP 7 - Summary
# ---------------------------------------------------------------------------
Write-Section "STEP 7 - Summary"

if ($script:Failures -eq 0) {
    Write-OK "ALL CHECKS PASSED"
    Write-Host ""
    Write-Host "  Next steps:" -ForegroundColor Cyan
    Write-Host "    cd `"$ProjectRoot`"" -ForegroundColor White
    Write-Host "    python feature\run_live_gate.py --demo --symbols `"BreakX 1200`" --strategies `"quantX: adx_trend`" --cycles 2 --interval 20" -ForegroundColor White
    Write-Host ""
    Write-Host "  Look for in startup log:" -ForegroundColor Cyan
    Write-Host "    [EdgeMatrixRouter] Loaded schedule ... prob: 4, allow: 4" -ForegroundColor Gray
    Write-Host ""
} else {
    Write-Err "$($script:Failures) CHECK(S) FAILED"
    Write-Host ""
    Write-Host "  Common fixes:" -ForegroundColor Cyan
    Write-Host "    - Ensure matrix files copied to optimized_strategies/" -ForegroundColor White
    Write-Host "    - Ensure engine is patched version (has edge_multiplier)" -ForegroundColor White
    Write-Host "    - Ensure router has ROLE_TO_PHASE fix" -ForegroundColor White
    Write-Host "    - Delete __pycache__ and retry" -ForegroundColor White
    Write-Host ""
    exit 1
}