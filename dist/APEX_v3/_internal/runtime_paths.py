"""
APEX v3 runtime path helpers.

Every bot instance must run from its own folder.  This module keeps paths local to
that folder so two bots cannot overlap logs, config, runtime state, dashboards,
or control files when they use different folders and ports.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def app_base_dir() -> Path:
    """Return the bot runtime folder.

    In PyInstaller ONEDIR builds, Python helper files may live in _internal.
    Child processes receive APEX_BASE_DIR from the launcher so they still use
    the folder beside APEX_v3.exe for config/logs/runtime/state.
    """
    env_base = os.environ.get("APEX_BASE_DIR")
    if env_base:
        try:
            return Path(env_base).resolve()
        except Exception:
            return Path(env_base)
    try:
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
    except Exception:
        pass
    p = Path(__file__).resolve().parent
    if p.name.lower() == "_internal":
        return p.parent
    return p


BASE_DIR = app_base_dir()
CONFIG_FILE = BASE_DIR / "config_override.json"
CONFIG_EXAMPLE_FILE = BASE_DIR / "config_override.example.json"
CONTROL_FILE = BASE_DIR / "control_command.json"
RUNTIME_STATUS_FILE = BASE_DIR / "bot_runtime_status.json"
BACKTEST_FILE = BASE_DIR / "backtest_results.json"
BACKTEST_DIR = BASE_DIR / "backtest_results"
LOG_DIR = BASE_DIR / "logs"
PROCESS_LOG_DIR = BASE_DIR / "process_logs"
CONFIG_BACKUP_DIR = BASE_DIR / "config_backups"

for _p in (LOG_DIR, PROCESS_LOG_DIR, CONFIG_BACKUP_DIR, BACKTEST_DIR):
    try:
        _p.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass


def env_for_child(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["APEX_BASE_DIR"] = str(BASE_DIR)
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


def server_port(default: int = 5010) -> int:
    try:
        env_port = os.environ.get("APEX_SERVER_PORT")
        if env_port:
            return int(env_port)
    except Exception:
        pass
    try:
        import json
        if CONFIG_FILE.exists():
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
            return int(cfg.get("server_port", default))
    except Exception:
        pass
    return default


def dashboard_url(default: int = 5010) -> str:
    return f"http://127.0.0.1:{server_port(default)}/"


def mode_log_file(testnet: bool | None = None) -> Path:
    if testnet is True:
        return BASE_DIR / "futures_bot_testnet.log"
    if testnet is False:
        return BASE_DIR / "futures_bot_live.log"
    return BASE_DIR / "futures_bot.log"
