@echo off
REM ===========================================================================
REM run_master.bat — Operator PC entrypoint. D1 topology, A1 (single process).
REM genx_engine_runner.py hosts: engine + MM + uploader on one event loop.
REM ===========================================================================
setlocal enabledelayedexpansion

set "ROOT=%~dp0"
cd /d "%ROOT%"

if "%GENX_ENGINE_TOKEN%"=="" (
    echo [run_master] ERROR: GENX_ENGINE_TOKEN is not set.
    echo [run_master] Set it before launching, e.g.:
    echo [run_master]     set GENX_ENGINE_TOKEN=your-token-here
    pause
    exit /b 2
)

set "PY=python"
where python >nul 2>nul
if errorlevel 1 (
    where py >nul 2>nul
    if errorlevel 1 (
        echo [run_master] ERROR: no Python on PATH.
        pause
        exit /b 3
    )
    set "PY=py -3"
)

echo [run_master] Python: %PY%
echo [run_master] URL:    %GENX_ENGINE_URL%

echo [run_master] starting genx_engine_runner.py (engine + MM + uploader) ...
"%PY%" genx_engine_runner.py --engine-interval 60 --mm-interval 2

echo.
echo [run_master] runner exited with code %ERRORLEVEL%.
pause
endlocal
exit /b %ERRORLEVEL%