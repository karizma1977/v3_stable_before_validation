
from __future__ import annotations

import json
import time
import urllib.request
import urllib.error
from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox


ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config_override.json"

def _server_url() -> str:
    try:
        import json
        if CONFIG_FILE.exists():
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
            return f"http://127.0.0.1:{int(cfg.get('server_port', 5010))}"
    except Exception:
        pass
    return "http://127.0.0.1:5010"

SERVER_URL = _server_url()
STATUS_URL = SERVER_URL + "/status"


def load_config() -> dict:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_config(cfg: dict) -> None:
    backup_dir = ROOT / "config_backups"
    backup_dir.mkdir(exist_ok=True)
    if CONFIG_FILE.exists():
        ts = time.strftime("%Y%m%d_%H%M%S")
        backup = backup_dir / f"config_override.position_manager.{ts}.json"
        backup.write_text(CONFIG_FILE.read_text(encoding="utf-8", errors="ignore"), encoding="utf-8")
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def fetch_status() -> dict:
    req = urllib.request.Request(STATUS_URL, headers={"User-Agent": "APEX-Position-Manager-v3"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


class PositionManager(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("APEX Position Manager v3")
        self.geometry("1120x700")
        self.minsize(940, 560)

        self.positions = []
        self.last_status = {}
        self.auto_refresh = tk.BooleanVar(value=True)

        self.setup_style()
        self.build_ui()
        self.refresh_positions()
        self.periodic()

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
        style.configure("Bad.TLabel", background="#0f172a", foreground="#ef4444", font=("Segoe UI", 10, "bold"))
        style.configure("Warn.TLabel", background="#0f172a", foreground="#f59e0b", font=("Segoe UI", 10, "bold"))
        style.configure("TButton", padding=(10, 6), font=("Segoe UI", 10))
        style.configure("Treeview", rowheight=28, font=("Consolas", 10))
        style.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"))

    def build_ui(self):
        header = ttk.Frame(self, padding=(14, 12))
        header.pack(fill=tk.X)

        left = ttk.Frame(header)
        left.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(left, text="APEX Position Manager v3", style="Header.TLabel").pack(anchor="w")
        ttk.Label(left, text="Reads v3 server /status · writes commands to config_override.json", style="Sub.TLabel").pack(anchor="w")

        self.status_label = ttk.Label(header, text="checking...", style="Warn.TLabel")
        self.status_label.pack(side=tk.RIGHT)

        toolbar = ttk.Frame(self, padding=(14, 0, 14, 10))
        toolbar.pack(fill=tk.X)

        ttk.Button(toolbar, text="Refresh", command=self.refresh_positions).pack(side=tk.LEFT, padx=4)
        ttk.Checkbutton(toolbar, text="Auto refresh", variable=self.auto_refresh).pack(side=tk.LEFT, padx=10)

        ttk.Button(toolbar, text="🟡 Safe Stop", command=self.safe_stop).pack(side=tk.RIGHT, padx=4)
        ttk.Button(toolbar, text="🔴 Close Selected", command=self.close_selected).pack(side=tk.RIGHT, padx=4)
        ttk.Button(toolbar, text="🚨 Emergency Close All", command=self.emergency_close_all).pack(side=tk.RIGHT, padx=4)

        table_frame = ttk.Frame(self, style="Card.TFrame", padding=12)
        table_frame.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 10))

        columns = ("symbol", "direction", "qty", "entry", "price", "pnl_pct", "unreal", "sl", "tp", "label")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="extended")

        headings = {
            "symbol": "Symbol",
            "direction": "Side",
            "qty": "Qty",
            "entry": "Entry",
            "price": "Mark",
            "pnl_pct": "PnL %",
            "unreal": "Unreal USDT",
            "sl": "SL",
            "tp": "TP",
            "label": "Label",
        }

        widths = {
            "symbol": 110,
            "direction": 80,
            "qty": 110,
            "entry": 110,
            "price": 110,
            "pnl_pct": 90,
            "unreal": 120,
            "sl": 110,
            "tp": 110,
            "label": 160,
        }

        for col in columns:
            self.tree.heading(col, text=headings[col])
            self.tree.column(col, width=widths[col], anchor="center")

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.configure(yscrollcommand=scroll.set)

        bottom = ttk.Frame(self, padding=(14, 0, 14, 12))
        bottom.pack(fill=tk.X)

        self.detail_label = ttk.Label(bottom, text="", style="Sub.TLabel")
        self.detail_label.pack(side=tk.LEFT)

        ttk.Label(
            bottom,
            text="Close Selected writes market_close_selected_symbols + close_selected_now + safe_stop.",
            style="Sub.TLabel",
        ).pack(side=tk.RIGHT)

    def normalize_positions(self, status: dict) -> list[dict]:
        pos = status.get("positions", [])
        if isinstance(pos, dict):
            pos = list(pos.values())
        if not isinstance(pos, list):
            pos = []
        return [p for p in pos if isinstance(p, dict)]

    def refresh_positions(self):
        try:
            status = fetch_status()
            self.last_status = status
            self.positions = self.normalize_positions(status)

            self.tree.delete(*self.tree.get_children())

            for i, p in enumerate(self.positions):
                sym = p.get("symbol", "")
                side = p.get("direction", p.get("side", ""))
                qty = p.get("qty", p.get("amount", ""))
                entry = p.get("entry", "")
                price = p.get("price", p.get("mark", ""))
                pnl_pct = p.get("pnl_pct", p.get("pnl", ""))
                unreal = p.get("unreal_usdt", p.get("unreal", ""))
                sl = p.get("sl", "")
                tp = p.get("tp", "")
                label = p.get("label", "")

                values = (
                    sym,
                    side,
                    self.fmt(qty),
                    self.fmt(entry),
                    self.fmt(price),
                    self.fmt(pnl_pct),
                    self.fmt(unreal),
                    self.fmt(sl),
                    self.fmt(tp),
                    label,
                )

                self.tree.insert("", tk.END, iid=str(i), values=values)

            mode = "TESTNET" if status.get("testnet", True) else "LIVE"
            open_pos = status.get("open_pos", len(self.positions))
            wallet = status.get("wallet", status.get("balance", 0))
            self.status_label.configure(text=f"{mode} · open_pos={open_pos} · wallet={self.fmt(wallet)}", style="Good.TLabel")
            self.detail_label.configure(text=f"Server OK: {STATUS_URL} · positions shown: {len(self.positions)}")

        except urllib.error.URLError as e:
            self.status_label.configure(text="SERVER OFFLINE", style="Bad.TLabel")
            self.detail_label.configure(text=f"Cannot reach {STATUS_URL}. Start SERVER first. {e}")
        except Exception as e:
            self.status_label.configure(text="ERROR", style="Bad.TLabel")
            self.detail_label.configure(text=str(e))

    def fmt(self, x):
        try:
            if x is None or x == "":
                return ""
            f = float(x)
            if abs(f) >= 100:
                return f"{f:.2f}"
            if abs(f) >= 1:
                return f"{f:.4f}"
            return f"{f:.6f}"
        except Exception:
            return str(x)

    def selected_symbols(self) -> list[str]:
        syms = []
        for iid in self.tree.selection():
            try:
                p = self.positions[int(iid)]
                sym = str(p.get("symbol", "")).upper().strip()
                if sym and sym not in syms:
                    syms.append(sym)
            except Exception:
                pass
        return syms

    def write_flags(self, updates: dict):
        cfg = load_config()
        cfg.update(updates)
        save_config(cfg)
        self.detail_label.configure(text="Command written to config_override.json. Watch bot logs and Binance.")

    def safe_stop(self):
        if not messagebox.askyesno("Safe Stop", "Stop new entries but keep managing existing positions?"):
            return
        self.write_flags({
            "safe_stop_requested": True,
            "safe_stop": True,
            "close_all_now": False,
            "emergency_close_all": False,
            "shutdown_after_flat": False,
        })

    def close_selected(self):
        syms = self.selected_symbols()
        if not syms:
            messagebox.showinfo("No selection", "Select one or more positions first.")
            return

        if not messagebox.askyesno(
            "Close selected",
            "Request MARKET close for selected symbols?\n\n" + ", ".join(syms)
        ):
            return

        self.write_flags({
            "close_selected_symbols": syms,
            "market_close_selected_symbols": syms,
            "close_selected_now": True,
            "safe_stop_requested": True,
            "safe_stop": True,
        })

    def emergency_close_all(self):
        if not messagebox.askyesno(
            "EMERGENCY CLOSE ALL",
            "Write emergency close flags for ALL positions/orders?\n\nVerify Binance manually after this."
        ):
            return

        self.write_flags({
            "emergency_close_all": True,
            "close_all_now": True,
            "safe_stop_requested": True,
            "safe_stop": True,
            "shutdown_after_flat": True,
        })

    def periodic(self):
        if self.auto_refresh.get():
            self.refresh_positions()
        self.after(3000, self.periodic)


if __name__ == "__main__":
    PositionManager().mainloop()
