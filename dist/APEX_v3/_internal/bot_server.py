"""
Bot Server — bot_server.py
===========================
Small Flask server that runs alongside the trading bot.
Reads futures_bot.log every 2 seconds and serves data to the control panel.

Install:
    pip install flask flask-cors

Run (in a separate terminal, same folder as futures_bot.log):
    python bot_server.py

Endpoints:
    GET /status          — full bot state (wallet, positions, trades, equity, scans)
    GET /token/<symbol>  — last scan result for one token (dot color + description)
    GET /health          — simple ping to check server is running
"""

import os
import re
import json
import math
import time
import threading
import subprocess
import sys
import signal
import urllib.request
import urllib.error
import ssl
from datetime import datetime
from pathlib import Path

from runtime_paths import (
    BASE_DIR, CONFIG_FILE, CONTROL_FILE, RUNTIME_STATUS_FILE, BACKTEST_FILE,
    CONFIG_BACKUP_DIR, PROCESS_LOG_DIR, server_port,
)

from flask import Flask, jsonify, request, send_from_directory, Response
from flask_cors import CORS
from apex_order_guard import cleanup_protective_orders, calc_tp_sl_usd_for_position


# Optional: live price fetching from Binance
try:
    from binance.client import Client as BinanceClient
    from dotenv import load_dotenv
    BINANCE_AVAILABLE = True
except ImportError:
    BINANCE_AVAILABLE = False

# ── Config ────────────────────────────────────────────────────────────────────
LOG_FILE    = BASE_DIR / "futures_bot.log"
REFRESH_SEC = 2


def find_log_file() -> Path:
    """
    Find the most recently modified futures_bot*.log file.
    Falls back to futures_bot.log if nothing else found.
    """
    log_dir = BASE_DIR
    candidates = list(log_dir.glob("futures_bot*.log"))
    if not candidates:
        return LOG_FILE
    # Return most recently modified
    return max(candidates, key=lambda p: p.stat().st_mtime)


def get_server_port(default: int = 5010) -> int:
    return server_port(default)
PORT = get_server_port(5010)
ENGINE_FILE = BASE_DIR / "apex_trading_engine_v8.py"
BOT_PID_FILE = BASE_DIR / "runtime" / "apex_bot.pid"

app = Flask(__name__)
CORS(app)  # Allow browser to call from file:// origin

# ── Live price cache (updated every 2s from Binance) ─────────────────────────
live_prices  = {}   # {symbol: {"price": float, "pnl_pct": float, "unreal": float}}
live_prices_ok = False
live_prices_ts = None
binance_client = None
funding_cache = {}  # {symbol: {rate, ts, nextFundingTime}}


def init_binance_client():
    """Try to connect to Binance for live price fetching."""
    global binance_client
    if not BINANCE_AVAILABLE:
        return
    try:
        import os
        _env_path = BASE_DIR / ".env"
        load_dotenv(dotenv_path=str(_env_path), override=True)
        # Read testnet flag from latest config
        testnet = True
        cfg_path = CONFIG_FILE
        if cfg_path.exists():
            try:
                with open(cfg_path, "r", encoding="utf-8-sig") as f:
                    cfg = json.load(f)
                    testnet = cfg.get("testnet", True)
            except Exception:
                pass

        if testnet:
            key    = os.getenv("BINANCE_TESTNET_API_KEY") or os.getenv("BINANCE_API_KEY", "")
            secret = os.getenv("BINANCE_TESTNET_API_SECRET") or os.getenv("BINANCE_API_SECRET", "")
        else:
            key    = os.getenv("BINANCE_LIVE_API_KEY") or os.getenv("BINANCE_API_KEY", "")
            secret = os.getenv("BINANCE_LIVE_API_SECRET") or os.getenv("BINANCE_API_SECRET", "")

        if key and secret:
            binance_client = BinanceClient(key, secret, testnet=testnet)
            print(f"  Binance client connected ({'testnet' if testnet else 'LIVE'})")
    except Exception as e:
        print(f"  Binance client failed (live prices disabled): {e}")


def _server_cfg():
    try:
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, "r", encoding="utf-8-sig", errors="replace") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _get_funding_info(sym: str):
    """Latest funding rate with a small cache so dashboard polling stays light."""
    now = time.time()
    cached = funding_cache.get(sym)
    if cached and now - cached.get("ts", 0) < 300:
        return cached
    info = {"rate": 0.0, "nextFundingTime": None, "ts": now}
    try:
        rates = binance_client.futures_funding_rate(symbol=sym, limit=1)
        if rates:
            r = rates[-1]
            info["rate"] = float(r.get("fundingRate", 0.0))
            info["nextFundingTime"] = r.get("fundingTime") or r.get("nextFundingTime")
    except Exception:
        pass
    funding_cache[sym] = info
    return info


def fetch_live_prices():
    """Fetch real-time position prices from Binance every 2 seconds."""
    global live_prices, binance_client, live_prices_ok, live_prices_ts
    if binance_client is None:
        return
    try:
        cfg = _server_cfg()
        fee_pct = float(cfg.get("fee_pct", 0.0004))
        leverage = float(cfg.get("leverage", 2) or 2)
        positions = binance_client.futures_position_information()
        new_prices = {}
        for p in positions:
            amt = float(p.get("positionAmt", 0))
            if abs(amt) < 0.0001:
                continue
            sym       = p["symbol"]
            entry     = float(p["entryPrice"])
            mark      = float(p["markPrice"])
            unreal    = float(p["unRealizedProfit"])  # exact USDT from Binance
            direction = "LONG" if amt > 0 else "SHORT"
            qty       = abs(amt)

            # Calculate price change % correctly
            if entry > 0:
                if direction == "LONG":
                    pnl_pct = (mark - entry) / entry * 100
                else:
                    pnl_pct = (entry - mark) / entry * 100
            else:
                pnl_pct = 0.0

            notional = mark * qty
            close_fee_est = notional * fee_pct
            finfo = _get_funding_info(sym)
            funding_rate = float(finfo.get("rate", 0.0))
            # Positive funding usually means longs pay shorts. This is an estimate
            # for the next funding event if the position is still open.
            next_funding_est = notional * funding_rate
            if direction == "LONG":
                next_funding_est = -abs(next_funding_est) if funding_rate > 0 else abs(next_funding_est)
            else:
                next_funding_est = abs(next_funding_est) if funding_rate > 0 else -abs(next_funding_est)
            net_if_closed_est = unreal - close_fee_est

            new_prices[sym] = {
                "price":     mark,
                "entry":     entry,
                "unreal":    unreal,   # direct from Binance — always correct
                "pnl_pct":   pnl_pct,  # price change %
                "direction": direction,
                "qty":       qty,
                "notional":  notional,
                "close_fee_est": close_fee_est,
                "funding_rate": funding_rate,
                "next_funding_est": next_funding_est,
                "net_if_closed_est": net_if_closed_est,
                "next_funding_time": finfo.get("nextFundingTime"),
            }
        live_prices = new_prices
        live_prices_ok = True
        live_prices_ts = time.time()
    except Exception as e:
        live_prices_ok = False
        pass  # silent fail — panel falls back to log data


# ── Shared state (updated by background thread) ───────────────────────────────
state = {
    "last_updated": None,
    "log_lines":    0,
    "connected":    False,

    # Bot stats
    "balance":      0.0,
    "wallet":       0.0,
    "daily_pnl":    0.0,
    "free_margin":  0.0,
    "regime":       "—",
    "adx":          0.0,
    "open_pos":     0,
    "max_pos":      0,

    # 1h bias per symbol
    "biases":       {},

    # Open positions list
    "positions":    [],

    # Closed trades
    "trades":       [],

    # Equity curve [[timestamp, balance], ...]
    "equity":       [],

    # Last scan per symbol {sym: {signal, bias, rsi, adx, reason, dot, desc}}
    "scans":        {},

    # Last 30 scan log entries
    "scan_log":     [],
}

# ── Regex patterns ────────────────────────────────────────────────────────────
RE_TS      = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
RE_STARTED = re.compile(r"=== Bot started ===.*balance=([\d.]+)")
RE_CYCLE   = re.compile(
    r"-- Cycle --\s+regime=(\w+)\s+ADX\(BTC\)=([\d.]+)\s+"
    r"open_pos=(\d+)/(\d+)\s+daily_pnl=([+-]?[\d.]+)\s+wallet=([\d.]+)"
)
RE_BIAS    = re.compile(r"1h bias:(.*)")
RE_BIAS_KV = re.compile(r"(\w+)=(BULL|BEAR|NEUTRAL)")
RE_OPEN    = re.compile(
    r"\[OPEN\]\s+(\w+)\s+(LONG|SHORT)\s+(\w+)\s+\|"
    r"\s+qty=([\d.]+)\s+entry=([\d.]+)\s+TP=([\d.]+)\s+SL=([\d.]+)"
)
RE_HOLD    = re.compile(
    r"\[HOLD\]\s+(\w+)\s+(LONG|SHORT)\s+(\S+)\s+\|"
    r"\s+price=([\d.]+)\s+pnl=([+-]?[\d.]+)%"
    r"(?:\s+unreal=([+-]?[\d.]+))?"
    r"(?:\s+USDT)?"
    r"(?:\s+HWM=([\d.]+))?"
    r"(?:\s+SL=([\d.]+))?"
)
RE_SYNC_REMOVED = re.compile(
    r"\[SYNC\]\s+(\w+)\s+\w+\s+no longer on Binance"
)
RE_CLOSE   = re.compile(
    r"\[CLOSE\]\s+(\w+)\s+(LONG|SHORT)\s+(\w+)\s+\|"
    r"\s+entry=([\d.]+)\s+exit=([\d.]+)\s+pnl=([+-]?[\d.]+)%\s+net=([+-]?[\d.]+)"
)
RE_SCAN    = re.compile(
    r"\[SCAN\]\s+(\w+)\s+signal=(\w+)\s+bias=(\w+)\s+"
    r"rsi=([\d.]+)\s+adx=([\d.]+)"
    r"(?:\s+\[\w+\])?"           # optional [strong/normal/weak] token regime
    r"\s+vol_ok=(\w+)\s+reason=(.*)"
)
RE_MARGIN  = re.compile(r"Free margin:\s*([\d.]+)")
RE_CONFIG  = re.compile(r"\[CONFIG\]\s+(\w+)\s+(READY|NOT FOUND|FAILED|setup FAILED)")


def dot_color(scan: dict) -> str:
    """Determine dot color from last scan data."""
    if not scan:
        return "grey"
    reason = scan.get("reason", "")
    signal = scan.get("signal", "HOLD")
    if "STALE_DATA" in reason:
        return "red"
    if "NOT FOUND" in reason or "FAILED" in reason:
        return "red"
    if signal in ("LONG", "SHORT"):
        return "bright"
    if "NEUTRAL" in reason or "ADX" in reason.upper():
        return "amber"
    return "blue"


def dot_description(scan: dict) -> tuple:
    """Return (line1, line2) short description for token card."""
    if not scan:
        return ("waiting", "first scan")
    signal = scan.get("signal", "HOLD")
    reason = scan.get("reason", "")
    rsi    = scan.get("rsi", 0)
    adx    = scan.get("adx", 0)
    bias   = scan.get("bias", "—")

    if "STALE_DATA" in reason:
        return ("STALE", "cached data")
    if "NOT FOUND" in reason:
        return ("NOT FOUND", "check name")
    if signal == "LONG":
        entry = reason.split("|")[0] if reason != "OK" else "MOMENTUM" if adx > 35 else "MEAN REV"
        return (f"LONG ▲", f"ADX={adx:.0f}")
    if signal == "SHORT":
        return (f"SHORT ▼", f"ADX={adx:.0f}")
    # HOLD — show main blocker
    if "ADX" in reason:
        return ("HOLD", f"ADX={adx:.0f} weak")
    if "NEUTRAL" in reason:
        return ("HOLD", "1h neutral")
    if "EMA200" in reason:
        return ("HOLD", "below EMA200")
    if "RSI" in reason:
        return ("HOLD", f"RSI={rsi:.0f}")
    if "VOL" in reason:
        return ("HOLD", "vol low")
    return ("HOLD", f"RSI={rsi:.0f}")


# ── Log parser ─────────────────────────────────────────────────────────────────
def _parse_ts(line: str):
    """
    Extract datetime from a log line.

    Supports both formats:
      2026-05-05 09:58:04 ...
      09:58:04 ...

    The bot/server launcher often prefixes lines with HH:MM:SS only, so
    time-only lines are assigned today's date.
    """
    if not line:
        return None

    # Full timestamp at start of line
    m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        except Exception:
            return None

    # Time-only timestamp at start of line
    m = re.match(r"^(\d{2}:\d{2}:\d{2})", line)
    if m:
        try:
            t = datetime.strptime(m.group(1), "%H:%M:%S").time()
            return datetime.combine(datetime.now().date(), t)
        except Exception:
            return None

    return None


def get_all_log_lines() -> list:
    """
    Read ALL log lines across sessions for complete trade history.
    Returns two lists:
      - historical_lines: all archived logs (for trades/equity only)
      - current_lines: current session only (for positions/scans/live data)
    """
    logs_dir = LOG_FILE.parent / "logs"
    archived = []

    # Collect all archived logs sorted by date (oldest first)
    if logs_dir.exists():
        archived_files = sorted(logs_dir.glob("futures_bot*.log"))
        for f in archived_files:
            try:
                with open(f, "r", encoding="utf-8", errors="replace") as fh:
                    archived.extend(fh.readlines())
            except Exception:
                pass

    # Current log
    current_path = find_log_file()
    current_lines = []
    if current_path.exists():
        try:
            with open(current_path, "r", encoding="utf-8", errors="replace") as fh:
                all_current = fh.readlines()
            # Current session only — from last Bot started
            last_start = 0
            for i, line in enumerate(all_current):
                if "=== Bot started ===" in line:
                    last_start = i
            current_lines = all_current[last_start:]
        except Exception:
            pass

    return archived, current_lines


def parse_log():
    global state
    archived_lines, current_lines = get_all_log_lines()
    if not current_lines and not archived_lines:
        return

    # Build fresh state from scratch each parse
    _is_testnet = True
    try:
        _cfg_path = CONFIG_FILE
        if _cfg_path.exists():
            with open(_cfg_path, "r", encoding="utf-8-sig") as _f:
                _is_testnet = json.load(_f).get("testnet", True)
    except Exception:
        pass

    s = {
        "last_updated": datetime.now().strftime("%H:%M:%S"),
        "log_lines":    len(current_lines),
        "connected":    True,
        "testnet":      _is_testnet,
        "balance":      0.0,
        "wallet":       0.0,
        "daily_pnl":    0.0,
        "free_margin":  0.0,
        "regime":       "—",
        "adx":          0.0,
        "open_pos":     0,
        "max_pos":      0,
        "biases":       {},
        "positions":    {},   # label -> dict (temp)
        "trades":       [],   # populated from ALL logs
        "equity":       [],   # current-session wallet points from RE_CYCLE only
        "scans":        {},
        "scan_log":     [],
    }

    # ── Pass 1: Parse historical logs for TRADE HISTORY only ────────────────
    # Equity is intentionally NOT built from archived logs because archived
    # balance baselines can differ from the live wallet and create oscillation.
    _hist_balance = 0.0
    for line in archived_lines:
        ts = _parse_ts(line)
        m  = RE_STARTED.search(line)
        if m:
            _hist_balance = float(m.group(1))
        m = RE_CLOSE.search(line)
        if m:
            sym, direction, reason, entry, exit_p, pnl_pct, net = m.groups()
            _hist_balance += float(net)
            s["trades"].append({
                "symbol":    sym,
                "direction": direction,
                "reason":    reason,
                "entry":     float(entry),
                "exit":      float(exit_p),
                "pnl_pct":   float(pnl_pct),
                "net":       float(net),
                "closed_at": ts.isoformat() if ts else None,
            })
            # Historical logs are used for trade history only.
            # Do NOT append archived equity here; mixing archived baseline with
            # live RE_CYCLE wallet creates zig-zag / barcode equity charts.

    # ── Pass 2: Parse current session (live positions, scans, current balance)
    lines = current_lines

    # Equity curve is built from CLOSED TRADE events only, plus one latest wallet point.
    # Do NOT append every cycle wallet here; futures available/equity values can oscillate
    # and create a sawtooth/barcode chart.
    session_equity = None
    latest_cycle_ts = None
    latest_cycle_wallet = None

    for line in lines:
        ts = _parse_ts(line)

        # Detect testnet from connection log line
        if "Connected to Binance Futures" in line:
            s["testnet"] = "Testnet" in line

        # Detect testnet toggle from hot-reload
        if "[CONFIG] testnet updated:" in line:
            val = line.split("->")[-1].strip()
            s["testnet"] = "True" in val

        if m := RE_STARTED.search(line):
            s["balance"] = float(m.group(1))
            s["wallet"]  = s["balance"]
            session_equity = s["balance"]
            if ts:
                s["equity"] = [[ts.isoformat(), session_equity]]

        elif m := RE_CYCLE.search(line):
            s["regime"]    = m.group(1)
            s["adx"]       = float(m.group(2))
            s["open_pos"]  = int(m.group(3))
            s["max_pos"]   = int(m.group(4))
            s["daily_pnl"] = float(m.group(5))
            s["wallet"]    = float(m.group(6))

            # Store only the latest wallet point. We append it once after parsing.
            # Appending every cycle causes oscillation/sawtooth charts on futures accounts.
            if ts:
                latest_cycle_ts = ts.isoformat()
                latest_cycle_wallet = s["wallet"]

        elif m := RE_BIAS.search(line):
            for bm in RE_BIAS_KV.finditer(m.group(1)):
                short = bm.group(1)
                bias  = bm.group(2)
                for sym in list(s["scans"].keys()) + [
                    "BTCUSDT","ETHUSDT","SOLUSDT","AVAXUSDT",
                    "SUIUSDT","POLUSDT","ZECUSDT","ARBUSDT"
                ]:
                    if sym.startswith(short):
                        s["biases"][sym] = bias
                        break
                else:
                    s["biases"][short + "USDT"] = bias

        elif m := RE_MARGIN.search(line):
            s["free_margin"] = float(m.group(1))

        elif m := RE_OPEN.search(line):
            sym, direction, label, qty, entry, tp, sl = m.groups()
            s["positions"][label] = {
                "symbol":    sym,
                "direction": direction,
                "label":     label,
                "qty":       float(qty),
                "entry":     float(entry),
                "tp":        float(tp),
                "sl":        float(sl),
                "pnl":       0.0,
                "pnl_pct":   0.0,
                "opened_at": ts.isoformat() if ts else None,
            }

        # Remove positions that Binance says are gone
        elif m := RE_SYNC_REMOVED.search(line):
            sym = m.group(1)
            pos = s["positions"].pop(sym, None)
            print(f"[SYNC] Dashboard removed {sym} (no longer on Binance)")
            # Add to trade history as exchange-closed trade
            if pos:
                price = pos.get("price") or pos.get("entry", 0)
                entry = pos.get("entry", 0)
                pnl_pct = pos.get("pnl_pct", 0)
                net = (float(price) - float(entry)) * float(pos.get("qty", 0))                       if pos.get("direction") == "LONG"                       else (float(entry) - float(price)) * float(pos.get("qty", 0))
                s["trades"].append({
                    "symbol":    sym,
                    "direction": pos.get("direction", ""),
                    "reason":    "EXCHANGE_SL",
                    "entry":     float(entry),
                    "exit":      float(price),
                    "pnl_pct":   float(pnl_pct),
                    "net":       round(net, 4),
                    "closed_at": ts.isoformat() if ts else "",
                })

        elif m := RE_HOLD.search(line):
            sym, direction, label, price, pnl_pct, unreal, hwm, sl = m.groups()
            # label is "trail_SL=xxx" or "fixed_SL"
            trail_price = None
            if label and label.startswith("trail_SL="):
                try:
                    trail_price = float(label.split("=")[1])
                except Exception:
                    pass
            for lbl, pos in s["positions"].items():
                if pos["symbol"] == sym and pos["direction"] == direction:
                    pos["price"]       = float(price)
                    pos["pnl_pct"]     = float(pnl_pct)
                    # unreal from log can be +/- value, parse correctly
                    try:
                        pos["unreal_usdt"] = float(unreal) if unreal else 0.0
                    except Exception:
                        pos["unreal_usdt"] = 0.0
                    pos["hwm"]         = float(hwm) if hwm else 0.0
                    pos["sl"]          = float(sl) if sl else pos.get("sl", 0.0)
                    pos["trailing_on"] = trail_price is not None
                    pos["trail_sl"]    = trail_price
                    break

        elif m := RE_CLOSE.search(line):
            sym, direction, reason, entry, exit_p, pnl_pct, net = m.groups()
            net_val = float(net)
            s["trades"].append({
                "symbol":    sym,
                "direction": direction,
                "reason":    reason,
                "entry":     float(entry),
                "exit":      float(exit_p),
                "pnl_pct":   float(pnl_pct),
                "net":       net_val,
                "closed_at": ts.isoformat() if ts else None,
            })
            if ts:
                if session_equity is None:
                    session_equity = s.get("wallet", 0.0)
                session_equity += net_val
                ts_iso = ts.isoformat()
                if not s["equity"] or s["equity"][-1][0] != ts_iso:
                    s["equity"].append([ts_iso, session_equity])
                else:
                    s["equity"][-1] = [ts_iso, session_equity]
            for lbl in list(s["positions"].keys()):
                p = s["positions"][lbl]
                if p["symbol"] == sym and p["direction"] == direction:
                    del s["positions"][lbl]
                    break

        elif m := RE_SCAN.search(line):
            sym, signal, bias, rsi, adx, vol_ok, reason = m.groups()
            scan = {
                "symbol":  sym,
                "signal":  signal,
                "bias":    bias,
                "rsi":     float(rsi),
                "adx":     float(adx),
                "vol_ok":  vol_ok == "Y",
                "reason":  reason.strip(),
                "ts":      ts.isoformat() if ts else None,
            }
            scan["dot"]   = dot_color(scan)
            scan["desc"]  = dot_description(scan)
            s["scans"][sym] = scan
            s["scan_log"].append(scan)
            if len(s["scan_log"]) > 60:
                s["scan_log"].pop(0)

        elif m := RE_CONFIG.search(line):
            sym, status = m.groups()
            full_sym = sym if sym.endswith("USDT") else sym + "USDT"
            if status == "READY":
                if full_sym not in s["scans"]:
                    s["scans"][full_sym] = {
                        "symbol": full_sym, "signal": "—",
                        "bias": "—", "rsi": 0, "adx": 0,
                        "vol_ok": False, "reason": "waiting",
                        "dot": "grey", "desc": ("waiting", "first scan"),
                        "ts": ts.isoformat() if ts else None,
                    }
            elif status in ("NOT FOUND", "FAILED", "setup FAILED"):
                s["scans"][full_sym] = {
                    "symbol": full_sym, "signal": "ERROR",
                    "bias": "—", "rsi": 0, "adx": 0,
                    "vol_ok": False, "reason": status,
                    "dot": "red", "desc": ("ERROR", status),
                    "ts": ts.isoformat() if ts else None,
                }


    # Append one final current wallet point, only once, so the line ends at the live wallet.
    if latest_cycle_ts and latest_cycle_wallet is not None:
        if not s["equity"] or s["equity"][-1][0] != latest_cycle_ts:
            s["equity"].append([latest_cycle_ts, latest_cycle_wallet])
        else:
            s["equity"][-1] = [latest_cycle_ts, latest_cycle_wallet]

    # Deduplicate trades (archived + current may overlap)
    seen = set()
    uniq = []
    for t in s["trades"]:
        key = (t.get("closed_at",""), t.get("symbol",""), str(round(t.get("net",0),4)))
        if key not in seen:
            seen.add(key)
            uniq.append(t)
    s["trades"] = sorted(uniq, key=lambda x: x.get("closed_at") or "")

    # Convert positions dict to list
    s["positions"] = list(s["positions"].values())

    # Clean current-session equity points: remove duplicate timestamps, sort by time,
    # keep the LAST value for each timestamp, and compact repeated values.
    equity_by_ts = {}
    for eq_ts, eq_val in s.get("equity", []):
        if not eq_ts or eq_ts == "—":
            continue
        try:
            equity_by_ts[str(eq_ts)] = float(eq_val)
        except Exception:
            continue

    def _eq_sort_key(item):
        ts_text = item[0]
        try:
            return datetime.fromisoformat(ts_text)
        except Exception:
            return datetime.min

    clean_equity = sorted([[ts, val] for ts, val in equity_by_ts.items()], key=_eq_sort_key)

    # Remove adjacent duplicate wallet values so the chart shows meaningful moves only.
    compact_equity = []
    for ts_text, val in clean_equity:
        if not compact_equity or compact_equity[-1][1] != val:
            compact_equity.append([ts_text, val])
        else:
            # Same wallet value again: keep the newer timestamp without adding a new point.
            compact_equity[-1] = [ts_text, val]

    s["equity"] = compact_equity[-1000:]

    # Live freshness metadata for dashboard
    latest_scan_ts = None
    for scan in s.get("scans", {}).values():
        scan_ts = scan.get("ts")
        if scan_ts and (latest_scan_ts is None or scan_ts > latest_scan_ts):
            latest_scan_ts = scan_ts
    s["last_scan_ts"] = latest_scan_ts
    s["bot_age_sec"] = None
    s["bot_stale"] = True
    if latest_scan_ts:
        try:
            latest_dt = datetime.fromisoformat(latest_scan_ts)
            age = max(0.0, (datetime.now() - latest_dt).total_seconds())
            s["bot_age_sec"] = round(age, 1)
            s["bot_stale"] = age > max(REFRESH_SEC * 4, 10)
        except Exception:
            pass

    # Equity diagnostics for dashboard
    if s["equity"]:
        vals = [float(v) for _, v in s["equity"]]
        peak = vals[0]
        max_dd = 0.0
        for v in vals:
            if v > peak:
                peak = v
            if peak > 0:
                max_dd = min(max_dd, (v - peak) / peak * 100)
        s["equity_current"] = vals[-1]
        s["equity_peak"] = max(vals)
        s["equity_low"] = min(vals)
        s["equity_change"] = vals[-1] - vals[0]
        s["equity_drawdown_pct"] = round(max_dd, 2)
    else:
        s["equity_current"] = 0.0
        s["equity_peak"] = 0.0
        s["equity_low"] = 0.0
        s["equity_change"] = 0.0
        s["equity_drawdown_pct"] = 0.0

    # Stats
    wins   = sum(1 for t in s["trades"] if t["net"] > 0)
    losses = len(s["trades"]) - wins
    s["wins"]          = wins
    s["losses"]        = losses
    s["win_rate"]      = wins / len(s["trades"]) * 100 if s["trades"] else 0
    s["total_pnl"]     = sum(t["net"] for t in s["trades"])
    s["best_trade"]    = max((t["net"] for t in s["trades"]), default=0)
    s["worst_trade"]   = min((t["net"] for t in s["trades"]), default=0)
    # Total unrealized across all open positions
    # positions is a dict during parsing, converted to list at end
    pos_iter = s["positions"].values() if isinstance(s["positions"], dict) else s["positions"]
    s["total_unrealized"] = sum(
        p.get("unreal_usdt", 0) for p in pos_iter
    )
    s["total_if_closed"] = s["total_pnl"] + s["total_unrealized"]

    # Symbol analytics and lightweight risk alerts for the dashboard
    symbol_stats = {}
    for t in s.get("trades", []):
        sym = t.get("symbol", "UNKNOWN")
        st = symbol_stats.setdefault(sym, {"net": 0.0, "wins": 0, "losses": 0, "trades": 0})
        net = float(t.get("net", 0.0))
        st["net"] += net
        st["trades"] += 1
        if net > 0:
            st["wins"] += 1
        else:
            st["losses"] += 1
    for st in symbol_stats.values():
        st["win_rate"] = round((st["wins"] / st["trades"] * 100) if st["trades"] else 0, 1)
        st["net"] = round(st["net"], 4)
    s["symbol_stats"] = dict(sorted(symbol_stats.items(), key=lambda kv: kv[1]["net"], reverse=True))

    alerts = []
    if s.get("bot_stale"):
        alerts.append("BOT STALE: latest scan is older than expected")
    if s.get("open_pos", 0) > s.get("max_pos", 0) and s.get("max_pos", 0) > 0:
        alerts.append(f"POSITION LIMIT: {s.get('open_pos')} open / max {s.get('max_pos')}")
    if s.get("equity_drawdown_pct", 0) <= -2:
        alerts.append(f"DRAWDOWN: {s.get('equity_drawdown_pct')}%")
    long_count = sum(1 for p in s.get("positions", []) if p.get("direction") == "LONG")
    short_count = sum(1 for p in s.get("positions", []) if p.get("direction") == "SHORT")
    if long_count >= 4:
        alerts.append(f"CORRELATION: {long_count} simultaneous LONG positions")
    if short_count >= 4:
        alerts.append(f"CORRELATION: {short_count} simultaneous SHORT positions")
    s["risk_alerts"] = alerts

    state = s


# ── Background refresh thread ─────────────────────────────────────────────────
def merge_live_prices():
    """Apply live Binance positions/prices on top of parsed log data.

    Binance is the source-of-truth for currently open positions. The log is
    only used to enrich positions with SL/TP/HWM labels when available.
    This fixes ghost/missing positions after bot restart, config reload, or
    manual Binance close.
    """
    global state

    if not live_prices_ok:
        return

    parsed_positions = state.get("positions", []) or []
    if isinstance(parsed_positions, dict):
        parsed_positions = list(parsed_positions.values())

    parsed_by_sym = {p.get("symbol"): dict(p) for p in parsed_positions if p.get("symbol")}

    removed = globals().get("_removed_positions", set())
    live_list = []
    for sym, lp in (live_prices or {}).items():
        # Skip positions the bot explicitly removed (exchange SL closed them)
        if sym in removed:
            continue
        # Skip zero-quantity positions
        if float(lp.get("qty") or 0) == 0:
            continue
        pos = parsed_by_sym.get(sym, {})
        # Prefer parsed metadata (SL/HWM/label) if available, but live exchange
        # fields always win for current size/direction/price/PnL.
        pos.update({
            "symbol": sym,
            "direction": lp.get("direction") or pos.get("direction"),
            "qty": lp.get("qty", pos.get("qty")),
            "entry": lp.get("entry", pos.get("entry")),
            "entry_price": lp.get("entry", pos.get("entry_price", pos.get("entry"))),
            "price": lp.get("price"),
            "pnl_pct": lp.get("pnl_pct", 0),
            "unreal_usdt": lp.get("unreal", 0),
            "notional": lp.get("notional"),
            "close_fee_est": lp.get("close_fee_est"),
            "funding_rate": lp.get("funding_rate"),
            "next_funding_est": lp.get("next_funding_est"),
            "net_if_closed_est": lp.get("net_if_closed_est"),
            "next_funding_time": lp.get("next_funding_time"),
        })
        live_list.append(pos)

    state["positions"] = live_list
    state["open_pos"] = len(live_list)
    state["total_unrealized"] = sum(float(p.get("unreal_usdt", 0) or 0) for p in live_list)
    state["total_if_closed"] = float(state.get("daily_pnl", 0) or 0) + state["total_unrealized"]


def refresh_loop():
    while True:
        try:
            # Parse log EVERY cycle so dashboard updates after each bot scan
            parse_log()

            # Fetch live prices every cycle too
            fetch_live_prices()
            merge_live_prices()

        except Exception as e:
            print(f"Parse error: {e}")
            try:
                state["connected"] = False
                state["last_error"] = str(e)
            except Exception:
                pass

        time.sleep(REFRESH_SEC)

threading.Thread(target=refresh_loop, daemon=True).start()


# ── API endpoints ──────────────────────────────────────────────────────────────

# ── Control / Binance safety helpers ─────────────────────────────────────────
def _strip_json_trailing_commas(raw: str) -> str:
    """Allow recovery from accidental trailing commas in config JSON."""
    return re.sub(r",\s*([}\]])", r"\1", raw)


def _read_json(path: Path, default):
    try:
        if path.exists():
            raw = path.read_text(encoding="utf-8-sig", errors="replace")
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                # Try to recover common mistake: trailing comma before } or ]
                return json.loads(_strip_json_trailing_commas(raw))
    except Exception:
        pass
    return default


def _backup_config_file(path: Path):
    """Create timestamped backup before changing config_override.json."""
    try:
        if path.exists() and path.name == CONFIG_FILE.name:
            CONFIG_BACKUP_DIR.mkdir(exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup = CONFIG_BACKUP_DIR / f"config_override_{ts}.json"
            shutil.copy2(path, backup)
            return str(backup)
    except Exception as e:
        print(f"  Config backup warning: {e}")
    return None


def _write_json(path: Path, data):
    if path.name == CONFIG_FILE.name:
        _backup_config_file(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    tmp.replace(path)


def _update_control(**kwargs):
    cmd = _read_json(CONTROL_FILE, {})
    cmd.update(kwargs)
    _write_json(CONTROL_FILE, cmd)
    return cmd


def _normalize_close_pct(pct):
    """Normalize close percentage input to a safe 0.01-1.0 fraction.

    The UI sends whole percentages (25/50/75/100), but API callers may send
    fractions (0.25/0.5/0.75/1). Keep this endpoint-specific helper away from
    trading strategy logic.
    """
    try:
        pct_f = float(pct)
    except (TypeError, ValueError):
        raise ValueError("Invalid pct")
    if not math.isfinite(pct_f) or pct_f <= 0:
        raise ValueError("pct must be greater than 0")
    if pct_f > 1:
        pct_f = pct_f / 100.0
    if pct_f <= 0 or pct_f > 1:
        raise ValueError("pct must be between 0.01 and 1.0, or 1 and 100")
    return max(0.01, min(1.0, pct_f))


def _close_binance_positions(symbols=None, pct=1.0):
    """Market-close Binance futures positions now. pct=1.0 closes full size, 0.25 closes 25%."""
    global binance_client
    if binance_client is None:
        init_binance_client()
    if binance_client is None:
        return {"ok": False, "error": "Binance client not available"}

    selected = None
    if symbols:
        selected = {s.upper().strip() for s in symbols if s}
    closed, errors = [], []
    try:
        positions = binance_client.futures_position_information()
        for p in positions:
            try:
                sym = p.get("symbol", "")
                amt = float(p.get("positionAmt", 0))
                if abs(amt) < 1e-12:
                    continue
                if selected is not None and sym not in selected:
                    continue
                side = "SELL" if amt > 0 else "BUY"
                pos_side = "LONG" if amt > 0 else "SHORT"
                full_qty = abs(amt)
                pct_f = _normalize_close_pct(pct)
                qty = full_qty if pct_f >= 0.999 else full_qty * pct_f
                # Cancel stop/TP orders only when closing the full position.
                # For partial closes, leave protective orders intact and let the bot resync next cycle.
                if pct_f >= 0.999:
                    try:
                        binance_client.futures_cancel_all_open_orders(symbol=sym)
                    except Exception:
                        pass
                order = binance_client.futures_create_order(
                    symbol=sym,
                    side=side,
                    positionSide=pos_side,
                    type="MARKET",
                    quantity=str(qty),
                )
                closed.append({"symbol": sym, "side": side, "positionSide": pos_side, "qty": qty, "pct": pct_f, "orderId": order.get("orderId")})
            except Exception as e:
                errors.append({"symbol": p.get("symbol", "?"), "error": str(e)})
        return {"ok": len(errors) == 0, "closed": closed, "errors": errors}
    except Exception as e:
        return {"ok": False, "error": str(e), "closed": closed, "errors": errors}


@app.route('/')
def dashboard_home():
    candidates = [
        'apex_web_terminal.html',
        'dashboard_monitor.html',
        'bot_control_panel.html',
        'bot_control.html',
        'dashboard.html',
        'control_panel.html',
        'index.html',
    ]
    for name in candidates:
        p = BASE_DIR / name
        if p.exists():
            return send_from_directory(str(BASE_DIR), name)
    return (
        'Dashboard HTML file not found. Put dashboard_monitor.html in this folder, '
        'or open /health and /status for API.',
        404,
    )


@app.route('/terminal')
def apex_web_terminal():
    p = BASE_DIR / 'apex_web_terminal.html'
    if p.exists():
        return send_from_directory(str(BASE_DIR), 'apex_web_terminal.html')
    return 'apex_web_terminal.html not found', 404


@app.route('/help')
def apex_help_page():
    p = BASE_DIR / 'APEX_HELP_GUIDE.html'
    if p.exists():
        return send_from_directory(str(BASE_DIR), 'APEX_HELP_GUIDE.html')
    return 'APEX_HELP_GUIDE.html not found', 404


@app.route('/move_pc')
def apex_move_pc_page():
    p = BASE_DIR / 'APEX_MOVE_TO_ANOTHER_PC.html'
    if p.exists():
        return send_from_directory(str(BASE_DIR), 'APEX_MOVE_TO_ANOTHER_PC.html')
    return 'APEX_MOVE_TO_ANOTHER_PC.html not found', 404


def _apex_python_exe():
    """Return a real Python executable for child scripts.

    In ONEDIR, server may be launched from a packaged app, so prefer python.exe
    on PATH for helper scripts.
    """
    try:
        import shutil
        found = shutil.which('python.exe') or shutil.which('python')
        if found:
            return found
    except Exception:
        pass
    return sys.executable


def _startupinfo_no_window():
    if os.name != 'nt':
        return None, 0
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return si, flags


def _read_pid(path: Path):
    try:
        return int(path.read_text(encoding='utf-8').strip())
    except Exception:
        return None


def _pid_running(pid: int) -> bool:
    if not pid:
        return False
    try:
        if os.name == 'nt':
            r = subprocess.run(['tasklist', '/FI', f'PID eq {pid}'], capture_output=True, text=True, timeout=5)
            return str(pid) in (r.stdout or '')
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def _append_process_log(name: str, text: str):
    try:
        PROCESS_LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(PROCESS_LOG_DIR / name, 'a', encoding='utf-8', errors='ignore') as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
    except Exception:
        pass


def _win_process_table():
    """Return [{'pid': int, 'cmd': str}] for Windows processes using PowerShell/WMIC.
    Used so Web STOP can find an engine started before PID tracking existed.
    """
    rows = []
    if os.name != 'nt':
        return rows
    # PowerShell is more reliable with long command lines than tasklist.
    commands = [
        ['powershell', '-NoProfile', '-Command',
         "Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"],
        ['wmic', 'process', 'get', 'ProcessId,CommandLine', '/FORMAT:LIST'],
    ]
    for cmd in commands:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            out = (r.stdout or '').strip()
            if not out:
                continue
            if 'ConvertTo-Json' in ' '.join(cmd):
                data = json.loads(out)
                if isinstance(data, dict):
                    data = [data]
                for item in data or []:
                    try:
                        pid = int(item.get('ProcessId') or 0)
                        line = str(item.get('CommandLine') or '')
                        if pid and line:
                            rows.append({'pid': pid, 'cmd': line})
                    except Exception:
                        pass
            else:
                current = {}
                for line in out.splitlines():
                    if line.startswith('CommandLine='):
                        current['cmd'] = line.split('=', 1)[1]
                    elif line.startswith('ProcessId='):
                        try:
                            current['pid'] = int(line.split('=', 1)[1])
                            if current.get('pid') and current.get('cmd'):
                                rows.append(dict(current))
                        except Exception:
                            pass
                        current = {}
            if rows:
                return rows
        except Exception:
            continue
    return rows


def _find_engine_pids():
    """Find running trading-engine processes for this exact APEX instance folder."""
    pids = []
    needle_file = ENGINE_FILE.name.lower()
    base_a = str(BASE_DIR).lower().replace('\\', '/')
    if os.name == 'nt':
        for row in _win_process_table():
            cmd = (row.get('cmd') or '').lower().replace('\\', '/')
            if needle_file in cmd and base_a in cmd:
                pids.append(int(row['pid']))
        return sorted(set(pids))
    # Linux/mac fallback for development only
    try:
        r = subprocess.run(['ps', '-eo', 'pid=,args='], capture_output=True, text=True, timeout=5)
        for line in (r.stdout or '').splitlines():
            if needle_file in line.lower() and str(BASE_DIR).lower() in line.lower():
                try:
                    pids.append(int(line.strip().split(None, 1)[0]))
                except Exception:
                    pass
    except Exception:
        pass
    return sorted(set(pids))


def _current_bot_pid():
    """Return a valid engine PID. Repairs missing/stale PID file when possible."""
    BOT_PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    pid = _read_pid(BOT_PID_FILE)
    if pid and _pid_running(pid):
        return pid
    # stale PID file
    if pid and not _pid_running(pid):
        try:
            BOT_PID_FILE.unlink()
        except Exception:
            pass
    found = _find_engine_pids()
    if found:
        try:
            BOT_PID_FILE.write_text(str(found[0]), encoding='utf-8')
        except Exception:
            pass
        return found[0]
    return None


def _bot_process_truth():
    """Return process truth for this terminal's own trading engine only."""
    pid = _current_bot_pid()
    pids = _find_engine_pids()
    running = bool(pid and _pid_running(pid))
    return {
        'bot_pid': pid,
        'bot_pid_running': running,
        'engine_pids': pids,
        'bot_running': running,
        'engine_running': running,
    }


def _tail_file(path: Path, max_chars: int = 5000) -> str:
    try:
        if not path.exists():
            return ''
        txt = path.read_text(encoding='utf-8', errors='ignore')
        return txt[-max_chars:]
    except Exception as e:
        return f'<unable to read log: {e}>'


def _terminate_process_tree(pid: int):
    if not pid:
        return {'ok': False, 'message': 'No PID supplied'}
    if os.name == 'nt':
        r = subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True, text=True, timeout=12)
        return {'ok': r.returncode == 0, 'stdout': r.stdout, 'stderr': r.stderr, 'returncode': r.returncode}
    try:
        os.kill(pid, signal.SIGTERM)
        return {'ok': True, 'stdout': '', 'stderr': '', 'returncode': 0}
    except ProcessLookupError:
        return {'ok': True, 'stdout': 'Process already stopped', 'stderr': '', 'returncode': 0}


@app.route('/terminal/control/start_bot', methods=['POST'])
def terminal_start_bot():
    if not ENGINE_FILE.exists():
        return jsonify({'ok': False, 'error': f'Missing {ENGINE_FILE.name}'}), 404
    BOT_PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    old_pid = _current_bot_pid()
    if old_pid:
        return jsonify({'ok': True, 'already_running': True, 'pid': old_pid, 'message': f'Bot already running pid={old_pid}'})
    si, flags = _startupinfo_no_window()
    log_path = PROCESS_LOG_DIR / 'bot_process.log'
    PROCESS_LOG_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(log_path, 'a', encoding='utf-8', errors='ignore')
    fh.write('\n\n' + '='*80 + f"\nWEB TERMINAL START BOT {datetime.now().isoformat(timespec='seconds')}\n" + '='*80 + '\n')
    fh.flush()
    env = os.environ.copy()
    env['APEX_BASE_DIR'] = str(BASE_DIR)
    env['PYTHONPATH'] = str(BASE_DIR) + os.pathsep + env.get('PYTHONPATH','')
    try:
        proc = subprocess.Popen([_apex_python_exe(), str(ENGINE_FILE)], cwd=str(BASE_DIR), stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, startupinfo=si, creationflags=flags, env=env)
        BOT_PID_FILE.write_text(str(proc.pid), encoding='utf-8')
        _append_process_log('bot_process.log', f'[WEB] BOT pid={proc.pid}')
        time.sleep(1.2)
        rc = proc.poll()
        if rc is not None:
            try:
                BOT_PID_FILE.unlink()
            except Exception:
                pass
            tail = _tail_file(log_path)
            return jsonify({
                'ok': False,
                'error': f'Bot process exited immediately with code {rc}',
                'pid': proc.pid,
                'returncode': rc,
                'log_tail': tail,
                'message': 'Bot failed to start. See process log tail.'
            }), 500
        return jsonify({'ok': True, 'pid': proc.pid, 'message': f'Bot started pid={proc.pid}'})
    except Exception as e:
        _append_process_log('bot_process.log', f'[WEB] BOT start failed: {e}')
        return jsonify({'ok': False, 'error': str(e), 'message': 'Bot start failed before process launch'}), 500


@app.route('/terminal/control/stop_bot', methods=['POST'])
def terminal_stop_bot():
    # STOP means: stop the trading engine only. It does NOT close exchange positions.
    pid = _current_bot_pid()
    if not pid:
        _append_process_log('bot_process.log', '[WEB] Stop requested, but no engine process found for this folder')
        return jsonify({'ok': True, 'stopped': False, 'message': 'No running bot engine found for this APEX folder'})
    try:
        result = _terminate_process_tree(pid)
        time.sleep(0.4)
        still_running = _pid_running(pid)
        if not still_running:
            try:
                BOT_PID_FILE.unlink()
            except Exception:
                pass
        _append_process_log('bot_process.log', f'[WEB] Stop BOT requested pid={pid} still_running={still_running}')
        return jsonify({
            'ok': True,
            'pid': pid,
            'stopped': not still_running,
            'still_running': still_running,
            'message': ('Bot engine stopped. Open exchange positions were NOT closed.' if not still_running else 'Stop requested, but engine still appears running.'),
            'details': result,
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e), 'pid': pid}), 500


@app.route('/terminal/control/process_state')
def terminal_process_state():
    truth = _bot_process_truth()
    return jsonify({
        'ok': True,
        **truth,
        'pid_file': str(BOT_PID_FILE),
        'engine_file': str(ENGINE_FILE),
        'base_dir': str(BASE_DIR),
    })



@app.route('/terminal/shutdown', methods=['POST'])
def terminal_shutdown():
    """Safely close this Web Terminal server without touching unrelated processes.

    The server refuses to exit while this APEX engine is running unless the
    request explicitly includes force=true. Even when forced, it only exits the
    current Flask server process and never scans/kills unrelated python.exe
    processes.
    """
    body = request.get_json(silent=True) or {}
    force = bool(body.get('force') or request.args.get('force') in ('1', 'true', 'yes'))
    truth = _bot_process_truth()
    if truth.get('bot_running') and not force:
        return jsonify({
            'ok': False,
            'error': 'Bot is still running. Stop bot first or use Safe Stop.',
            **truth,
        }), 409

    _append_process_log('server_process.log', f"[WEB] Terminal shutdown requested force={force} bot_running={truth.get('bot_running')}")

    shutdown_func = request.environ.get('werkzeug.server.shutdown')

    def _exit_server():
        try:
            if shutdown_func:
                shutdown_func()
                return
        except Exception:
            pass
        time.sleep(0.25)
        os._exit(0)

    threading.Timer(0.25, _exit_server).start()
    return jsonify({
        'ok': True,
        'message': 'Terminal closed. You may close this tab.',
        **truth,
    })


@app.route('/terminal/close_notice', methods=['POST'])
def terminal_close_notice():
    truth = _bot_process_truth()
    if not truth.get('bot_running'):
        _append_process_log('server_process.log', '[WEB] Browser tab closed while bot stopped')
    return jsonify({'ok': True, **truth})




@app.route('/process/status')
def process_status_alias():
    return terminal_process_state()


@app.route('/process/start', methods=['POST'])
def process_start_alias():
    return terminal_start_bot()


@app.route('/process/stop', methods=['POST'])
def process_stop_alias():
    return terminal_stop_bot()


@app.route('/process/restart', methods=['POST'])
def process_restart_alias():
    resp = terminal_stop_bot()
    # Give Windows a moment to release the process tree/log handles
    time.sleep(1.0)
    return terminal_start_bot()

@app.route('/terminal/logs')
def terminal_logs():
    name = (request.args.get('name') or 'bot').lower().strip()
    candidates = {
        'bot': [BASE_DIR / 'futures_bot.log', BASE_DIR / 'futures_bot_testnet.log', BASE_DIR / 'futures_bot_live.log'],
        'server': [PROCESS_LOG_DIR / 'server_process.log', BASE_DIR / 'server.log'],
        'process': [PROCESS_LOG_DIR / 'bot_process.log', PROCESS_LOG_DIR / 'server_process.log'],
    }.get(name, [BASE_DIR / 'futures_bot.log'])
    existing = [p for p in candidates if p.exists()]
    if not existing and name == 'bot':
        try:
            existing = [find_log_file()]
        except Exception:
            existing = []
    if not existing:
        return jsonify({'ok': True, 'name': name, 'text': 'No log file found.'})
    path = max(existing, key=lambda x: x.stat().st_mtime)
    try:
        data = path.read_text(encoding='utf-8', errors='ignore')[-70000:]
        return jsonify({'ok': True, 'name': name, 'path': str(path), 'text': data})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e), 'path': str(path)}), 500


@app.route('/terminal/stream')
def terminal_stream():
    """Lightweight Server-Sent Events stream for the Web Terminal.

    It keeps the UI feeling live without requiring extra dependencies.
    """
    def gen():
        import time as _time
        while True:
            try:
                payload = {
                    'ts': datetime.now().isoformat(timespec='seconds'),
                    'status': {**_read_runtime_status(), **_bot_process_truth()},
                    'config': _public_config(_load_config_safe()),
                }
                yield 'event: status\n'
                yield 'data: ' + json.dumps(payload, default=str) + '\n\n'
            except GeneratorExit:
                break
            except Exception as e:
                yield 'event: error\n'
                yield 'data: ' + json.dumps({'ok': False, 'error': str(e)}) + '\n\n'
            _time.sleep(2.0)
    return Response(gen(), mimetype='text/event-stream')


def _profiles_dir():
    d = BASE_DIR / 'profiles'
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_profile_name(name: str) -> str:
    name = ''.join(ch for ch in str(name or '').strip() if ch.isalnum() or ch in ('_', '-', ' ')).strip()
    return (name or 'default')[:80]


@app.route('/terminal/profiles', methods=['GET', 'POST'])
def terminal_profiles():
    d = _profiles_dir()
    if request.method == 'GET':
        items = []
        for f in sorted(d.glob('*.json')):
            try:
                data = _read_json(f, {})
                items.append({
                    'name': f.stem,
                    'path': str(f),
                    'mtime': datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec='seconds'),
                    'bot_instance_name': data.get('bot_instance_name', ''),
                    'symbols': data.get('symbols', []),
                    'profit_mode': data.get('profit_mode', ''),
                    'risk_profile': data.get('risk_profile', ''),
                })
            except Exception:
                items.append({'name': f.stem, 'path': str(f)})
        return jsonify({'ok': True, 'profiles': items})

    body = request.get_json(silent=True) or {}
    name = _safe_profile_name(body.get('name') or body.get('profile_name'))
    cfg = body.get('config') if isinstance(body.get('config'), dict) else _load_config_safe()
    f = d / f'{name}.json'
    with open(f, 'w', encoding='utf-8') as out:
        json.dump(cfg, out, indent=2, ensure_ascii=False)
    return jsonify({'ok': True, 'name': name, 'path': str(f)})


@app.route('/terminal/profiles/<name>', methods=['GET', 'POST', 'DELETE'])
def terminal_profile_detail(name):
    d = _profiles_dir()
    safe = _safe_profile_name(name)
    f = d / f'{safe}.json'
    if request.method == 'GET':
        if not f.exists():
            return jsonify({'ok': False, 'error': 'Profile not found', 'name': safe}), 404
        return jsonify({'ok': True, 'name': safe, 'config': _read_json(f, {})})
    if request.method == 'DELETE':
        try:
            if f.exists():
                f.unlink()
            return jsonify({'ok': True, 'name': safe})
        except Exception as e:
            return jsonify({'ok': False, 'error': str(e)}), 500
    # POST = load/apply profile into config_override.json via safe merge
    if not f.exists():
        return jsonify({'ok': False, 'error': 'Profile not found', 'name': safe}), 404
    try:
        prof = _read_json(f, {})
        merged, backup, preserved = _save_config_merge(prof)
        return jsonify({'ok': True, 'name': safe, 'config': merged, 'backup': backup, 'preserved_keys': preserved})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/terminal/system')
def terminal_system():
    cfg = _load_config_safe()
    pid = _current_bot_pid()
    try:
        logs = []
        for f in [BASE_DIR / 'futures_bot.log', PROCESS_LOG_DIR / 'bot_process.log', PROCESS_LOG_DIR / 'server_process.log']:
            if f.exists():
                logs.append({'name': f.name, 'path': str(f), 'size': f.stat().st_size, 'mtime': datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec='seconds')})
        return jsonify({
            'ok': True,
            'base_dir': str(BASE_DIR),
            'server_port': cfg.get('server_port', server_port()),
            'bot_pid': pid,
            'bot_pid_running': _pid_running(pid) if pid else False,
            'config_file': str(CONFIG_FILE),
            'runtime_status_file': str(RUNTIME_STATUS_FILE),
            'engine_file_exists': ENGINE_FILE.exists(),
            'profiles_dir': str(_profiles_dir()),
            'logs': logs,
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)})


@app.route("/health")
def health():
    log_path = find_log_file()
    # Touch runtime status with server heartbeat but never control bot lifecycle.
    return jsonify({
        "status": "ok",
        "server_status": "ONLINE",
        "server_heartbeat": datetime.now().isoformat(timespec="seconds") if "datetime" in globals() else time.strftime("%Y-%m-%dT%H:%M:%S"),
        "log": str(log_path),
        "exists": log_path.exists()
    })



@app.route("/control/safe_stop", methods=["POST"])
def control_safe_stop():
    cmd = _update_control(safe_stop=True, close_all_now=False, close_selected_symbols=[])
    return jsonify({"ok": True, "command": cmd})


@app.route("/control/resume", methods=["POST"])
def control_resume():
    cmd = _update_control(safe_stop=False, close_all_now=False, close_selected_symbols=[])
    cfg = _read_json(CONFIG_FILE, {})
    if isinstance(cfg, dict) and cfg.get("safe_stop"):
        cfg["safe_stop"] = False
        _write_json(CONFIG_FILE, cfg)
    return jsonify({"ok": True, "command": cmd})


@app.route("/control/close_all", methods=["POST"])
def control_close_all():
    # Write command for bot, and also close via server immediately as backup.
    cmd = _update_control(safe_stop=False, close_all_now=True, close_selected_symbols=[])
    result = _close_binance_positions()
    return jsonify({"ok": bool(result.get("ok")), "command": cmd, "binance": result})


@app.route("/control/close_symbol", methods=["POST"])
def control_close_symbol():
    data = request.get_json(silent=True) or {}
    sym = (data.get("symbol") or "").upper().strip()
    if not sym:
        return jsonify({"ok": False, "error": "Missing symbol"}), 400
    cmd = _update_control(close_selected_symbols=[sym])
    result = _close_binance_positions([sym])
    return jsonify({"ok": bool(result.get("ok")), "symbol": sym, "command": cmd, "binance": result})


@app.route("/control/close_symbols", methods=["POST"])
def control_close_symbols():
    data = request.get_json(silent=True) or {}
    symbols = data.get("symbols") or []
    symbols = [str(s).upper().strip() for s in symbols if str(s).strip()]
    if not symbols:
        return jsonify({"ok": False, "error": "Missing symbols"}), 400
    cmd = _update_control(close_selected_symbols=symbols)
    result = _close_binance_positions(symbols)
    return jsonify({"ok": bool(result.get("ok")), "symbols": symbols, "command": cmd, "binance": result})




@app.route("/control/close_symbol_pct", methods=["POST"])
def control_close_symbol_pct():
    data = request.get_json(silent=True) or {}
    sym = (data.get("symbol") or "").upper().strip()
    pct_raw = data.get("pct", 1.0)
    if not sym:
        return jsonify({"ok": False, "error": "Missing symbol"}), 400
    try:
        pct = _normalize_close_pct(pct_raw)
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 400

    result = _close_binance_positions([sym], pct=pct)
    pct_percent = int(round(pct * 100))
    if not result.get("ok"):
        error = result.get("error") or "; ".join(
            str(item.get("error", "Unknown error")) for item in result.get("errors", [])
        ) or "Close request failed"
        return jsonify({"ok": False, "error": error, "symbol": sym, "pct": pct_percent, "binance": result}), 502

    closed = result.get("closed") or []
    if not closed:
        return jsonify({"ok": False, "error": f"No open Binance position found for {sym}", "symbol": sym, "pct": pct_percent}), 404

    return jsonify({
        "ok": True,
        "message": f"Close requested for {sym}: {pct_percent}%",
        "symbol": sym,
        "pct": pct_percent,
        "binance": result,
    })


@app.route("/control/close_group", methods=["POST"])
def control_close_group():
    data = request.get_json(silent=True) or {}
    group = str(data.get("group") or "").lower().strip()
    allowed = {"winners", "losers", "longs", "shorts", "all"}
    if group not in allowed:
        return jsonify({"ok": False, "error": "group must be winners, losers, longs, shorts, or all"}), 400
    global binance_client
    if binance_client is None:
        init_binance_client()
    if binance_client is None:
        return jsonify({"ok": False, "error": "Binance client not available"}), 500
    symbols = []
    try:
        for p in binance_client.futures_position_information():
            amt = float(p.get("positionAmt", 0) or 0)
            if abs(amt) < 1e-12:
                continue
            unreal = float(p.get("unRealizedProfit", 0) or 0)
            if group == "winners" and unreal <= 0:
                continue
            if group == "losers" and unreal >= 0:
                continue
            if group == "longs" and amt <= 0:
                continue
            if group == "shorts" and amt >= 0:
                continue
            symbols.append(p.get("symbol"))
        if not symbols:
            return jsonify({"ok": True, "closed": [], "message": "No matching positions"})
        cmd = _update_control(close_selected_symbols=symbols)
        result = _close_binance_positions(symbols, pct=1.0)
        return jsonify({"ok": bool(result.get("ok")), "group": group, "symbols": symbols, "command": cmd, "binance": result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/control/disable_symbols", methods=["POST"])
def control_disable_symbols():
    """Disable selected tokens from NEW trading without closing Binance positions."""
    data = request.get_json(silent=True) or {}
    symbols = data.get("symbols") or []
    symbols = [str(s).upper().strip() for s in symbols if str(s).strip()]
    if not symbols:
        return jsonify({"ok": False, "error": "Missing symbols"}), 400

    cfg = _read_json(CONFIG_FILE, {})
    if not isinstance(cfg, dict):
        cfg = {}
    ovs = cfg.setdefault("symbol_overrides", {})
    for sym in symbols:
        ov = ovs.setdefault(sym, {})
        ov["enabled"] = False
    _write_json(CONFIG_FILE, cfg)
    return jsonify({"ok": True, "disabled": symbols, "config": cfg})


@app.route("/binance_positions")
def binance_positions():
    """Return current open Binance futures positions for manager windows."""
    global binance_client
    if binance_client is None:
        init_binance_client()
    if binance_client is None:
        return jsonify({"ok": False, "error": "Binance client not available", "positions": []})
    try:
        rows = []
        for p in binance_client.futures_position_information():
            amt = float(p.get("positionAmt", 0))
            if abs(amt) < 1e-12:
                continue
            rows.append({
                "symbol": p.get("symbol"),
                "direction": "LONG" if amt > 0 else "SHORT",
                "qty": abs(amt),
                "entry": float(p.get("entryPrice", 0) or 0),
                "mark": float(p.get("markPrice", 0) or 0),
                "unreal": float(p.get("unRealizedProfit", 0) or 0),
            })
        return jsonify({"ok": True, "positions": rows})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "positions": []})


def _deep_merge_config(base, updates):
    """Recursively merge dashboard updates into existing config.

    Preserves unknown/private fields such as telegram_token, telegram_chat_id,
    API settings, symbol overrides, and any future fields the dashboard does not
    know about. A value of None in updates is ignored, so empty UI fields do not
    wipe secrets accidentally.
    """
    if not isinstance(base, dict):
        base = {}
    if not isinstance(updates, dict):
        return base

    merged = dict(base)
    for key, val in updates.items():
        if val is None:
            continue
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge_config(merged[key], val)
        else:
            merged[key] = val
    return merged




def _public_config(cfg):
    """Return config data safe for dashboard responses (no secrets/tokens/chat IDs)."""
    sensitive_parts = ('secret', 'token', 'api_key', 'apikey', 'chat_id', 'chatid', 'password', 'private_key')
    if isinstance(cfg, dict):
        public = {}
        for key, val in cfg.items():
            key_l = str(key).lower()
            if any(part in key_l for part in sensitive_parts):
                continue
            public[key] = _public_config(val)
        return public
    if isinstance(cfg, list):
        return [_public_config(x) for x in cfg]
    return cfg

def _load_config_safe():
    """Read config_override.json with trailing-comma recovery."""
    return _read_json(CONFIG_FILE, {})


def _save_config_merge(updates: dict):
    """Safe server-side merge save. This is the ONLY way UI should write config."""
    if not isinstance(updates, dict):
        updates = {}

    current = _load_config_safe()
    if not isinstance(current, dict):
        current = {}

    merged = _deep_merge_config(current, updates)
    backup = _backup_config_file(CONFIG_FILE)

    tmp = CONFIG_FILE.with_suffix(CONFIG_FILE.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False)
    tmp.replace(CONFIG_FILE)

    preserved = sorted(set(merged.keys()) - set(updates.keys()))
    print(
        f"  Config SAFE-MERGED to {CONFIG_FILE.absolute()}  "
        f"updated_keys={len(updates)} preserved_keys={len(preserved)} backup={backup or 'none'}"
    )
    return merged, backup, preserved


@app.route("/config", methods=["GET", "POST"])
def config_endpoint():
    """GET returns current config. POST deep-merges updates into current config.

    This route accepts POST too so older/newer dashboards cannot accidentally
    choose a different unsafe path.
    """
    if request.method == "GET":
        try:
            cfg = _load_config_safe()
            return jsonify({"ok": True, "config": _public_config(cfg)})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e), "config": {}}), 500

    data = request.get_json(silent=True) or {}
    try:
        merged, backup, preserved = _save_config_merge(data)
        return jsonify({
            "ok": True,
            "merged": True,
            "path": str(CONFIG_FILE.absolute()),
            "backup": backup,
            "preserved_keys": preserved,
            "config": _public_config(merged),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/write_config", methods=["POST"])
def write_config():
    """Compatibility endpoint used by dashboard Save & Apply. SAFE MERGE ONLY."""
    data = request.get_json(silent=True) or {}
    try:
        merged, backup, preserved = _save_config_merge(data)
        return jsonify({
            "ok": True,
            "merged": True,
            "path": str(CONFIG_FILE.absolute()),
            "backup": backup,
            "preserved_keys": preserved,
            "config": _public_config(merged),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/save_config", methods=["POST"])
def save_config_alias():
    """Extra compatibility alias. SAFE MERGE ONLY."""
    return write_config()


@app.route("/apply_config", methods=["POST"])
def apply_config_alias():
    """Extra compatibility alias. SAFE MERGE ONLY."""
    return write_config()


def _read_runtime_status() -> dict:
    """Read bot_runtime_status.json written by the bot. Safe if missing."""
    try:
        if not RUNTIME_STATUS_FILE.exists():
            return {"bot_status": "STOPPED"}
        with open(RUNTIME_STATUS_FILE, "r", encoding="utf-8-sig", errors="replace") as f:
            data = json.load(f)
        # if file is old, mark stale but preserve last state
        try:
            age = time.time() - RUNTIME_STATUS_FILE.stat().st_mtime
            data["bot_status_age_sec"] = int(age)
            if age > 90 and data.get("bot_status") not in ("STOPPED", "CONFIG_ERROR"):
                data["bot_status_stale"] = True
        except Exception:
            pass
        return data
    except Exception as e:
        return {"bot_status": "UNKNOWN", "bot_status_error": str(e)}



# ── Binance Futures Symbol Manager ───────────────────────────────────────────
SYMBOL_CACHE_FILE = BASE_DIR / "runtime" / "binance_futures_symbols_cache.json"
SYMBOL_CACHE_TTL_SEC = 6 * 60 * 60
BUNDLED_USDT_PERP_SYMBOLS = sorted(set("""
BTCUSDT ETHUSDT BNBUSDT SOLUSDT XRPUSDT DOGEUSDT ADAUSDT AVAXUSDT LINKUSDT
TRXUSDT DOTUSDT LTCUSDT BCHUSDT NEARUSDT UNIUSDT AAVEUSDT ETCUSDT FILUSDT
APTUSDT ARBUSDT OPUSDT SUIUSDT SEIUSDT INJUSDT TIAUSDT JUPUSDT WIFUSDT
PEPEUSDT BONKUSDT FLOKIUSDT SHIBUSDT ENAUSDT WLDUSDT FETUSDT RENDERUSDT
RUNEUSDT FIDAUSDT ETHFIUSDT RAVEUSDT 4USDT LAYERUSDT CRVUSDT ZECUSDT
XVGUSDT AVNTUSDT THEUSDT IPUSDT POLUSDT MATICUSDT ATOMUSDT ALGOUSDT
GALAUSDT SANDUSDT MANAUSDT APEUSDT DYDXUSDT PEOPLEUSDT ORDIUSDT PENDLEUSDT
TAOUSDT PYTHUSDT JTOUSDT STRKUSDT NOTUSDT TURBOUSDT MEMEUSDT ONDOUSDT
""".split()))



def _normalize_symbol(sym: str) -> str:
    return str(sym or "").strip().upper().replace("/", "").replace("-", "")


def _parse_symbol_input(value):
    """Parse one or many user-entered symbols safely.
    Accepts comma, semicolon, whitespace, newline, or a list.
    Returns de-duplicated normalized symbols in input order.
    """
    if isinstance(value, list):
        raw_parts = []
        for item in value:
            raw_parts.extend(re.split(r"[,;\s]+", str(item or "")))
    else:
        raw_parts = re.split(r"[,;\s]+", str(value or ""))
    out = []
    seen = set()
    for part in raw_parts:
        sym = _normalize_symbol(part)
        if not sym or sym in seen:
            continue
        seen.add(sym)
        out.append(sym)
    return out


def _load_symbol_cache():
    try:
        data = _read_json(SYMBOL_CACHE_FILE, {})
        if isinstance(data, dict) and isinstance(data.get("symbols"), list):
            return data
    except Exception:
        pass
    return {"symbols": [], "updated_at": 0, "source": "none"}


def _save_symbol_cache(symbols, source="binance"):
    try:
        SYMBOL_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = {"symbols": sorted(set(symbols)), "updated_at": time.time(), "source": source}
        with open(SYMBOL_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        return payload
    except Exception:
        return {"symbols": sorted(set(symbols)), "updated_at": time.time(), "source": source}


def _extract_usdt_perp_symbols(exchange_info: dict):
    symbols = []
    for item in exchange_info.get("symbols", []):
        if item.get("quoteAsset") != "USDT":
            continue
        if item.get("contractType") != "PERPETUAL":
            continue
        if item.get("status") != "TRADING":
            continue
        sym = _normalize_symbol(item.get("symbol"))
        if sym.endswith("USDT"):
            symbols.append(sym)
    return sorted(set(symbols))


def _fetch_json_url(url: str, allow_insecure_ssl: bool = False):
    req = urllib.request.Request(url, headers={"User-Agent": "APEX-v3-Web-Terminal"})
    kwargs = {"timeout": 12}
    if allow_insecure_ssl:
        kwargs["context"] = ssl._create_unverified_context()
    with urllib.request.urlopen(req, **kwargs) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw)


def _fetch_binance_usdt_perp_symbols(force=False):
    cache = _load_symbol_cache()
    cached_symbols = cache.get("symbols") or []
    age = time.time() - float(cache.get("updated_at") or 0)
    if cached_symbols and not force and age < SYMBOL_CACHE_TTL_SEC:
        cache["cached"] = True
        return cache

    urls = []
    try:
        cfg = _load_config_safe()
        if cfg.get("testnet") is True:
            urls.append("https://testnet.binancefuture.com/fapi/v1/exchangeInfo")
    except Exception:
        pass
    urls.append("https://fapi.binance.com/fapi/v1/exchangeInfo")

    errors = []
    for url in urls:
        for insecure in (False, True):
            try:
                data = _fetch_json_url(url, allow_insecure_ssl=insecure)
                symbols = _extract_usdt_perp_symbols(data)
                if symbols:
                    payload = _save_symbol_cache(symbols, source=(url + (" insecure_ssl" if insecure else "")))
                    payload["cached"] = False
                    payload["fallback"] = False
                    return payload
            except Exception as e:
                errors.append(f"{url} {'insecure' if insecure else 'secure'}: {e}")

    # If online fetch fails, keep existing cache. If no cache exists, use bundled list.
    if cached_symbols:
        cache["cached"] = True
        cache["fallback"] = False
        cache["error"] = errors[-1] if errors else "Unable to fetch Binance symbols"
        return cache

    payload = _save_symbol_cache(BUNDLED_USDT_PERP_SYMBOLS, source="bundled_fallback")
    payload["cached"] = True
    payload["fallback"] = True
    payload["error"] = errors[-1] if errors else "Using bundled fallback list"
    return payload


def _validate_futures_symbol(sym: str):
    sym = _normalize_symbol(sym)
    if not sym:
        return False, sym, "Empty symbol"
    if not sym.endswith("USDT"):
        return False, sym, "Only USDT perpetual symbols are allowed"
    payload = _fetch_binance_usdt_perp_symbols(force=False)
    allowed = set(payload.get("symbols") or [])
    if allowed and sym not in allowed:
        return False, sym, "Symbol is not an active Binance USDT perpetual contract"
    return True, sym, "ok"


@app.route("/terminal/symbols")
def terminal_symbols():
    force = str(request.args.get("refresh", "")).lower() in {"1", "true", "yes"}
    q = _normalize_symbol(request.args.get("q", ""))
    payload = _fetch_binance_usdt_perp_symbols(force=force)
    symbols = payload.get("symbols") or []
    if q:
        symbols = [s for s in symbols if q in s]
    return jsonify({
        "ok": True,
        "symbols": symbols[:500],
        "count": len(symbols),
        "cached": payload.get("cached", True),
        "updated_at": payload.get("updated_at"),
        "source": payload.get("source"),
        "fallback": payload.get("fallback", False),
        "error": payload.get("error"),
    })


@app.route("/terminal/tokens/add", methods=["POST"])
def terminal_tokens_add():
    data = request.get_json(silent=True) or {}
    requested = _parse_symbol_input(data.get("symbol") or data.get("symbols") or "")
    if not requested:
        return jsonify({"ok": False, "error": "No symbol supplied"}), 400

    cfg = _load_config_safe()
    symbols = [_normalize_symbol(s) for s in cfg.get("symbols", []) if _normalize_symbol(s)]
    symbol_set = set(symbols)
    added, duplicates, invalid = [], [], []

    for sym in requested:
        ok, norm, msg = _validate_futures_symbol(sym)
        if not ok:
            invalid.append({"symbol": norm or sym, "error": msg})
            continue
        if norm in symbol_set:
            duplicates.append(norm)
            continue
        symbols.append(norm)
        symbol_set.add(norm)
        added.append(norm)

    if not added:
        status = 409 if duplicates and not invalid else 400
        return jsonify({
            "ok": False,
            "error": "No new valid symbols added",
            "requested": requested,
            "added": added,
            "duplicates": duplicates,
            "invalid": invalid,
            "symbols": symbols,
        }), status

    merged, backup, preserved = _save_config_merge({"symbols": symbols})
    return jsonify({
        "ok": True,
        "symbol": added[0] if len(added) == 1 else None,
        "added": added,
        "duplicates": duplicates,
        "invalid": invalid,
        "symbols": merged.get("symbols", symbols),
        "backup": backup,
    })


@app.route("/terminal/tokens/remove", methods=["POST"])
def terminal_tokens_remove():
    data = request.get_json(silent=True) or {}
    sym = _normalize_symbol(data.get("symbol"))
    cfg = _load_config_safe()
    symbols = [_normalize_symbol(s) for s in cfg.get("symbols", []) if _normalize_symbol(s)]
    if sym not in symbols:
        return jsonify({"ok": False, "error": "Token is not in this bot basket", "symbol": sym, "symbols": symbols}), 404
    symbols = [s for s in symbols if s != sym]
    disabled = [_normalize_symbol(s) for s in cfg.get("disabled_symbols", []) if _normalize_symbol(s) and _normalize_symbol(s) != sym]
    merged, backup, preserved = _save_config_merge({"symbols": symbols, "disabled_symbols": disabled})
    return jsonify({"ok": True, "symbol": sym, "symbols": merged.get("symbols", symbols), "disabled_symbols": merged.get("disabled_symbols", disabled), "backup": backup})


@app.route("/terminal/tokens/toggle", methods=["POST"])
def terminal_tokens_toggle():
    data = request.get_json(silent=True) or {}
    sym = _normalize_symbol(data.get("symbol"))
    enabled = bool(data.get("enabled", True))
    cfg = _load_config_safe()
    symbols = [_normalize_symbol(s) for s in cfg.get("symbols", []) if _normalize_symbol(s)]
    if sym not in symbols:
        return jsonify({"ok": False, "error": "Token is not in this bot basket", "symbol": sym}), 404
    disabled = [_normalize_symbol(s) for s in cfg.get("disabled_symbols", []) if _normalize_symbol(s)]
    disabled_set = set(disabled)
    if enabled:
        disabled_set.discard(sym)
    else:
        disabled_set.add(sym)
    disabled = sorted(disabled_set)
    merged, backup, preserved = _save_config_merge({"disabled_symbols": disabled})
    return jsonify({"ok": True, "symbol": sym, "enabled": enabled, "disabled_symbols": merged.get("disabled_symbols", disabled), "backup": backup})


@app.route("/status")
def status():
    data = dict(state)

    # Dashboard source-of-truth cleanup:
    # - server may parse stale [HOLD] lines from old log sessions
    # - Binance live positions are the only reliable live position count
    # - therefore expose open_pos from the current positions list, not stale log text
    positions = data.get("positions", []) or []
    if not isinstance(positions, list):
        positions = list(positions.values())
    data["positions"] = positions
    data["open_pos"] = len(positions)
    data["total_unrealized"] = sum(float(p.get("unreal_usdt", 0) or 0) for p in positions)
    data["total_if_closed"] = float(data.get("daily_pnl", 0) or 0) + data["total_unrealized"]

    # Keep basket symbols from config when available; scans are only recent observations
    cfg_file = _read_json(CONFIG_FILE, {}) if "_read_json" in globals() else {}
    cfg_symbols = cfg_file.get("symbols") if isinstance(cfg_file, dict) else None
    data["symbols"] = list(cfg_symbols or state.get("scans", {}).keys())

    # Recalculate max_pos for current regime from config, so dashboard shows 0/6 etc.
    try:
        regime_key = str(data.get("regime", "normal")).lower()
        mp = cfg_file.get("max_positions", {}) if isinstance(cfg_file, dict) else {}
        if isinstance(mp, dict) and regime_key in mp:
            data["max_pos"] = int(mp.get(regime_key) or data.get("max_pos", 0) or 0)
    except Exception:
        pass

    # Include parsed config from log for slider sync, plus real runtime status
    cfg = _parse_cfg()
    runtime = _read_runtime_status()
    data["cfg"] = cfg
    data["runtime"] = runtime
    data["bot_status"] = runtime.get("bot_status", "STOPPED")
    try:
        truth = _bot_process_truth()
        runtime_status = str(runtime.get("bot_status", "STOPPED")).upper()
        runtime_running = runtime_status == "RUNNING"
        live_running = bool(runtime_running or truth.get("bot_running") or truth.get("bot_pid_running"))
        data.update(truth)
        data["bot_running"] = live_running
        data["engine_running"] = live_running
        # RUNNING from runtime status or a live PID always wins; a stale/missing
        # PID file or old STOPPED value must not override a live RUNNING state.
        if live_running:
            data["bot_status"] = "RUNNING"
        elif runtime_status in ("SAFE_STOP", "CONFIG_ERROR", "ERROR"):
            data["bot_status"] = runtime_status
        else:
            data["bot_status"] = "STOPPED"
    except Exception as e:
        data["bot_process_error"] = str(e)
    data["config_error"] = runtime.get("config_error")
    data["bot_heartbeat"] = runtime.get("heartbeat") or runtime.get("last_update") or runtime.get("updated_at")
    data["last_shutdown_reason"] = runtime.get("last_shutdown_reason") or runtime.get("reason") or runtime.get("message") or ""
    data["server_status"] = "ONLINE"
    data["server_heartbeat"] = datetime.now().isoformat(timespec="seconds") if "datetime" in globals() else time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        data["daily_metrics"] = _derive_daily_metrics_from_trades()
        data["circuit"] = _derive_circuit_from_trades((cfg_file or {}).get("circuit_breaker_max_losses", 3) if isinstance(cfg_file, dict) else 3)
    except Exception as e:
        data["daily_metrics_error"] = str(e)
    return jsonify(data)


def _parse_cfg() -> dict:
    """Extract last known config values from log file."""
    cfg = {}
    if not LOG_FILE.exists():
        return cfg
    try:
        with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                # Bot started line has key config values
                if "=== Bot started ===" in line:
                    if "TP=+" in line:
                        import re
                        m = re.search(r"TP=\+([\d.]+)%", line)
                        if m: cfg["take_profit_pct"] = float(m.group(1))/100
                        m = re.search(r"SL=-([\d.]+)%", line)
                        if m: cfg["stop_loss_pct"] = float(m.group(1))/100
                        m = re.search(r"leverage=(\d+)x", line)
                        if m: cfg["leverage"] = int(m.group(1))
                # CONFIG update lines
                if "[CONFIG]" in line and "updated:" in line:
                    import re
                    m = re.search(r"(\w+) updated: .* -> (.*)", line)
                    if m:
                        key = m.group(1)
                        try:
                            val = json.loads(m.group(2).replace("'", '"'))
                            cfg[key] = val
                        except Exception:
                            pass
    except Exception:
        pass
    return cfg



def _derive_daily_metrics_from_trades():
    """Dashboard-friendly daily metrics derived from parsed closed trades."""
    today = datetime.now().date().isoformat() if "datetime" in globals() else time.strftime("%Y-%m-%d")
    trades = state.get("trades", []) or []
    todays = []
    for t in trades:
        ts = str(t.get("closed_at") or t.get("ts") or t.get("time") or "")
        if ts.startswith(today) or not ts:
            todays.append(t)
    def net(t):
        try: return float(t.get("net", t.get("pnl", t.get("net_pnl", 0))) or 0)
        except Exception: return 0.0
    vals = [net(t) for t in todays]
    wins = [v for v in vals if v > 0]
    losses = [v for v in vals if v < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    trades_count = len(vals)
    per_symbol = {}
    for t, v in zip(todays, vals):
        sym = str(t.get("symbol", "UNKNOWN"))
        st = per_symbol.setdefault(sym, {"pnl": 0.0, "wins": 0, "losses": 0, "trades": 0})
        st["pnl"] += v
        st["trades"] += 1
        if v > 0: st["wins"] += 1
        if v < 0: st["losses"] += 1
    return {
        "date": today,
        "realized_pnl": round(sum(vals), 8),
        "trades": trades_count,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round((len(wins) / trades_count * 100) if trades_count else 0, 2),
        "profit_factor": round((gross_profit / gross_loss) if gross_loss else (999 if gross_profit else 0), 4),
        "expectancy": round((sum(vals) / trades_count) if trades_count else 0, 8),
        "gross_profit": round(gross_profit, 8),
        "gross_loss": round(gross_loss, 8),
        "per_symbol": per_symbol,
    }


def _derive_circuit_from_trades(max_losses=3):
    """Simple consecutive-loss view for dashboard circuit card."""
    circuit = {}
    trades = sorted(state.get("trades", []) or [], key=lambda t: str(t.get("closed_at") or t.get("ts") or ""))
    for t in trades:
        sym = str(t.get("symbol", "UNKNOWN"))
        try: v = float(t.get("net", t.get("pnl", t.get("net_pnl", 0))) or 0)
        except Exception: v = 0.0
        rec = circuit.setdefault(sym, {"consecutive_losses": 0, "tripped": False})
        if v < 0:
            rec["consecutive_losses"] += 1
        elif v > 0:
            rec["consecutive_losses"] = 0
        rec["tripped"] = rec["consecutive_losses"] >= max_losses
    return {k:v for k,v in circuit.items() if v.get("consecutive_losses", 0) > 0 or v.get("tripped")}


@app.route("/journal")
def journal():
    """Return dashboard trade-journal compatible rows from parsed trades."""
    try:
        limit = int(request.args.get("limit", 50))
    except Exception:
        limit = 50
    out = []
    for t in (state.get("trades", []) or [])[-limit:]:
        net = t.get("net", t.get("pnl", t.get("net_pnl", 0)))
        out.append({
            "ts": t.get("closed_at") or t.get("ts") or t.get("time") or "",
            "symbol": t.get("symbol", ""),
            "direction": t.get("side") or t.get("direction") or "",
            "event": "CLOSE",
            "entry": t.get("entry", t.get("entry_price")),
            "exit": t.get("exit", t.get("exit_price")),
            "pnl_pct": t.get("pnl_pct", t.get("pct", 0)),
            "net_pnl": net,
            "reason": t.get("reason", t.get("exit_reason", "")),
        })
    return jsonify({"ok": True, "count": len(out), "trades": out})

def _analytics_payload():
    """Read-only dashboard analytics assembled from already parsed status state."""
    return {
        "symbol_stats": state.get("symbol_stats", {}),
        "risk_alerts": state.get("risk_alerts", []),
        "equity_current": state.get("equity_current", 0),
        "equity_peak": state.get("equity_peak", 0),
        "equity_low": state.get("equity_low", 0),
        "equity_change": state.get("equity_change", 0),
        "equity_drawdown_pct": state.get("equity_drawdown_pct", 0),
        "bot_age_sec": state.get("bot_age_sec"),
        "bot_stale": state.get("bot_stale", True),
        "trades": state.get("trades", []),
        "scans": state.get("scans", {}),
        "scan_log": state.get("scan_log", []),
    }


@app.route("/analytics")
def analytics():
    return jsonify(_analytics_payload())


@app.route("/analytics/full")
def analytics_full():
    return jsonify(_analytics_payload())



# ── Web Terminal Backtester Runner ───────────────────────────────────────────
BACKTEST_PROC = None
BACKTEST_LOG = PROCESS_LOG_DIR / "backtester_stdout.log"

@app.route("/terminal/backtest/run", methods=["POST"])
def terminal_backtest_run():
    """Start the local backtester in this bot folder and export report files."""
    global BACKTEST_PROC
    try:
        if BACKTEST_PROC is not None and BACKTEST_PROC.poll() is None:
            return jsonify({"ok": False, "error": "Backtester is already running."}), 409
        data = request.get_json(silent=True) or {}
        days = int(data.get("days") or 30)
        if days not in (7,14,30,60,90,180,360):
            days = 30
        balance = float(data.get("balance") or 5000)
        raw_symbols = data.get("symbols") or ""
        if isinstance(raw_symbols, str):
            symbols = [s.strip().upper() for s in re.split(r"[,\s]+", raw_symbols) if s.strip()]
        elif isinstance(raw_symbols, list):
            symbols = [str(s).strip().upper() for s in raw_symbols if str(s).strip()]
        else:
            symbols = []
        if not symbols:
            cfg = load_config()
            symbols = [str(s).upper() for s in cfg.get("symbols", [])]
        script = BASE_DIR / "backtester.py"
        if not script.exists():
            return jsonify({"ok": False, "error": "backtester.py not found", "path": str(script)}), 404
        out_json = BASE_DIR / "backtest_results" / "latest_backtest.json"
        out_json.parent.mkdir(parents=True, exist_ok=True)
        PROCESS_LOG_DIR.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, str(script), "--days", str(days), "--balance", str(balance)]
        if symbols:
            cmd += ["--symbols"] + symbols
        if not bool(data.get("chart")):
            cmd += ["--no-chart"]
        cmd += ["--out-json", str(out_json)]
        with BACKTEST_LOG.open("a", encoding="utf-8", errors="ignore") as f:
            f.write("\n=== APEX WEB BACKTEST START %s ===\n" % datetime.now().isoformat(timespec="seconds"))
            f.write("CMD: %s\n" % " ".join(cmd))
        log_handle = BACKTEST_LOG.open("a", encoding="utf-8", errors="ignore")
        BACKTEST_PROC = subprocess.Popen(cmd, cwd=str(BASE_DIR), stdout=log_handle, stderr=subprocess.STDOUT)
        return jsonify({"ok": True, "message": "Backtester started", "pid": BACKTEST_PROC.pid, "symbols": symbols, "out_json": str(out_json)})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/terminal/backtest/log")
def terminal_backtest_log():
    try:
        if not BACKTEST_LOG.exists():
            return jsonify({"ok": True, "log": ""})
        txt = BACKTEST_LOG.read_text(encoding="utf-8", errors="ignore")[-30000:]
        running = BACKTEST_PROC is not None and BACKTEST_PROC.poll() is None
        return jsonify({"ok": True, "running": running, "log": txt})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/backtest")
def backtest_status():
    """Return latest exported backtest report, created by backtester.py."""
    path = BACKTEST_FILE
    alt = BASE_DIR / "backtest_results" / "latest_backtest.json"
    if not path.exists() and alt.exists():
        path = alt
    if not path.exists():
        return jsonify({
            "ok": False,
            "error": "No backtest_results.json found yet. Run a backtest first.",
            "path": str(BACKTEST_FILE.absolute())
        })
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            data.setdefault("ok", True)
            data["file_mtime"] = datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
            data["path"] = str(path.absolute())
        return jsonify(data)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "path": str(path.absolute())}), 500


@app.route("/token/<symbol>")
def token_status(symbol):
    sym  = symbol.upper()
    scan = state["scans"].get(sym, {})
    return jsonify({
        "symbol":  sym,
        "dot":     scan.get("dot", "grey"),
        "desc":    scan.get("desc", ("waiting", "—")),
        "signal":  scan.get("signal", "—"),
        "bias":    scan.get("bias", "—"),
        "rsi":     scan.get("rsi", 0),
        "adx":     scan.get("adx", 0),
        "reason":  scan.get("reason", "—"),
        "ts":      scan.get("ts"),
    })


@app.route("/scans")
def scans():
    return jsonify({"scans": state["scan_log"][-30:]})


def _state_positions_list():
    """Return bot/log tracked positions as a normalized list."""
    try:
        raw = state.get("positions", []) if isinstance(state, dict) else []
        if isinstance(raw, dict):
            rows = list(raw.values())
        elif isinstance(raw, list):
            rows = raw
        else:
            rows = []
        out = []
        for p in rows:
            if not isinstance(p, dict):
                continue
            q = p.get("qty", p.get("size", p.get("positionAmt")))
            try:
                if q is not None and abs(float(q)) < 1e-12:
                    continue
            except Exception:
                pass
            pp = dict(p)
            pp.setdefault("source", "bot")
            out.append(pp)
        return out
    except Exception:
        return []


def _exchange_positions_list():
    """Return all open exchange positions, even if not in this bot basket.

    This is important for ONE_WAY/shared-account testnet: Binance positions are
    account-level. The Risk Manager should show every open exchange position so
    the operator does not think only bot-tracked positions exist.
    """
    global binance_client
    try:
        if binance_client is None:
            init_binance_client()
        if binance_client is None:
            return []
        cfg = _read_json(CONFIG_FILE, {})
        basket = {str(x).upper().strip() for x in (cfg.get("symbols") or []) if str(x).strip()} if isinstance(cfg, dict) else set()
        rows = []
        for p in binance_client.futures_position_information():
            try:
                amt = float(p.get("positionAmt", 0) or 0)
            except Exception:
                amt = 0.0
            if abs(amt) < 1e-12:
                continue
            sym = str(p.get("symbol") or "").upper().strip()
            entry = float(p.get("entryPrice", 0) or 0)
            mark = float(p.get("markPrice", 0) or 0)
            unreal = float(p.get("unRealizedProfit", 0) or 0)
            pct = 0.0
            try:
                if entry and abs(amt):
                    pct = ((mark - entry) / entry * 100.0) if amt > 0 else ((entry - mark) / entry * 100.0)
            except Exception:
                pct = 0.0
            rows.append({
                "symbol": sym,
                "direction": "LONG" if amt > 0 else "SHORT",
                "side": "LONG" if amt > 0 else "SHORT",
                "qty": abs(amt),
                "size": abs(amt),
                "entry": entry,
                "entry_price": entry,
                "mark": mark,
                "mark_price": mark,
                "price": mark,
                "unreal_usdt": unreal,
                "unrealized_pnl": unreal,
                "pnl": unreal,
                "pnl_pct": pct,
                "source": "exchange",
                "external": bool(basket and sym not in basket),
                "basket_managed": (sym in basket) if basket else False,
            })
        return rows
    except Exception as e:
        print(f"[POSITIONS] exchange sync failed: {e}")
        return []


def _merge_positions_for_ui():
    """Merge bot-tracked rows and exchange rows. Exchange is source of truth for qty/PnL."""
    merged = {}
    for row in _state_positions_list() + _exchange_positions_list():
        if not isinstance(row, dict):
            continue
        sym = str(row.get("symbol") or "").upper().strip()
        if not sym:
            continue
        side = str(row.get("side") or row.get("direction") or "BOTH").upper().strip()
        key = sym + "|" + side
        if key in merged:
            base = dict(merged[key])
            # keep bot TP/SL labels if exchange row lacks them; exchange values override live price/PnL/qty
            for k, v in row.items():
                if v not in (None, "", "—"):
                    base[k] = v
            merged[key] = base
        else:
            merged[key] = dict(row)
    rows = list(merged.values())
    rows.sort(key=lambda r: (str(r.get("external", False)), str(r.get("symbol", ""))))
    return rows


@app.route("/positions")
def positions():
    rows = _merge_positions_for_ui()
    return jsonify({"ok": True, "positions": rows, "count": len(rows), "source": "bot+exchange"})


@app.route("/trades")
def trades():
    return jsonify({"trades": state["trades"][-50:]})


@app.route("/equity")
def equity():
    return jsonify({"equity": state["equity"]})


# ── Entry point ───────────────────────────────────────────────────────────────

# ---- APEX_SERVER_DEDUPE_PATCH_V1 -------------------------------------------------
# Makes dashboard status responses stable: open positions are deduplicated by
# SYMBOL+SIDE and live/binance positions are used as the display source of truth.
def _apex_num(v):
    try:
        if v is None:
            return None
        if isinstance(v, (int, float)):
            return float(v)
        s = str(v).replace('$', '').replace('%', '').strip()
        if not s or s == '---':
            return None
        return float(s)
    except Exception:
        return None


def _apex_sym(p):
    return str((p or {}).get('symbol') or (p or {}).get('sym') or (p or {}).get('ticker') or '').upper().strip()


def _apex_side(p):
    return str((p or {}).get('side') or (p or {}).get('positionSide') or (p or {}).get('direction') or 'BOTH').upper().strip()


def _apex_score(p):
    if not isinstance(p, dict):
        return 0
    score = 0
    for k in ('entry','entry_price','entryPrice','price','mark_price','markPrice','unrealized','unrealized_pnl','unrealizedPnl','qty','quantity','amount','positionAmt'):
        n = _apex_num(p.get(k))
        if n is not None and abs(n) > 0:
            score += 2
        elif p.get(k) not in (None, '', '---'):
            score += 1
    return score


def _apex_merge_position(a, b):
    best, other = (b, a) if _apex_score(b) >= _apex_score(a) else (a, b)
    out = dict(other or {})
    out.update(best or {})
    for k, v in (other or {}).items():
        cur = out.get(k)
        if cur in (None, '', '---', 0, '0', '$0.00') and v not in (None, '', '---'):
            out[k] = v
    return out


def _apex_dedupe_positions(items):
    if not isinstance(items, list):
        return items
    m = {}
    for p in items:
        if not isinstance(p, dict):
            continue
        sym = _apex_sym(p)
        if not sym:
            continue
        qty = _apex_num(p.get('qty', p.get('quantity', p.get('amount', p.get('positionAmt', p.get('size'))))))
        if qty is not None and abs(qty) == 0 and _apex_score(p) <= 2:
            continue
        key = sym + '|' + _apex_side(p)
        m[key] = _apex_merge_position(m[key], p) if key in m else p
    return list(m.values())


def _apex_normalize_status_payload(data):
    if not isinstance(data, dict):
        return data
    keys = ('positions', 'open_positions', 'live_positions', 'binance_positions')
    canonical = None
    for k in keys:
        if isinstance(data.get(k), list):
            data[k] = _apex_dedupe_positions(data[k])
            if canonical is None or len(data[k]) > len(canonical):
                canonical = data[k]
    if isinstance(data.get('live_positions'), list):
        canonical = data['live_positions']
    elif isinstance(data.get('binance_positions'), list):
        canonical = data['binance_positions']
    if canonical is not None:
        n = len(canonical)
        data['positions'] = canonical
        data['open_positions'] = canonical
        data['live_positions'] = canonical
        data['open_positions_count'] = n
        data['live_open_positions_count'] = n
        data['position_count'] = n
        data['positions_open'] = n
        data['open_pos'] = n
    return data

try:
    from flask import request as _apex_request
    @app.after_request
    def _apex_dedupe_status_response(resp):
        try:
            path = getattr(_apex_request, 'path', '') or ''
            if not any(x in path.lower() for x in ('status', 'live', 'positions', 'state')):
                return resp
            if 'application/json' not in (resp.mimetype or ''):
                return resp
            data = resp.get_json(silent=True)
            if data is None:
                return resp
            data = _apex_normalize_status_payload(data)
            import json as _apex_json
            resp.set_data(_apex_json.dumps(data, ensure_ascii=False))
            resp.mimetype = 'application/json'
        except Exception:
            pass
        return resp
except Exception:
    pass
# ---- END APEX_SERVER_DEDUPE_PATCH_V1 ---------------------------------------------


# ---- APEX FIX16 WEB TERMINAL HEADERS -----------------------------------------
# Local Web Terminal uses inline handlers in a trusted localhost UI. Some browsers
# or extensions can apply strict CSP and break all buttons. Send an explicit
# localhost-friendly policy and disable caching so the newest terminal is loaded.
try:
    from flask import request as _fix16_req
    @app.after_request
    def _apex_fix16_terminal_headers(resp):
        try:
            path = getattr(_fix16_req, 'path', '') or ''
            if path.startswith('/terminal') or path.endswith('apex_web_terminal.html'):
                resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
                resp.headers['Pragma'] = 'no-cache'
                resp.headers['Expires'] = '0'
            # Explicit CSP for local terminal. Allows existing inline handlers and
            # eval-like browser/devtools behaviors while still limiting to localhost.
            resp.headers['Content-Security-Policy'] = (
                "default-src 'self' http://127.0.0.1:* http://localhost:*; "
                "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://s3.tradingview.com http://127.0.0.1:* http://localhost:*; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com http://127.0.0.1:* http://localhost:*; "
                "font-src 'self' https://fonts.gstatic.com data:; "
                "img-src 'self' data: blob: http://127.0.0.1:* http://localhost:*; "
                "connect-src 'self' http://127.0.0.1:* http://localhost:*; "
                "frame-src 'self' https://s.tradingview.com https://www.tradingview.com; "
                "object-src 'none'"
            )
        except Exception:
            pass
        return resp
except Exception:
    pass
# ---- END APEX FIX16 WEB TERMINAL HEADERS -------------------------------------

if __name__ == "__main__":
    print(f"\n  Bot Server starting on http://127.0.0.1:{PORT}")
    print(f"  Reading: {find_log_file().absolute()} (auto-detects latest log)")
    print(f"  Refresh: every {REFRESH_SEC}s")
    print(f"\n  Endpoints:")
    print(f"    http://127.0.0.1:{PORT}/health")
    print(f"    http://127.0.0.1:{PORT}/status")
    print(f"    http://127.0.0.1:{PORT}/token/BTCUSDT")
    print(f"\n  Press Ctrl+C to stop\n")
    init_binance_client()
    parse_log()  # Initial parse before first request
    app.run(host="127.0.0.1", port=PORT, debug=False)


def _apex_attach_order_guard_status(data, client=None):
    """Attach order-guard summary to /status response if Binance client is available."""
    try:
        if client is None:
            # common names used in older builds
            client = globals().get("client") or globals().get("binance_client") or globals().get("futures_client")
        if client is None:
            return data
        og = cleanup_protective_orders(client, log=None)
        data["protective_orders"] = og
        # Dashboard clarity: if positions are present, add approximate TP/SL dollars when TP/SL prices exist
        poss = data.get("positions") or data.get("open_positions") or []
        for p in poss:
            tp_price = p.get("tp") or p.get("take_profit") or p.get("take_profit_price")
            sl_price = p.get("sl") or p.get("stop_loss") or p.get("stop_loss_price")
            p.update(calc_tp_sl_usd_for_position(p, tp_price, sl_price))
    except Exception as e:
        data["protective_orders_error"] = str(e)
    return data
