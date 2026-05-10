# APEX v3 Web Terminal server launcher
# Starts only the local APEX server, then opens /terminal in the browser.
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import webbrowser
from pathlib import Path


def base_dir() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent

BASE = base_dir()
CONFIG = BASE / "config_override.json"
SERVER = BASE / "bot_server.py"
PROCESS_LOGS = BASE / "process_logs"


def read_port() -> int:
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        return int(cfg.get("server_port", 5050) or 5050)
    except Exception:
        return 5050


def python_exe() -> str:
    import shutil
    return shutil.which("python.exe") or shutil.which("python") or sys.executable


def no_window():
    if os.name != "nt":
        return None, 0
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return si, getattr(subprocess, "CREATE_NO_WINDOW", 0)


def main() -> int:
    PROCESS_LOGS.mkdir(parents=True, exist_ok=True)
    if not SERVER.exists():
        print(f"ERROR: missing {SERVER}")
        input("Press Enter to exit...")
        return 2
    port = read_port()
    url = f"http://127.0.0.1:{port}/terminal"
    log_path = PROCESS_LOGS / "apex_server_launcher.log"
    log = open(log_path, "a", encoding="utf-8", errors="ignore")
    log.write("\n" + "="*80 + f"\nSTART APEX WEB TERMINAL SERVER port={port}\n" + "="*80 + "\n")
    log.flush()
    env = os.environ.copy()
    env["APEX_BASE_DIR"] = str(BASE)
    env["PYTHONPATH"] = str(BASE) + os.pathsep + env.get("PYTHONPATH", "")
    si, flags = no_window()
    proc = subprocess.Popen([python_exe(), str(SERVER)], cwd=str(BASE), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, startupinfo=si, creationflags=flags, env=env)
    (BASE / "runtime").mkdir(exist_ok=True)
    (BASE / "runtime" / "server.pid").write_text(str(proc.pid), encoding="utf-8")
    time.sleep(1.3)
    webbrowser.open(url)
    # Minimal console window only when run as .py. EXE is windowless; server keeps running.
    if not getattr(sys, "frozen", False):
        print(f"APEX Web Terminal server started pid={proc.pid}")
        print(url)
        print("Close this window only if you started from Python; server continues in background on Windows.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
