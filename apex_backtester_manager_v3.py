
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox, filedialog


try:
    from runtime_paths import BASE_DIR as ROOT, BACKTEST_FILE, BACKTEST_DIR, env_for_child
except Exception:
    ROOT = Path(__file__).resolve().parent
    BACKTEST_FILE = ROOT / "backtest_results.json"
    BACKTEST_DIR = ROOT / "backtest_results"
    def env_for_child(extra=None):
        env = os.environ.copy()
        if extra:
            env.update(extra)
        return env
RESULT_DIR = BACKTEST_DIR
RESULT_DIR.mkdir(exist_ok=True)

LATEST_TXT = RESULT_DIR / "latest_backtest.txt"
LATEST_JSON = RESULT_DIR / "latest_backtest.json"

CANDIDATE_BACKTESTERS = [
    "apex_backtester_v2.py",
    "apex_backtester.py",
    "backtester.py",
    "apex_backtest.py",
    "backtest.py",
]


def find_backtester() -> Path | None:
    for name in CANDIDATE_BACKTESTERS:
        p = ROOT / name
        if p.exists():
            return p
    py_files = sorted(ROOT.glob("*backtest*.py"))
    return py_files[0] if py_files else None


def startupinfo_no_window():
    if os.name != "nt":
        return None, 0
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return si, flags


class BacktesterManager(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("APEX Backtester Manager v3")
        self.geometry("1180x760")
        self.minsize(980, 600)

        self.backtester_path = find_backtester()
        self.proc = None
        self.running = False

        self.days_var = tk.StringVar(value="60")
        self.tokens_var = tk.StringVar(value="FETUSDT,CRVUSDT,ETHFIUSDT,RENDERUSDT,IPUSDT,ENAUSDT,THEUSDT,TIAUSDT,AVNTUSDT,RUNEUSDT")
        self.balance_var = tk.StringVar(value="5000")
        self.chart_var = tk.BooleanVar(value=False)
        self.extra_args_var = tk.StringVar(value="")

        self.setup_style()
        self.build_ui()
        self.refresh_latest()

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
        style.configure("Sub.TLabel", background="#0f172a", foreground="#94a3b8")
        style.configure("Good.TLabel", background="#0f172a", foreground="#22c55e", font=("Segoe UI", 10, "bold"))
        style.configure("Warn.TLabel", background="#0f172a", foreground="#f59e0b", font=("Segoe UI", 10, "bold"))
        style.configure("Bad.TLabel", background="#0f172a", foreground="#ef4444", font=("Segoe UI", 10, "bold"))
        style.configure("TButton", padding=(10, 6), font=("Segoe UI", 10))
        style.configure("TEntry", fieldbackground="#ffffff")

    def build_ui(self):
        header = ttk.Frame(self, padding=(14, 12))
        header.pack(fill=tk.X)

        left = ttk.Frame(header)
        left.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(left, text="APEX Backtester Manager v3", style="Header.TLabel").pack(anchor="w")
        ttk.Label(left, text="Runs existing backtester · saves latest result for dashboard", style="Sub.TLabel").pack(anchor="w")

        self.status_label = ttk.Label(header, text="", style="Warn.TLabel")
        self.status_label.pack(side=tk.RIGHT)

        config = ttk.Frame(self, style="Card.TFrame", padding=12)
        config.pack(fill=tk.X, padx=14, pady=(0, 12))

        ttk.Label(config, text="Backtester script", style="Card.TLabel").grid(row=0, column=0, sticky="w", padx=8, pady=5)
        self.script_label = ttk.Label(config, text=str(self.backtester_path.name if self.backtester_path else "NOT FOUND"), style="Card.TLabel")
        self.script_label.grid(row=0, column=1, sticky="w", padx=8, pady=5)
        ttk.Button(config, text="Choose...", command=self.choose_script).grid(row=0, column=2, sticky="w", padx=8, pady=5)

        ttk.Label(config, text="Days", style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=8, pady=5)
        ttk.Entry(config, textvariable=self.days_var, width=12).grid(row=1, column=1, sticky="w", padx=8, pady=5)

        ttk.Label(config, text="Starting balance", style="Card.TLabel").grid(row=1, column=2, sticky="w", padx=8, pady=5)
        ttk.Entry(config, textvariable=self.balance_var, width=14).grid(row=1, column=3, sticky="w", padx=8, pady=5)

        ttk.Checkbutton(config, text="Chart ON", variable=self.chart_var).grid(row=1, column=4, sticky="w", padx=8, pady=5)

        ttk.Label(config, text="Tokens CSV", style="Card.TLabel").grid(row=2, column=0, sticky="w", padx=8, pady=5)
        ttk.Entry(config, textvariable=self.tokens_var, width=90).grid(row=2, column=1, columnspan=5, sticky="ew", padx=8, pady=5)

        ttk.Label(config, text="Extra args", style="Card.TLabel").grid(row=3, column=0, sticky="w", padx=8, pady=5)
        ttk.Entry(config, textvariable=self.extra_args_var, width=90).grid(row=3, column=1, columnspan=5, sticky="ew", padx=8, pady=5)

        buttons = ttk.Frame(self, padding=(14, 0, 14, 10))
        buttons.pack(fill=tk.X)

        ttk.Button(buttons, text="▶ Run Backtest", command=self.run_backtest).pack(side=tk.LEFT, padx=4)
        ttk.Button(buttons, text="■ Stop", command=self.stop_backtest).pack(side=tk.LEFT, padx=4)
        ttk.Button(buttons, text="Refresh Latest", command=self.refresh_latest).pack(side=tk.LEFT, padx=4)
        ttk.Button(buttons, text="Open Results Folder", command=self.open_results_folder).pack(side=tk.RIGHT, padx=4)

        main = ttk.Frame(self, style="Card.TFrame", padding=12)
        main.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 14))

        self.output = tk.Text(main, wrap="none", font=("Consolas", 9), bg="#020617", fg="#e5e7eb", insertbackground="#e5e7eb")
        self.output.pack(fill=tk.BOTH, expand=True)

        self.update_status()

    def choose_script(self):
        p = filedialog.askopenfilename(
            title="Choose backtester script",
            initialdir=str(ROOT),
            filetypes=[("Python files", "*.py"), ("All files", "*.*")]
        )
        if p:
            self.backtester_path = Path(p)
            self.script_label.configure(text=self.backtester_path.name)
            self.update_status()

    def build_command(self):
        if not self.backtester_path or not self.backtester_path.exists():
            raise RuntimeError("Backtester script not found. Choose a backtester .py file.")

        cmd = [sys.executable, str(self.backtester_path)]

        # Try common optional flags. If your existing script ignores/doesn't support these,
        # use Extra args field or adjust later after we see its CLI.
        days = self.days_var.get().strip()
        balance = self.balance_var.get().strip()
        tokens = self.tokens_var.get().strip()
        chart = self.chart_var.get()

        if days:
            cmd += ["--days", days]
        if balance:
            cmd += ["--balance", balance]
        if tokens:
            token_list = [s.strip().upper() for s in tokens.replace(",", " ").split() if s.strip()]
            if token_list:
                cmd += ["--symbols"] + token_list
        if not chart:
            cmd += ["--no-chart"]

        # Force canonical per-instance result output for dashboard/server integration.
        cmd += ["--out-json", str(BACKTEST_FILE)]

        extra = self.extra_args_var.get().strip()
        if extra:
            cmd += extra.split()

        return cmd

    def run_backtest(self):
        if self.proc and self.proc.poll() is None:
            messagebox.showinfo("Running", "Backtest is already running.")
            return

        try:
            cmd = self.build_command()
        except Exception as e:
            messagebox.showerror("Backtester", str(e))
            return

        self.output.delete("1.0", tk.END)
        self.output.insert(tk.END, "Running:\n" + " ".join(cmd) + "\n\n")

        si, flags = startupinfo_no_window()

        try:
            self.proc = subprocess.Popen(
                cmd,
                cwd=str(ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                startupinfo=si,
                creationflags=flags,
                env=env_for_child(),
            )
            self.running = True
            self.update_status()
            self.after(200, self.poll_process)
        except Exception as e:
            messagebox.showerror("Run failed", str(e))
            self.proc = None
            self.running = False
            self.update_status()

    def poll_process(self):
        if not self.proc:
            self.running = False
            self.update_status()
            return

        try:
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    break
                self.output.insert(tk.END, line)
                self.output.see(tk.END)
        except Exception:
            pass

        if self.proc.poll() is None:
            self.after(200, self.poll_process)
            return

        code = self.proc.poll()
        self.output.insert(tk.END, f"\n\nBacktest process ended with code {code}\n")
        self.output.see(tk.END)

        text = self.output.get("1.0", tk.END)
        LATEST_TXT.write_text(text, encoding="utf-8")
        # Prefer the structured report exported by backtester.py. Fall back to text parsing only if needed.
        summary = None
        try:
            if BACKTEST_FILE.exists():
                summary = json.loads(BACKTEST_FILE.read_text(encoding="utf-8-sig"))
                summary["manager_exit_code"] = code
                summary["raw_text_file"] = str(LATEST_TXT)
        except Exception:
            summary = None
        if not summary:
            summary = self.parse_summary(text, code)
        LATEST_JSON.write_text(json.dumps(summary, indent=2), encoding="utf-8")

        self.running = False
        self.update_status()
        messagebox.showinfo("Backtest finished", f"Saved:\n{LATEST_TXT}\n{LATEST_JSON}")

    def parse_summary(self, text: str, code: int) -> dict:
        # Generic parser that works even before we know exact backtester format.
        summary = {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "exit_code": code,
            "script": str(self.backtester_path.name if self.backtester_path else ""),
            "days": self.days_var.get(),
            "balance": self.balance_var.get(),
            "symbols": [s.strip().upper() for s in self.tokens_var.get().split(",") if s.strip()],
            "chart": bool(self.chart_var.get()),
            "raw_text_file": str(LATEST_TXT),
            "metrics": {},
            "tail": text[-5000:],
        }

        patterns = {
            "final_balance": r"(?:final balance|ending balance|equity)[^0-9\\-+]*([\\-+]?[0-9]+(?:\\.[0-9]+)?)",
            "total_pnl": r"(?:total pnl|pnl|profit)[^0-9\\-+]*([\\-+]?[0-9]+(?:\\.[0-9]+)?)",
            "win_rate": r"(?:win rate|winrate)[^0-9]*([0-9]+(?:\\.[0-9]+)?)",
            "trades": r"(?:trades|total trades)[^0-9]*([0-9]+)",
            "max_drawdown": r"(?:drawdown|max dd|max_drawdown)[^0-9\\-+]*([\\-+]?[0-9]+(?:\\.[0-9]+)?)",
        }

        lower = text.lower()
        for key, pat in patterns.items():
            m = re.search(pat, lower, flags=re.I)
            if m:
                try:
                    val = float(m.group(1))
                    if key == "trades":
                        val = int(val)
                    summary["metrics"][key] = val
                except Exception:
                    summary["metrics"][key] = m.group(1)

        return summary

    def stop_backtest(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            time.sleep(0.5)
            if self.proc.poll() is None:
                self.proc.kill()
        self.running = False
        self.update_status()

    def refresh_latest(self):
        self.output.delete("1.0", tk.END)
        if LATEST_TXT.exists():
            self.output.insert(tk.END, LATEST_TXT.read_text(encoding="utf-8", errors="ignore"))
            self.output.see(tk.END)
        else:
            self.output.insert(tk.END, "No latest_backtest.txt yet.\nRun a backtest first.\n")
        self.update_status()

    def open_results_folder(self):
        try:
            os.startfile(str(RESULT_DIR))
        except Exception:
            messagebox.showinfo("Folder", str(RESULT_DIR))

    def update_status(self):
        if self.running:
            self.status_label.configure(text="RUNNING", style="Warn.TLabel")
        elif self.backtester_path and self.backtester_path.exists():
            self.status_label.configure(text=f"READY: {self.backtester_path.name}", style="Good.TLabel")
        else:
            self.status_label.configure(text="BACKTESTER NOT FOUND", style="Bad.TLabel")


if __name__ == "__main__":
    BacktesterManager().mainloop()
