import subprocess
import sys
import os
import time
import signal
from pathlib import Path

# Get the directory of the executable (or script when running from source)
if getattr(sys, 'frozen', False):
    # Running in a PyInstaller bundle
    application_path = Path(sys.executable).parent
else:
    # Running from source
    application_path = Path(__file__).parent

# Add project root to sys.path for imports (if running from source)
project_root = application_path
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

# Define paths to your scripts
LIVE_ENGINE_SCRIPT = project_root / "feature" / "run_live_reg_detection.py"
MONITOR_SCRIPT = project_root / "monitor.py"
DASHBOARD_SCRIPT = project_root / "dashboard" / "app.py"
CONFIG_FILE = project_root / "utils" / "live_config_interactive.json"

processes = []

def start_process(command, name):
    """Start a subprocess and add it to the list."""
    print(f"Starting {name}...")
    try:
        # Use shell=True on Windows for streamlit command to work, or call via sys.executable
        if name == "Dashboard":
            # Streamlit is best run as a module
            proc = subprocess.Popen(
                [sys.executable, "-m", "streamlit", "run", str(DASHBOARD_SCRIPT),
                 "--server.port", "8501", "--server.headless", "true"],
                cwd=str(project_root)
            )
        else:
            # For Python scripts, use sys.executable to ensure correct interpreter
            cmd = [sys.executable, str(command)]
            if name == "Live Engine" and CONFIG_FILE.exists():
                cmd.extend(["-c", str(CONFIG_FILE)])
            proc = subprocess.Popen(cmd, cwd=str(project_root))
        
        processes.append(proc)
        print(f"{name} started (PID: {proc.pid})")
    except Exception as e:
        print(f"Failed to start {name}: {e}")

def cleanup(signum=None, frame=None):
    """Terminate all child processes on exit."""
    print("\nShutting down GenX...")
    for proc in processes:
        if proc.poll() is None:  # still running
            print(f"Terminating process {proc.pid}...")
            # On Windows, use taskkill to kill the process tree
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, check=False)
            else:
                proc.terminate()
    
    # Wait a moment for processes to exit
    time.sleep(1)
    sys.exit(0)

def main():
    # Register cleanup handler for Ctrl+C
    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    print("=" * 60)
    print("🧬 GenX Unified Launcher")
    print("=" * 60)

    # Start Live Engine
    if LIVE_ENGINE_SCRIPT.exists():
        start_process(LIVE_ENGINE_SCRIPT, "Live Engine")
    else:
        print(f"Warning: Live engine script not found at {LIVE_ENGINE_SCRIPT}")

    # Give the engine a moment to initialize
    time.sleep(2)

    # Start Monitor
    if MONITOR_SCRIPT.exists():
        start_process(MONITOR_SCRIPT, "Monitor")
    else:
        print(f"Warning: Monitor script not found at {MONITOR_SCRIPT}")

    # Start Dashboard
    if DASHBOARD_SCRIPT.exists():
        start_process(DASHBOARD_SCRIPT, "Dashboard")
    else:
        print(f"Warning: Dashboard script not found at {DASHBOARD_SCRIPT}")

    print("\nAll components started. Press Ctrl+C to stop.")
    print("Dashboard available at: http://localhost:8501")

    # Keep the launcher alive
    try:
        while True:
            time.sleep(1)
            # Check if any process has exited unexpectedly
            for proc in processes:
                if proc.poll() is not None:
                    print(f"A process exited with code {proc.returncode}")
                    # Optionally restart or exit
    except KeyboardInterrupt:
        cleanup()

if __name__ == "__main__":
    main()