@echo off
REM ===========================================================================
REM run_master.bat — Operator PC entrypoint.
REM Starts the GenX engine runner (engine + MM in one process) and the
REM VPS uploader side-by-side. Ctrl+C the console to stop both.
REM
REM Requirements (see STEP_HANDOFF_v1.md §2 ROLE 1):
REM   * Python 3.10+ on PATH
REM   * GENX_ENGINE_TOKEN set (see .env or system env)
REM   * MT5 terminal installed & logged in (runner uses MetaTrader5 package)
REM ===========================================================================
setlocal enabledelayedexpansion

set "ROOT=%~dp0"
cd /d "%ROOT%"

if "%GENX_ENGINE_TOKEN%"=="" (
    echo [run_master] ERROR: GENX_ENGINE_TOKEN is not set.
    echo              Set it via system env or a .env loader before starting.
    exit /b 2
)

echo [run_master] starting genx_engine_runner.py ...
start "GenX Runner" cmd /k python genx_engine_runner.py

echo [run_master] starting engine_uploader.py ...
start "GenX Uploader" cmd /k python engine_uploader.py

echo [run_master] both processes launched in separate consoles.
echo              Close each console to stop its process.
endlocal