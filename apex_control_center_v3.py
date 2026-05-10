
from __future__ import annotations

import json
import os
import re
import subprocess
import shutil
import sys
import time
import webbrowser
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

def app_base_dir() -> Path:
    try:
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
    except Exception:
        pass
    return Path(__file__).resolve().parent


ROOT = app_base_dir()
INTERNAL_DIR = ROOT / "_internal"

def runtime_file(name: str) -> Path:
    """Find a file either beside the EXE/source or in PyInstaller's _internal folder."""
    direct = ROOT / name
    if direct.exists():
        return direct
    internal = INTERNAL_DIR / name
    if internal.exists():
        return internal
    return direct

CONFIG_FILE = ROOT / "config_override.json"
ENGINE_FILE = runtime_file("apex_trading_engine_v8.py")
SERVER_FILE = runtime_file("bot_server.py")
BACKTESTER_MANAGER_FILE = runtime_file("apex_backtester_manager_v3.py")
BACKTEST_RESULT_TXT = ROOT / "backtest_results" / "latest_backtest.txt"
BACKTEST_RESULT_JSON = ROOT / "backtest_results" / "latest_backtest.json"
LOG_FILE = ROOT / "futures_bot.log"
LOG_LIVE = ROOT / "futures_bot_live.log"
LOG_TESTNET = ROOT / "futures_bot_testnet.log"
PROCESS_LOG_DIR = ROOT / "process_logs"
PROCESS_LOG_DIR.mkdir(exist_ok=True)
DASHBOARD_URL = "http://127.0.0.1:5010/"  # fallback only; runtime uses server_port

DEFAULT_CONFIG = {
    "symbols": ["FETUSDT", "CRVUSDT", "ETHFIUSDT", "RENDERUSDT", "IPUSDT", "ENAUSDT", "THEUSDT", "TIAUSDT", "AVNTUSDT", "RUNEUSDT"],
    "testnet": True,
    "server_port": 5010,
    "dry_run": False,
    "leverage": 2,
    "take_profit_pct": 0.015,
    "stop_loss_pct": 0.008,
    "trailing_stop_enabled": True,
    "trailing_activation_pct": 0.015,
    "trailing_distance_pct": 0.006,
    "adx_momentum": 25,
    "adx_min_entry": 20,
    "adx_weak": 20,
    "adx_strong": 30,
    "rsi_oversold": 30,
    "rsi_overbought": 70,
    "rsi_momentum_min": 52,
    "rsi_momentum_max": 48,
    "market_mode": "auto",
    "market_bias_mode": "manual",
    "market_bias_pct": 30,
    "mixed_mode_enabled": True,
    "bull_no_shorts": False,
    "trading_hours_enabled": False,
    "trading_windows": [["00:00", "23:59"]],
    "session_filter_enabled": False,
    "session_open": 0,
    "session_close": 24,
    "use_risk_sizing": True,
    "target_risk_pct": 0.01,
    "min_risk_usdt": 2,
    "max_risk_usdt": 50,
    "max_portfolio_exposure": 0.4,
    "daily_loss_enabled": True,
    "daily_loss_limit_pct": 0.03,
    "trade_size_pct": {"weak": 0.04, "normal": 0.06, "strong": 0.10},
    "max_positions": {"weak": 2, "normal": 4, "strong": 6},
    "bear_filter_enabled": True,
    "bear_rsi_long": 25,
    "bear_size_factor": 0.5,
    "bear_max_pos_factor": 0.5,
    "funding_filter_enabled": True,
    "funding_long_max": 0.0005,
    "funding_short_max": 0.0005,
    "funding_size_reduce": 0.5,
    "vwap_filter_enabled": True,
    "vwap_max_deviation": 0.015,
    "vwap_reduce_deviation": 0.008,
    "cooldown_candles": 3,
    "cooldown_sl": 3,
    "cooldown_tp": 1,
    "cooldown_trail": 2,
    "cooldown_signal": 2,
    "stale_candles": 6,
    "telegram_enabled": False,
    "telegram_token": "",
    "telegram_chat_id": "",
    "telegram_heartbeat_hrs": 1,
    "telegram_portfolio_heartbeat_hrs": 1,
    "telegram_on_open": True,
    "telegram_on_close": True,
    "telegram_on_error": True,
    "safe_stop_requested": False,
    "close_all_now": False,
    "emergency_close_all": False,
    "shutdown_after_flat": False,
    "close_selected_symbols": [],
    "market_close_selected_symbols": [],
    "allow_same_symbol_reentry": False,
    "max_same_symbol_positions": 1,
}


def server_port_from_config(cfg: dict | None = None) -> int:
    try:
        cfg = cfg or load_config()
        return int(cfg.get("server_port", 5010))
    except Exception:
        return 5010


def dashboard_url_from_config(cfg: dict | None = None) -> str:
    return f"http://127.0.0.1:{server_port_from_config(cfg)}/"


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_FILE.exists():
        try:
            loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception as e:
            messagebox.showerror("Config error", f"Could not read config_override.json:\n{e}")
    return cfg

def save_config(cfg: dict) -> None:
    backup_dir = ROOT / "config_backups"
    backup_dir.mkdir(exist_ok=True)
    if CONFIG_FILE.exists():
        ts = time.strftime("%Y%m%d_%H%M%S")
        (backup_dir / f"config_override.{ts}.json").write_text(
            CONFIG_FILE.read_text(encoding="utf-8", errors="ignore"),
            encoding="utf-8"
        )
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

def mode_name(cfg: dict) -> str:
    return "TESTNET" if bool(cfg.get("testnet", True)) else "LIVE"

def mode_log_path(cfg: dict) -> Path:
    if cfg.get("testnet", True):
        return LOG_TESTNET if LOG_TESTNET.exists() else LOG_FILE
    return LOG_LIVE if LOG_LIVE.exists() else LOG_FILE

def read_tail(path: Path, max_chars: int = 50000) -> str:
    if not path.exists():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
        return text[-max_chars:]
    except Exception:
        return ""

def parse_open_positions_from_log(cfg: dict) -> int:
    tail = read_tail(mode_log_path(cfg), 15000)
    matches = re.findall(r"open_pos=(\d+)/", tail)
    if matches:
        try:
            return int(matches[-1])
        except Exception:
            return 0
    return 0

def startupinfo_no_window():
    if os.name != "nt":
        return None, 0
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return si, flags

def archive_current_log(reason: str = "mode_switch") -> str | None:
    try:
        if not LOG_FILE.exists():
            return None
        archive_dir = ROOT / "archived_logs"
        archive_dir.mkdir(exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        target = archive_dir / f"futures_bot_{reason}_{ts}.log"
        shutil.copy2(LOG_FILE, target)
        LOG_FILE.write_text("", encoding="utf-8")
        return str(target)
    except Exception:
        return None


class ToolTip:
    def __init__(self, widget, text, delay=500):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.after_id = None
        self.tip = None
        widget.bind('<Enter>', self.schedule, add='+')
        widget.bind('<Leave>', self.hide, add='+')
    def schedule(self, event=None):
        self.cancel()
        self.after_id = self.widget.after(self.delay, self.show)
    def cancel(self):
        if self.after_id:
            try: self.widget.after_cancel(self.after_id)
            except Exception: pass
            self.after_id = None
    def show(self):
        if self.tip or not self.text: return
        try:
            x = self.widget.winfo_rootx() + 18
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 8
            self.tip = tk.Toplevel(self.widget)
            self.tip.wm_overrideredirect(True)
            self.tip.wm_geometry(f'+{x}+{y}')
            lbl = tk.Label(self.tip, text=self.text, justify='left', background='#020617', foreground='#e5e7eb', relief='solid', borderwidth=1, padx=8, pady=6, font=('Segoe UI', 9), wraplength=360)
            lbl.pack()
        except Exception:
            self.tip = None
    def hide(self, event=None):
        self.cancel()
        if self.tip:
            try: self.tip.destroy()
            except Exception: pass
            self.tip = None



def apex_python_exe():
    try:
        if getattr(sys, "frozen", False):
            import shutil as _shutil
            found = _shutil.which("python.exe") or _shutil.which("python")
            if found:
                return found
    except Exception:
        pass

    p = Path(sys.executable)
    if p.name.lower() == "pythonw.exe":
        candidate = p.with_name("python.exe")
        if candidate.exists():
            return str(candidate)
    return str(p)



def append_process_log(name: str, text: str):
    try:
        PROCESS_LOG_DIR.mkdir(exist_ok=True)
        path = PROCESS_LOG_DIR / name
        with open(path, "a", encoding="utf-8", errors="ignore") as f:
            f.write(text.rstrip() + "\n")
    except Exception:
        pass


def kill_python_script_process(script_file: Path, label: str = "process") -> int:
    killed = 0
    try:
        script_file = Path(script_file).resolve()
        root_text = str(ROOT).lower()
        script_name = script_file.name.lower()

        if os.name == "nt":
            ps = (
                "$root = '" + root_text.replace("'", "''") + "'; "
                "$script = '" + script_name.replace("'", "''") + "'; "
                "Get-CimInstance Win32_Process | "
                "Where-Object { "
                "($_.Name -match 'python') -and "
                "($_.CommandLine) -and "
                "($_.CommandLine.ToLower().Contains($root)) -and "
                "($_.CommandLine.ToLower().Contains($script)) "
                "} | ForEach-Object { "
                "try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop; "
                "Write-Output $_.ProcessId } catch {} }"
            )
            result = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            killed = len([x for x in result.stdout.splitlines() if x.strip()])
        else:
            result = subprocess.run(["pkill", "-f", str(script_file)], capture_output=True, text=True)
            killed = 1 if result.returncode == 0 else 0

        append_process_log("bot_process.log", f"[LAUNCHER] killed {killed} orphan {label} process(es) for {script_file.name}")
    except Exception as e:
        append_process_log("bot_process.log", f"[LAUNCHER] orphan kill failed for {label}: {e}")
    return killed


def update_control_flags(**updates):
    cfg = load_config()
    cfg.update(updates)
    save_config(cfg)
    return cfg


class ApexControlCenter(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("APEX v3 Control Center — Terminal Launcher")
        self.geometry("1320x820")
        self.minsize(1120, 720)

        self.cfg = load_config()
        self.vars: dict[str, tk.Variable] = {}
        self.symbol_checks: dict[str, tk.BooleanVar] = {}
        self.bot_proc = None
        self.server_proc = None
        self.bot_log_handle = None
        self.server_log_handle = None
        self.log_text = None
        self.runtime_log_text = None
        self.runtime_log_filter = tk.StringVar(value="BOT")
        self.runtime_log_paused = False
        self.status_label = None
        self.bot_dot_label = None
        self.server_dot_label = None

        self.setup_style()
        self.build_ui()
        self.load_vars_from_config()
        self.periodic_refresh()

    def setup_style(self):
        self.configure(bg="#0f172a")
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(".", font=("Segoe UI", 10))
        style.configure("TFrame", background="#0f172a")
        style.configure("Card.TFrame", background="#1e293b")
        style.configure("TLabel", background="#0f172a", foreground="#e5e7eb")
        style.configure("Card.TLabel", background="#1e293b", foreground="#e5e7eb")
        style.configure("Header.TLabel", background="#0f172a", foreground="#ffffff", font=("Segoe UI", 18, "bold"))
        style.configure("Sub.TLabel", background="#0f172a", foreground="#94a3b8", font=("Segoe UI", 10))
        style.configure("Live.TLabel", background="#0f172a", foreground="#fb7185", font=("Segoe UI", 14, "bold"))
        style.configure("Test.TLabel", background="#0f172a", foreground="#38bdf8", font=("Segoe UI", 14, "bold"))
        style.configure("Good.TLabel", background="#0f172a", foreground="#22c55e", font=("Segoe UI", 10, "bold"))
        style.configure("TButton", padding=(10, 6), font=("Segoe UI", 10))
        style.configure("TNotebook", background="#0f172a", borderwidth=0)
        style.configure("TNotebook.Tab", padding=(14, 8), font=("Segoe UI", 10, "bold"))
        style.configure("TCheckbutton", background="#1e293b", foreground="#e5e7eb")
        style.configure("TEntry", fieldbackground="#ffffff")
        style.configure("TCombobox", fieldbackground="#ffffff")

    def tip(self, widget, text):
        try:
            ToolTip(widget, text)
        except Exception:
            pass
        return widget

    def build_ui(self):
        header = ttk.Frame(self, padding=(14, 12))
        header.pack(fill=tk.X)

        left = ttk.Frame(header)
        left.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(left, text="APEX v3 Control Center", style="Header.TLabel").pack(anchor="w")
        ttk.Label(left, text="Professional launcher · hidden bot/server processes · integrated logs", style="Sub.TLabel").pack(anchor="w")

        self.mode_label = ttk.Label(header, text="", style="Test.TLabel")
        self.mode_label.pack(side=tk.RIGHT, padx=(12, 0))

        toolbar = ttk.Frame(self, padding=(14, 0, 14, 8))
        toolbar.pack(fill=tk.X)
        self.status_label = ttk.Label(toolbar, text="", style="Good.TLabel")
        self.status_label.pack(side=tk.LEFT)
        self.bot_dot_label = ttk.Label(toolbar, text="BOT ●", foreground="#ef4444", background="#0f172a", font=("Segoe UI", 11, "bold"))
        self.bot_dot_label.pack(side=tk.LEFT, padx=(18, 4))
        self.server_dot_label = ttk.Label(toolbar, text="SERVER ●", foreground="#ef4444", background="#0f172a", font=("Segoe UI", 11, "bold"))
        self.server_dot_label.pack(side=tk.LEFT, padx=4)
        ttk.Button(toolbar, text="🌐 Dashboard", command=self.open_dashboard).pack(side=tk.RIGHT, padx=4)
        ttk.Button(toolbar, text="❔ Help", command=self.open_help_tab).pack(side=tk.RIGHT, padx=4)
        ttk.Button(toolbar, text="↻ Reload JSON", command=self.reload_config).pack(side=tk.RIGHT, padx=4)
        ttk.Button(toolbar, text="💾 Save JSON", command=self.save_from_ui).pack(side=tk.RIGHT, padx=4)

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 14))

        self.tabs = {}
        for key, title in [
            ("help", "❔ Help"),
            ("general", "⚙ General"),
            ("symbols", "🪙 Tokens"),
            ("strategy", "📈 Strategy"),
            ("risk", "🛡 Risk"),
            ("telegram", "✉ Telegram"),
            ("runtime", "🚦 Runtime + Logs"),
            ("logs", "📜 Bot Log"),
        ]:
            frame = ttk.Frame(self.nb, padding=14)
            self.tabs[key] = frame
            self.nb.add(frame, text=title)

        self.build_help(self.tabs["help"])
        self.build_general(self.tabs["general"])
        self.build_symbols(self.tabs["symbols"])
        self.build_strategy(self.tabs["strategy"])
        self.build_risk(self.tabs["risk"])
        self.build_telegram(self.tabs["telegram"])
        self.build_runtime(self.tabs["runtime"])
        self.build_logs(self.tabs["logs"])

    def open_help_tab(self):
        try:
            self.nb.select(self.tabs["help"])
        except Exception:
            pass

    def section(self, parent, title, subtitle=""):
        card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        card.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(card, text=title, style="Card.TLabel", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        if subtitle:
            ttk.Label(card, text=subtitle, style="Card.TLabel", foreground="#94a3b8").pack(anchor="w", pady=(2, 0))
        return card

    def form(self, parent):
        card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        card.pack(fill=tk.X, pady=(0, 12))
        return card

    def add_bool(self, parent, key, label, row, col=0):
        v = tk.BooleanVar()
        self.vars[key] = v
        ttk.Checkbutton(parent, text=label, variable=v).grid(row=row, column=col, sticky="w", padx=8, pady=5)

    def add_entry(self, parent, key, label, row, col=0, width=16):
        ttk.Label(parent, text=label, style="Card.TLabel").grid(row=row, column=col, sticky="w", padx=8, pady=5)
        v = tk.StringVar()
        self.vars[key] = v
        ttk.Entry(parent, textvariable=v, width=width).grid(row=row, column=col+1, sticky="w", padx=8, pady=5)

    def add_combo(self, parent, key, label, values, row, col=0, width=16):
        ttk.Label(parent, text=label, style="Card.TLabel").grid(row=row, column=col, sticky="w", padx=8, pady=5)
        v = tk.StringVar()
        self.vars[key] = v
        ttk.Combobox(parent, textvariable=v, values=values, width=width, state="readonly").grid(row=row, column=col+1, sticky="w", padx=8, pady=5)

    def build_help(self, parent):
        self.section(parent, "APEX v3 Help / Guidelines", "Control Center controls the bot. Dashboard is monitor-only.")

        wrap = ttk.Frame(parent, style="Card.TFrame", padding=14)
        wrap.pack(fill=tk.BOTH, expand=True)

        text = tk.Text(
            wrap,
            wrap="word",
            font=("Segoe UI", 10),
            bg="#020617",
            fg="#e5e7eb",
            insertbackground="#e5e7eb",
            relief="flat",
            padx=14,
            pady=14,
        )
        text.pack(fill=tk.BOTH, expand=True)
        guide = 'APEX v3 QUICK START\n\n1) Start SERVER\n   - Opens the dashboard/API on the configured server_port.\n   - Port is set in config_override.json, for example:\n     "server_port": 5010\n\n2) Start BOT\n   - Starts apex_trading_engine_v8.py with the current config.\n   - Watch BOT/SERVER dots at the top:\n     green = running\n     red = stopped/not tracked.\n\n3) Open Dashboard\n   - Dashboard is read-only monitoring only.\n   - Use it for Live positions, PnL, charts, scans, analytics, and backtest results.\n   - Do NOT use dashboard for config changes.\n\n4) Change settings\n   - Use Control Center only:\n     Tokens, Live/Testnet, TP/SL, trailing, risk, Telegram, bias, windows.\n\n5) Safe Stop / Close buttons\n   - SAFE STOP: no new entries; existing positions stay managed.\n   - CLOSE ALL NOW: asks bot to close all and pauses new entries.\n   - EMERGENCY CLOSE ALL: writes emergency flags and stops local bot after short delay.\n   - STOP BOT: stops local Python bot process; it does NOT close Binance positions by itself.\n\nLIVE TRADING CHECKLIST\n\nBefore LIVE:\n- testnet OFF\n- correct API keys\n- correct server_port\n- correct wallet balance\n- leverage within Binance limit\n- max positions correct\n- safe_stop / close_all / emergency flags are false\n- dashboard shows the same mode as Control Center\n\nMULTI-BOT / MULTI-FOLDER SETUP\n\nEach bot folder must have its own port:\n\nTrading_bot_v3:\n  "server_port": 5010\n  dashboard: http://127.0.0.1:5010/\n\nTrading_bot_scalper:\n  "server_port": 5011\n  dashboard: http://127.0.0.1:5011/\n\nNever run two bot folders on the same port.\n\nRUNNING ON ANOTHER PC\n\n1) Copy the full Trading_bot_v3 folder to the new PC.\n2) Install Python 3.11 and tick "Add Python to PATH".\n3) Open CMD in the bot folder.\n4) Install packages:\n   pip install flask pandas numpy requests python-binance matplotlib\n5) Put API keys / settings in config_override.json or .env, depending on your setup.\n6) Choose a unique server_port.\n7) Start Control Center:\n   run_apex_control_center_v3_silent.bat\n8) Press Start SERVER, then Start BOT.\n9) Open dashboard:\n   http://127.0.0.1:SERVER_PORT/\n\nTROUBLESHOOTING\n\nBot does not start:\n  python apex_trading_engine_v8.py\n\nServer does not start:\n  python bot_server.py\n\nCheck syntax:\n  python -m py_compile apex_control_center_v3.py\n  python -m py_compile bot_server.py\n\nPort already used:\n  netstat -ano | findstr :5010\n\nIf dashboard shows old bot:\n  - change server_port in config_override.json\n  - restart SERVER\n  - open the correct URL\n\nIMPORTANT STRUCTURE\n\nControl Center = all controls/settings.\nDashboard = monitor-only.\nEngine = trading.\nServer = dashboard/API.\n'
        text.insert("1.0", guide.strip())
        text.configure(state="disabled")

    def build_general(self, parent):
        self.section(parent, 'Mode & market behavior', 'LIVE/TESTNET, auto/manual mode, market bias, bull/bear rules and trading windows.')
        f = self.form(parent)
        self.add_bool(f, 'testnet', 'TESTNET ON (OFF = LIVE)', 0)
        b = ttk.Button(f, text='Apply mode safely', command=self.apply_mode_safely)
        b.grid(row=0, column=2, sticky='w', padx=10)
        self.tip(b, 'Apply TESTNET/LIVE switch. Restart SERVER+BOT after mode changes.')
        self.add_bool(f, 'dry_run', 'Dry run', 1)
        self.add_entry(f, 'leverage', 'Leverage', 2)
        self.add_entry(f, 'server_port', 'Server port', 2, 3)
        self.add_combo(f, 'market_mode', 'Market mode', ['auto', 'manual'], 3)
        self.add_combo(f, 'market_bias_mode', 'Bias mode', ['auto', 'manual'], 4)
        self.add_entry(f, 'market_bias_pct', 'Manual bear %', 5)
        self.add_bool(f, 'mixed_mode_enabled', 'Mixed mode enabled', 6)
        self.add_bool(f, 'bull_no_shorts', 'Bull mode: no shorts', 7)
        self.add_bool(f, 'trading_hours_enabled', 'Trading windows enabled', 0, 3)
        self.add_entry(f, 'trading_windows', 'Trading windows JSON', 1, 3, width=42)
        self.add_bool(f, 'session_filter_enabled', 'Session filter enabled', 2, 3)
        self.add_entry(f, 'session_open', 'Session open', 3, 3)
        self.add_entry(f, 'session_close', 'Session close', 4, 3)
        note = ttk.Label(f, text='Market bias guide: auto lets engine decide. manual + Manual bear % controls bearish pressure. Bull no-shorts blocks shorts in bull regime.', style='Card.TLabel', foreground='#94a3b8', wraplength=560)
        note.grid(row=8, column=0, columnspan=5, sticky='w', padx=8, pady=(14, 5))


    def build_symbols(self, parent):
        self.section(parent, "Token basket", "Select token squares, add quick tokens, remove selected.")
        top = ttk.Frame(parent, style="Card.TFrame", padding=12)
        top.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(top, text="Add token", style="Card.TLabel").grid(row=0, column=0, padx=8, pady=5, sticky="w")
        self.add_symbol_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.add_symbol_var, width=18).grid(row=0, column=1, padx=8, pady=5)
        ttk.Button(top, text="+ Add", command=self.add_symbol).grid(row=0, column=2, padx=8, pady=5)
        ttk.Button(top, text="Select All", command=self.select_all_tokens).grid(row=0, column=3, padx=8, pady=5)
        ttk.Button(top, text="Clear", command=self.clear_token_selection).grid(row=0, column=4, padx=8, pady=5)
        ttk.Button(top, text="Remove Selected", command=self.remove_selected_tokens).grid(row=0, column=5, padx=8, pady=5)
        ttk.Button(top, text="Sort A-Z", command=self.sort_symbols).grid(row=0, column=6, padx=8, pady=5)

        quick = ttk.Frame(parent, style="Card.TFrame", padding=12)
        quick.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(quick, text="Quick add", style="Card.TLabel").pack(anchor="w", pady=(0, 8))
        qrow = ttk.Frame(quick, style="Card.TFrame")
        qrow.pack(fill=tk.X)
        quick_tokens = ["BTCUSDT","ETHUSDT","SOLUSDT","BNBUSDT","XRPUSDT","ADAUSDT","AVAXUSDT","LINKUSDT","DOGEUSDT","SUIUSDT",
                        "FETUSDT","CRVUSDT","ENAUSDT","TIAUSDT","RUNEUSDT","RENDERUSDT","ETHFIUSDT","EDUUSDT","AVNTUSDT","THEUSDT"]
        for i, sym in enumerate(quick_tokens):
            ttk.Button(qrow, text=sym.replace("USDT", ""), command=lambda s=sym: self.add_symbol_value(s)).grid(row=i//10, column=i%10, padx=4, pady=4, sticky="ew")

        grid_card = ttk.Frame(parent, style="Card.TFrame", padding=12)
        grid_card.pack(fill=tk.BOTH, expand=True)
        ttk.Label(grid_card, text="Active tokens", style="Card.TLabel").pack(anchor="w", pady=(0, 8))
        canvas = tk.Canvas(grid_card, bg="#1e293b", highlightthickness=0)
        scroll = ttk.Scrollbar(grid_card, orient="vertical", command=canvas.yview)
        self.token_grid = ttk.Frame(canvas, style="Card.TFrame")
        self.token_grid.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0,0), window=self.token_grid, anchor="nw")
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

    def build_strategy(self, parent):
        self.section(parent, "Strategy", "TP/SL, trailing, RSI/ADX, VWAP and funding filters.")
        f = self.form(parent)
        self.add_entry(f, "take_profit_pct", "Take profit pct", 0)
        self.add_entry(f, "stop_loss_pct", "Stop loss pct", 1)
        self.add_bool(f, "trailing_stop_enabled", "Trailing stop enabled", 2)
        self.add_entry(f, "trailing_activation_pct", "Trailing activation pct", 3)
        self.add_entry(f, "trailing_distance_pct", "Trailing distance pct", 4)
        self.add_entry(f, "rsi_oversold", "RSI oversold", 0, 3)
        self.add_entry(f, "rsi_overbought", "RSI overbought", 1, 3)
        self.add_entry(f, "rsi_momentum_min", "RSI momentum min", 2, 3)
        self.add_entry(f, "adx_momentum", "ADX momentum", 3, 3)
        self.add_entry(f, "adx_min_entry", "ADX min entry", 4, 3)
        self.add_entry(f, "adx_weak", "ADX weak", 5, 3)
        self.add_entry(f, "adx_strong", "ADX strong", 6, 3)
        self.add_bool(f, "vwap_filter_enabled", "VWAP filter enabled", 7)
        self.add_entry(f, "vwap_max_deviation", "VWAP max deviation", 8)
        self.add_entry(f, "vwap_reduce_deviation", "VWAP reduce deviation", 9)
        self.add_bool(f, "funding_filter_enabled", "Funding filter enabled", 7, 3)
        self.add_entry(f, "funding_long_max", "Funding long max", 8, 3)
        self.add_entry(f, "funding_short_max", "Funding short max", 9, 3)
        self.add_entry(f, "funding_size_reduce", "Funding size reduce", 10, 3)

    def build_risk(self, parent):
        self.section(parent, "Risk", "Sizing, exposure, max positions, daily loss, cooldowns.")
        f = self.form(parent)
        self.add_bool(f, "use_risk_sizing", "Use risk sizing", 0)
        self.add_entry(f, "target_risk_pct", "Target risk pct", 1)
        self.add_entry(f, "min_risk_usdt", "Min risk USDT", 2)
        self.add_entry(f, "max_risk_usdt", "Max risk USDT", 3)
        self.add_entry(f, "max_portfolio_exposure", "Max portfolio exposure", 4)
        self.add_bool(f, "daily_loss_enabled", "Daily loss enabled", 5)
        self.add_entry(f, "daily_loss_limit_pct", "Daily loss limit pct", 6)
        self.add_entry(f, "trade_size_pct", "Trade size pct JSON", 0, 3, width=42)
        self.add_entry(f, "max_positions", "Max positions JSON", 1, 3, width=42)
        self.add_bool(f, "bear_filter_enabled", "Bear filter enabled", 2, 3)
        self.add_entry(f, "bear_rsi_long", "Bear RSI long", 3, 3)
        self.add_entry(f, "bear_size_factor", "Bear size factor", 4, 3)
        self.add_entry(f, "cooldown_candles", "Cooldown candles", 5, 3)
        self.add_entry(f, "stale_candles", "Stale candles", 6, 3)

    def build_telegram(self, parent):
        self.section(parent, "Telegram", "Open/close alerts, error alerts and heartbeats.")
        f = self.form(parent)
        self.add_bool(f, "telegram_enabled", "Telegram enabled", 0)
        self.add_entry(f, "telegram_token", "Telegram token", 1, width=58)
        self.add_entry(f, "telegram_chat_id", "Telegram chat ID", 2, width=28)
        self.add_entry(f, "telegram_heartbeat_hrs", "Heartbeat hours", 3)
        self.add_entry(f, "telegram_portfolio_heartbeat_hrs", "Portfolio heartbeat hours", 4)
        self.add_bool(f, "telegram_on_open", "Telegram on open", 5)
        self.add_bool(f, "telegram_on_close", "Telegram on close", 6)
        self.add_bool(f, "telegram_on_error", "Telegram on error", 7)

    def build_runtime(self, parent):
        self.section(parent, "Runtime + safety console", "Process controls and Binance-position commands are separated on purpose. Hover over any button for an explanation.")
        split = ttk.Frame(parent)
        split.pack(fill=tk.BOTH, expand=True)
        left = ttk.Frame(split, style="Card.TFrame", padding=14)
        left.pack(side=tk.LEFT, fill=tk.Y)
        right = ttk.Frame(split, style="Card.TFrame", padding=14)
        right.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=(12,0))

        ttk.Label(left, text="1) SERVER / DASHBOARD", style="Card.TLabel", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 4))
        self.tip(ttk.Button(left, text="▶ Start SERVER", command=self.start_server), "Starts bot_server.py for this folder only. Uses server_port from this folder's config_override.json, so Bot A and Bot B do not overlap if ports are different.").pack(fill=tk.X, pady=4)
        self.tip(ttk.Button(left, text="■ Stop SERVER", command=self.stop_server), "Stops only this folder's dashboard/API server. It does NOT close Binance positions and does NOT stop other bot folders.").pack(fill=tk.X, pady=4)
        self.tip(ttk.Button(left, text="🌐 Open Dashboard", command=self.open_dashboard), "Opens this bot's monitor-only dashboard using the configured server_port.").pack(fill=tk.X, pady=4)

        ttk.Separator(left).pack(fill=tk.X, pady=10)
        ttk.Label(left, text="2) BOT PROCESS", style="Card.TLabel", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 4))
        self.tip(ttk.Button(left, text="▶ Start BOT", command=self.start_bot), "Starts the trading engine for this folder with this folder's config. Does not touch any other bot instance.").pack(fill=tk.X, pady=4)
        self.tip(ttk.Button(left, text="■ Stop BOT PROCESS", command=self.stop_bot), "Stops the local Python bot process only. It does NOT close Binance positions by itself.").pack(fill=tk.X, pady=4)
        self.tip(ttk.Button(left, text="↻ Restart SERVER + BOT", command=self.restart_all), "Stops and restarts only this folder's server and bot process. Other folders/ports are not touched.").pack(fill=tk.X, pady=8)
        self.tip(ttk.Button(left, text="🧪 Open Backtester", command=self.start_backtester_manager), "Opens the local backtester manager from this folder.").pack(fill=tk.X, pady=4)

        ttk.Separator(left).pack(fill=tk.X, pady=10)
        ttk.Label(left, text="3) POSITION / SAFETY COMMANDS", style="Card.TLabel", font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(0, 4))
        self.tip(ttk.Button(left, text="🟡 SAFE STOP — no new entries", command=self.safe_stop_command), "Writes safe_stop flags. Bot should stop opening new positions, but existing positions remain managed by the bot.").pack(fill=tk.X, pady=4)
        self.tip(ttk.Button(left, text="🟠 SHUTDOWN AFTER FLAT", command=self.shutdown_after_flat_command), "No new entries. Bot should continue until all positions are flat, then stop/shut down.").pack(fill=tk.X, pady=4)
        self.tip(ttk.Button(left, text="🔴 CLOSE ALL POSITIONS NOW", command=self.close_all_command), "Dangerous live command: asks the bot to close all Binance positions/orders and activates safe stop. Watch Binance and logs after pressing.").pack(fill=tk.X, pady=4)
        self.tip(ttk.Button(left, text="🚨 EMERGENCY CLOSE ALL + STOP BOT", command=self.emergency_close_command), "Highest-risk command: writes emergency close flags, safe stop, shutdown-after-flat, then stops the local bot process after a short delay. Verify Binance manually.").pack(fill=tk.X, pady=4)
        self.tip(ttk.Button(left, text="✅ Clear stop/close flags", command=self.clear_runtime_stop_flags_manual), "Clears stuck safe_stop / close_all / emergency flags after you have verified Binance is safe. Use before a clean new session.").pack(fill=tk.X, pady=(8,4))

        ttk.Separator(left).pack(fill=tk.X, pady=10)
        self.runtime_status = ttk.Label(left, text="", style="Card.TLabel", justify="left", wraplength=290)
        self.runtime_status.pack(anchor="w", pady=6)

        log_bar = ttk.Frame(right, style="Card.TFrame")
        log_bar.pack(fill=tk.X)
        ttk.Label(log_bar, text="Live logs", style="Card.TLabel", font=("Segoe UI", 12, "bold")).pack(side=tk.LEFT)
        ttk.Button(log_bar, text="ALL", command=lambda: self.set_runtime_log_filter("ALL")).pack(side=tk.LEFT, padx=3)
        ttk.Button(log_bar, text="BOT", command=lambda: self.set_runtime_log_filter("BOT")).pack(side=tk.LEFT, padx=3)
        ttk.Button(log_bar, text="SERVER", command=lambda: self.set_runtime_log_filter("SERVER")).pack(side=tk.LEFT, padx=3)
        ttk.Button(log_bar, text="BACKTEST", command=lambda: self.set_runtime_log_filter("BACKTEST")).pack(side=tk.LEFT, padx=3)
        ttk.Button(log_bar, text="SYSTEM", command=lambda: self.set_runtime_log_filter("SYSTEM")).pack(side=tk.LEFT, padx=3)
        ttk.Button(log_bar, text="Refresh", command=self.refresh_runtime_log).pack(side=tk.RIGHT, padx=4)
        ttk.Button(log_bar, text="Clear view", command=self.clear_runtime_log_view).pack(side=tk.RIGHT, padx=4)

        self.runtime_log_text = tk.Text(right, wrap="none", font=("Consolas", 9), bg="#020617", fg="#e5e7eb", insertbackground="#e5e7eb")
        self.runtime_log_text.pack(fill=tk.BOTH, expand=True, pady=(10,0))

    def build_logs(self, parent):
        self.section(parent, "Bot log", "Tail of futures_bot log for current mode.")
        box = ttk.Frame(parent, style="Card.TFrame", padding=12)
        box.pack(fill=tk.BOTH, expand=True)
        ttk.Button(box, text="Refresh log", command=self.refresh_bot_log).pack(anchor="w")
        self.log_text = tk.Text(box, wrap="none", font=("Consolas", 9), bg="#020617", fg="#e5e7eb", insertbackground="#e5e7eb")
        self.log_text.pack(fill=tk.BOTH, expand=True, pady=8)

    def current_symbols(self):
        return list(self.cfg.get("symbols", []))

    def render_token_grid(self):
        if not hasattr(self, "token_grid"):
            return
        for child in self.token_grid.winfo_children():
            child.destroy()
        self.symbol_checks = {}
        symbols = self.current_symbols()
        for i, sym in enumerate(symbols):
            var = tk.BooleanVar(value=False)
            self.symbol_checks[sym] = var
            card = ttk.Frame(self.token_grid, style="Card.TFrame", padding=8)
            card.grid(row=i//5, column=i%5, sticky="ew", padx=6, pady=6)
            ttk.Checkbutton(card, variable=var, text=sym).pack(anchor="w")
            ttk.Label(card, text=sym.replace("USDT", ""), style="Card.TLabel", font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(4,0))
        for col in range(5):
            self.token_grid.grid_columnconfigure(col, weight=1)

    def add_symbol_value(self, sym):
        sym = str(sym or "").strip().upper()
        if not sym:
            return
        if not sym.endswith("USDT"):
            sym += "USDT"
        symbols = self.current_symbols()
        if sym not in symbols:
            symbols.append(sym)
            self.cfg["symbols"] = symbols
            self.render_token_grid()

    def add_symbol(self):
        sym = self.add_symbol_var.get().strip() if hasattr(self, "add_symbol_var") else ""
        if hasattr(self, "add_symbol_var"):
            self.add_symbol_var.set("")
        if not sym:
            sym = simpledialog.askstring("Add symbol", "Symbol, e.g. ENAUSDT")
        self.add_symbol_value(sym)

    def select_all_tokens(self):
        for v in self.symbol_checks.values():
            v.set(True)

    def clear_token_selection(self):
        for v in self.symbol_checks.values():
            v.set(False)

    def remove_selected_tokens(self):
        selected = [s for s, v in self.symbol_checks.items() if v.get()]
        if not selected:
            messagebox.showinfo("No selection", "Select one or more token squares first.")
            return
        if not messagebox.askyesno("Remove selected tokens", "Remove from active basket:\n\n" + ", ".join(selected)):
            return
        self.cfg["symbols"] = [s for s in self.current_symbols() if s not in selected]
        self.render_token_grid()

    def sort_symbols(self):
        self.cfg["symbols"] = sorted(self.current_symbols())
        self.render_token_grid()

    def load_vars_from_config(self):
        self.cfg = load_config()
        cfg = self.cfg
        for key, var in self.vars.items():
            val = cfg.get(key, DEFAULT_CONFIG.get(key, ""))
            if isinstance(var, tk.BooleanVar):
                var.set(bool(val))
            else:
                var.set(json.dumps(val) if isinstance(val, (dict, list)) else str(val))
        self.render_token_grid()
        self.refresh_status()

    def collect_config_from_ui(self) -> dict:
        cfg = dict(self.cfg)
        for key, var in self.vars.items():
            old = cfg.get(key, DEFAULT_CONFIG.get(key, ""))
            if isinstance(var, tk.BooleanVar):
                cfg[key] = bool(var.get())
                continue
            raw = var.get().strip()
            if isinstance(old, bool):
                cfg[key] = raw.lower() in ("1","true","yes","on")
            elif isinstance(old, int) and not isinstance(old, bool):
                try: cfg[key] = int(float(raw))
                except Exception: cfg[key] = old
            elif isinstance(old, float):
                try: cfg[key] = float(raw)
                except Exception: cfg[key] = old
            elif isinstance(old, (dict, list)):
                try: cfg[key] = json.loads(raw) if raw else old
                except Exception as e: raise ValueError(f"{key} must be valid JSON: {e}")
            else:
                cfg[key] = raw
        cfg["symbols"] = self.current_symbols()
        return cfg

    def save_from_ui(self):
        try:
            new_cfg = self.collect_config_from_ui()
            old_mode = self.cfg.get("testnet", True)
            new_mode = new_cfg.get("testnet", True)
            if old_mode != new_mode:
                pos = parse_open_positions_from_log(self.cfg)
                msg = "Changing LIVE/TESTNET will archive the current futures_bot.log and should be followed by SERVER+BOT restart.\n\n"
                if pos > 0:
                    msg += f"Old log shows open_pos={pos}. This may be stale from previous mode.\n"
                    msg += "This will NOT close Binance positions. Confirm Binance manually if needed.\n\n"
                msg += "Proceed with mode switch?"
                if not messagebox.askyesno("Confirm mode switch", msg):
                    self.vars["testnet"].set(old_mode)
                    return
                archived = archive_current_log("mode_switch")
                if archived:
                    try:
                        self.status_label.configure(text=f"Archived old log: {Path(archived).name}")
                    except Exception:
                        pass
            save_config(new_cfg)
            self.cfg = new_cfg
            self.refresh_status()
        except Exception as e:
            messagebox.showerror("Save failed", str(e))

    def reload_config(self):
        self.load_vars_from_config()

    def apply_mode_safely(self):
        self.save_from_ui()

    def safe_stop_command(self):
        cfg = update_control_flags(
            safe_stop_requested=True,
            safe_stop=True,
            close_all_now=False,
            emergency_close_all=False,
            shutdown_after_flat=False,
        )
        self.cfg = cfg
        self.load_vars_from_config()
        self.refresh_status()
        append_process_log("bot_process.log", "[CONTROL] SAFE STOP requested")
        messagebox.showinfo("Safe stop", "Safe stop requested: no new entries, existing positions stay managed.")

    def close_all_command(self):
        if not messagebox.askyesno("Close all now", "Close all Binance positions/orders and pause new entries?"):
            return
        cfg = update_control_flags(
            close_all_now=True,
            safe_stop_requested=True,
            safe_stop=True,
            emergency_close_all=False,
            shutdown_after_flat=False,
        )
        self.cfg = cfg
        self.load_vars_from_config()
        self.refresh_status()
        append_process_log("bot_process.log", "[CONTROL] CLOSE ALL NOW requested")
        messagebox.showinfo("Close all", "close_all_now + safe_stop written. Watch Binance and logs.")

    def emergency_close_command(self):
        if not messagebox.askyesno("EMERGENCY CLOSE ALL", "Emergency close all + safe stop + shutdown after flat + stop local BOT process. Proceed?"):
            return
        cfg = update_control_flags(
            emergency_close_all=True,
            close_all_now=True,
            safe_stop_requested=True,
            safe_stop=True,
            shutdown_after_flat=True,
        )
        self.cfg = cfg
        self.load_vars_from_config()
        self.refresh_status()
        append_process_log("bot_process.log", "[CONTROL] EMERGENCY CLOSE ALL requested")
        try:
            self.after(3500, self.stop_bot)
        except Exception:
            self.stop_bot()
        messagebox.showwarning("Emergency sent", "Emergency flags written. Local BOT will stop shortly. Verify Binance manually.")

    def shutdown_after_flat_command(self):
        cfg = update_control_flags(
            shutdown_after_flat=True,
            safe_stop_requested=True,
            safe_stop=True,
            close_all_now=False,
            emergency_close_all=False,
        )
        self.cfg = cfg
        self.load_vars_from_config()
        self.refresh_status()
        append_process_log("bot_process.log", "[CONTROL] SHUTDOWN AFTER FLAT requested")
        messagebox.showinfo("Shutdown after flat", "No new entries; bot should shut down after flat.")


    def clear_runtime_stop_flags_manual(self):
        msg = (
            "Clear safe_stop, close_all, emergency_close_all and shutdown_after_flat flags?\n\n"
            "Only do this after you verified Binance positions/orders are safe."
        )
        if not messagebox.askyesno("Clear runtime stop/close flags", msg):
            return
        self.clear_runtime_stop_flags()
        self.load_vars_from_config()
        self.refresh_status()
        self.refresh_runtime_log()
        messagebox.showinfo("Flags cleared", "Runtime stop/close flags were cleared in config_override.json.")

    def command_flag(self, key):
        self.save_from_ui()
        cfg = load_config()
        cfg[key] = True
        save_config(cfg)
        self.cfg = cfg
        self.refresh_status()
        messagebox.showinfo("Command sent", f"{key}=true written to config_override.json")

    def popen_hidden(self, file: Path, log_name: str, env=None):
        si, flags = startupinfo_no_window()
        log_path = PROCESS_LOG_DIR / log_name
        fh = open(log_path, "a", encoding="utf-8", errors="ignore")
        fh.write("\n\n" + "="*80 + f"\nSTART {file.name} {time.strftime('%Y-%m-%d %H:%M:%S')}\n" + "="*80 + "\n")
        fh.flush()
        append_process_log(log_name, f"[LAUNCHER] starting {file.name} with {apex_python_exe()}")
        child_env = os.environ.copy()
        if env:
            child_env.update(env)
        child_env["APEX_BASE_DIR"] = str(ROOT)
        child_env["PYTHONPATH"] = str(INTERNAL_DIR) + os.pathsep + str(ROOT) + os.pathsep + child_env.get("PYTHONPATH", "")

        proc = subprocess.Popen(
            [apex_python_exe(), str(file)],
            cwd=str(ROOT),
            stdout=fh,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            startupinfo=si,
            creationflags=flags,
            env=child_env,
        )
        return proc, fh

    def start_server(self):
        self.save_from_ui()
        if not SERVER_FILE.exists():
            messagebox.showerror("Missing file", f"Missing {SERVER_FILE.name}")
            return
        if self.server_proc and self.server_proc.poll() is None:
            return
        try:
            env = os.environ.copy()
            env["APEX_SERVER_PORT"] = str(server_port_from_config(self.cfg))
            self.server_proc, self.server_log_handle = self.popen_hidden(SERVER_FILE, "server_process.log", env=env)
            append_process_log("server_process.log", f"[LAUNCHER] SERVER pid={self.server_proc.pid} port={server_port_from_config(self.cfg)}")
        except Exception as e:
            append_process_log("server_process.log", f"[LAUNCHER] SERVER start failed: {e}")
            messagebox.showerror("SERVER start failed", str(e))
        self.refresh_status()

    def stop_server(self):
        append_process_log("server_process.log", "[LAUNCHER] Stop SERVER requested")

        if self.server_proc and self.server_proc.poll() is None:
            try:
                self.server_proc.terminate()
                time.sleep(1)
                if self.server_proc.poll() is None:
                    self.server_proc.kill()
                append_process_log("server_process.log", "[LAUNCHER] tracked SERVER process stopped")
            except Exception as e:
                append_process_log("server_process.log", f"[LAUNCHER] tracked SERVER stop failed: {e}")

        kill_python_script_process(SERVER_FILE, "SERVER")

        self.server_proc = None
        try:
            if self.server_log_handle:
                self.server_log_handle.flush()
                self.server_log_handle.close()
        except Exception:
            pass
        self.server_log_handle = None
        self.refresh_status()
        self.refresh_runtime_log()

    def clear_runtime_stop_flags(self):
        try:
            cfg = load_config()
            changed = False
            for k in ["safe_stop_requested", "safe_stop", "close_all_now", "emergency_close_all", "shutdown_after_flat", "close_selected_now"]:
                if cfg.get(k) is True:
                    cfg[k] = False
                    changed = True
            if changed:
                save_config(cfg)
                self.cfg = cfg
                append_process_log("bot_process.log", "[LAUNCHER] cleared stuck runtime stop/close flags before normal start")
        except Exception as e:
            append_process_log("bot_process.log", f"[LAUNCHER] could not clear runtime flags: {e}")

    def start_bot(self):
        self.save_from_ui()
        # IMPORTANT: do not clear safe_stop/close_all/emergency flags here.
        if not ENGINE_FILE.exists():
            messagebox.showerror("Missing file", f"Missing {ENGINE_FILE.name}")
            return
        if self.bot_proc and self.bot_proc.poll() is None:
            return
        try:
            self.bot_proc, self.bot_log_handle = self.popen_hidden(ENGINE_FILE, "bot_process.log")
            append_process_log("bot_process.log", f"[LAUNCHER] BOT pid={self.bot_proc.pid}")
        except Exception as e:
            append_process_log("bot_process.log", f"[LAUNCHER] BOT start failed: {e}")
            messagebox.showerror("BOT start failed", str(e))
        self.refresh_status()

    def stop_bot(self):
        append_process_log("bot_process.log", "[LAUNCHER] Stop BOT requested")

        if self.bot_proc and self.bot_proc.poll() is None:
            try:
                self.bot_proc.terminate()
                time.sleep(1)
                if self.bot_proc.poll() is None:
                    self.bot_proc.kill()
                append_process_log("bot_process.log", "[LAUNCHER] tracked BOT process stopped")
            except Exception as e:
                append_process_log("bot_process.log", f"[LAUNCHER] tracked BOT stop failed: {e}")

        kill_python_script_process(ENGINE_FILE, "BOT")

        self.bot_proc = None
        try:
            if self.bot_log_handle:
                self.bot_log_handle.flush()
                self.bot_log_handle.close()
        except Exception:
            pass
        self.bot_log_handle = None
        self.refresh_status()
        self.refresh_runtime_log()

    def restart_all(self):
        self.stop_bot()
        self.stop_server()
        self.start_server()
        self.start_bot()

    def start_backtester_manager(self):
        if not BACKTESTER_MANAGER_FILE.exists():
            messagebox.showerror("Backtester not installed", "apex_backtester_manager_v3.py not found.\n\nRun install_v3_backtester_manager.py first.")
            return
        try:
            si, flags = startupinfo_no_window()
            env = os.environ.copy()
            env["APEX_BASE_DIR"] = str(ROOT)
            env["PYTHONPATH"] = str(INTERNAL_DIR) + os.pathsep + str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
            subprocess.Popen([apex_python_exe(), str(BACKTESTER_MANAGER_FILE)], cwd=str(ROOT), stdin=subprocess.DEVNULL, startupinfo=si, creationflags=flags, env=env)
        except Exception as e:
            messagebox.showerror("Backtester launch failed", str(e))

    def open_dashboard(self):
        webbrowser.open(dashboard_url_from_config(self.cfg))

    def status_for_proc(self, proc):
        if proc is None:
            return "stopped"
        code = proc.poll()
        if code is None:
            return "running"
        return f"crashed/ended ({code})" if code != 0 else "stopped"

    def refresh_status(self):
        mode = mode_name(self.cfg)
        pos = parse_open_positions_from_log(self.cfg)
        dash_url = dashboard_url_from_config(self.cfg)
        self.mode_label.configure(text=f"MODE: {mode}", style="Live.TLabel" if mode == "LIVE" else "Test.TLabel")
        self.status_label.configure(text=f"Config: {CONFIG_FILE.name} · Port: {server_port_from_config(self.cfg)} · Log: {mode_log_path(self.cfg).name} · Open positions from log: {pos}")

        server = self.status_for_proc(self.server_proc)
        bot = self.status_for_proc(self.bot_proc)

        try:
            bot_running = (self.bot_proc is not None and self.bot_proc.poll() is None)
            server_running = (self.server_proc is not None and self.server_proc.poll() is None)
            if self.bot_dot_label:
                self.bot_dot_label.configure(foreground="#22c55e" if bot_running else "#ef4444")
            if self.server_dot_label:
                self.server_dot_label.configure(foreground="#22c55e" if server_running else "#ef4444")
        except Exception:
            pass

        if hasattr(self, "runtime_status"):
            self.runtime_status.configure(text=f"SERVER: {server}\nBOT: {bot}\nMode: {mode}\nPort: {server_port_from_config(self.cfg)}\nDashboard: {dash_url}")

    def set_runtime_log_filter(self, value):
        self.runtime_log_filter.set(value)
        self.runtime_log_paused = False
        self.refresh_runtime_log()

    def clear_runtime_log_view(self):
        self.runtime_log_paused = True
        if self.runtime_log_text:
            self.runtime_log_text.delete("1.0", tk.END)

    def _best_bot_log_path(self):
        candidates = [
            mode_log_path(self.cfg),
            LOG_FILE,
            LOG_TESTNET,
            LOG_LIVE,
            PROCESS_LOG_DIR / "bot_process.log",
        ]
        existing = [p for p in candidates if Path(p).exists()]
        if not existing:
            return mode_log_path(self.cfg)
        return max(existing, key=lambda p: Path(p).stat().st_mtime)

    def _best_server_log_path(self):
        candidates = [
            PROCESS_LOG_DIR / "server_process.log",
            ROOT / "server.log",
            ROOT / "bot_server.log",
        ]
        existing = [p for p in candidates if Path(p).exists()]
        if not existing:
            return PROCESS_LOG_DIR / "server_process.log"
        return max(existing, key=lambda p: Path(p).stat().st_mtime)

    def refresh_runtime_log(self):
        if not self.runtime_log_text:
            return
        if getattr(self, "runtime_log_paused", False):
            return

        try:
            selected = self.runtime_log_filter.get()
        except Exception:
            selected = "BOT"

        parts = []

        def add_log(title, path, chars=60000):
            p = Path(path)
            parts.append("\n\n===== " + title + " =====\n")
            parts.append("FILE: " + str(p) + "\n\n")
            if p.exists():
                txt = read_tail(p, chars)
                parts.append(txt if txt else "(empty log)\n")
            else:
                parts.append("(missing log)\n")

        if selected == "ALL":
            add_log("BOT", self._best_bot_log_path(), 70000)
            add_log("SERVER", self._best_server_log_path(), 40000)
            add_log("SYSTEM", PROCESS_LOG_DIR / "bot_process.log", 40000)
            add_log("BACKTEST", BACKTEST_RESULT_TXT, 40000)
        elif selected == "BOT":
            add_log("BOT", self._best_bot_log_path(), 90000)
        elif selected == "SERVER":
            add_log("SERVER", self._best_server_log_path(), 70000)
        elif selected == "SYSTEM":
            add_log("SYSTEM", PROCESS_LOG_DIR / "bot_process.log", 70000)
        elif selected == "BACKTEST":
            add_log("BACKTEST", BACKTEST_RESULT_TXT, 90000)
        else:
            add_log("BOT", self._best_bot_log_path(), 90000)

        self.runtime_log_text.delete("1.0", tk.END)
        self.runtime_log_text.insert(tk.END, "".join(parts))
        self.runtime_log_text.see(tk.END)

    def refresh_bot_log(self):
        if not self.log_text:
            return
        self.log_text.delete("1.0", tk.END)
        path = self._best_bot_log_path() if hasattr(self, "_best_bot_log_path") else mode_log_path(self.cfg)
        self.log_text.insert(tk.END, read_tail(path, 90000) or "(no bot log yet)\n")
        self.log_text.see(tk.END)

    def periodic_refresh(self):
        try:
            self.refresh_status()
            try:
                selected_text = self.nb.tab(self.nb.select(), "text")
            except Exception:
                selected_text = ""
            if self.runtime_log_text and "Runtime" in selected_text:
                self.refresh_runtime_log()
        except Exception:
            pass
        self.after(3000, self.periodic_refresh)

if __name__ == "__main__":
    ApexControlCenter().mainloop()
