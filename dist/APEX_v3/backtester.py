# -*- coding: utf-8 -*-
"""
APEX TRADING ENGINE - BACKTESTER v2.1 FULL HISTORY
Tests full APEX strategy on real Binance historical data.

Usage:
  python backtester.py                         # 90 days, $5000
  python backtester.py --days 30               # 30 days
  python backtester.py --days 60 --balance 4880
  python backtester.py --days 90 --no-chart    # text only
  python backtester.py --days 90 --symbols BTCUSDT ETHUSDT SOLUSDT

Install deps:
  pip install python-binance pandas ta python-dotenv matplotlib
"""

import os, sys, json, argparse
import socket
socket.setdefaulttimeout(15)  # 15s global timeout for all network calls
from datetime import datetime
from pathlib import Path
from dataclasses import dataclass
from typing import Optional

import pandas as pd
import ta as ta_lib
from dotenv import load_dotenv

try:
    import matplotlib
    # Try TkAgg first, fall back to default
    try:
        matplotlib.use("TkAgg")
    except Exception:
        pass
    import matplotlib.pyplot as plt
    import matplotlib.gridspec as gs
    HAS_PLOT = True
except ImportError:
    HAS_PLOT = False

try:
    from binance.client import Client
    HAS_BINANCE = True
except ImportError:
    HAS_BINANCE = False

try:
    from runtime_paths import BASE_DIR as BOT_DIR, BACKTEST_FILE, BACKTEST_DIR
except Exception:
    BOT_DIR = Path(__file__).resolve().parent
    BACKTEST_FILE = BOT_DIR / "backtest_results.json"
    BACKTEST_DIR = BOT_DIR / "backtest_results"
try:
    BACKTEST_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

# -- Config --------------------------------------------------------------------
CONFIG = {
    "symbols": [
        "BTCUSDT","ETHUSDT","SOLUSDT","AVAXUSDT","SUIUSDT","POLUSDT",
        "ZECUSDT","ARBUSDT","ETCUSDT","FETUSDT","ADAUSDT","1000LUNCUSDT",
        "CRVUSDT","ORDIUSDT","ETHFIUSDT","BIOUSDT"
    ],
    "leverage":2, "take_profit_pct":0.015, "stop_loss_pct":0.008,
    "trailing_stop_enabled":True, "trailing_activation_pct":0.008,
    "trailing_distance_pct":0.004, "rsi_period":14, "adx_period":14,
    "atr_period":14, "atr_sl_mult":1.5, "atr_sl_min":0.005, "atr_sl_max":0.025,
    "ema_fast":9, "ema_slow":21, "ema_trend":200,
    "rsi_oversold":30, "rsi_overbought":70, "rsi_momentum_min":52,
    "adx_min_entry":20, "adx_weak":20, "adx_strong":30, "adx_momentum":35,
    "cooldown_sl":3, "cooldown_tp":1, "cooldown_trail":2, "cooldown_signal":2,
    "trade_size_pct":{"weak":0.04,"normal":0.06,"strong":0.10},
    "max_positions":{"weak":4,"normal":4,"strong":6},
    "bear_filter_enabled":True, "bear_rsi_long":25,
    "bear_size_factor":0.5, "bear_max_pos_factor":0.5,
    "bull_no_shorts": True,
    "volume_period":20, "volume_factor":0.0, "fee_pct":0.0004,
    "interval":"15m", "htf_interval":"1h",
    "market_mode":"auto", "mixed_mode_enabled":True,
    "market_bias_mode":"auto",
    "market_bias_pct":50,
    "manual_bias_influence_pct":50,  # 0=BULL 100%, 50=MIXED, 100=BEAR 100%
    "min_manual_bias_size_factor":0.10,
    "symbol_overrides":{},
    "trading_hours_enabled":False,
    "trading_windows":[["00:00","23:59"]],
}


_cfg = BOT_DIR / "config_override.json"
if _cfg.exists():
    try:
        overrides = json.loads(_cfg.read_text(encoding="utf-8-sig"))
        for k, v in overrides.items():
            if k != "testnet":
                CONFIG[k] = v
        print(f"  Loaded config_override.json — {len(CONFIG['symbols'])} tokens")
    except Exception as e:
        print(f"  Config load warning: {e}")
else:
    print("  config_override.json not found — using default 16 tokens")


def add_indicators(df):
    c = CONFIG
    df["rsi"]       = ta_lib.momentum.RSIIndicator(df["close"], c["rsi_period"]).rsi()
    df["adx"]       = ta_lib.trend.ADXIndicator(df["high"],df["low"],df["close"],c["adx_period"]).adx()
    df["ema_fast"]  = ta_lib.trend.EMAIndicator(df["close"],c["ema_fast"]).ema_indicator()
    df["ema_slow"]  = ta_lib.trend.EMAIndicator(df["close"],c["ema_slow"]).ema_indicator()
    df["ema_trend"] = ta_lib.trend.EMAIndicator(df["close"],c["ema_trend"]).ema_indicator()
    df["vol_avg"]   = df["volume"].rolling(c["volume_period"]).mean()
    df["atr"]       = ta_lib.volatility.AverageTrueRange(df["high"],df["low"],df["close"],c["atr_period"]).average_true_range()
    return df.dropna()


def get_regime(df):
    if df is None or len(df) < 1: return "normal"
    adx = df["adx"].iloc[-1]
    if adx >= CONFIG["adx_strong"]: return "strong"
    if adx >= CONFIG["adx_weak"]:   return "normal"
    return "weak"


def get_htf_bias(df1h):
    if df1h is None or len(df1h) < 50: return "NEUTRAL"
    r = df1h.iloc[-1]
    if r["close"] > r["ema_trend"] and r["ema_fast"] > r["ema_slow"]: return "BULL"
    if r["close"] < r["ema_trend"] and r["ema_fast"] < r["ema_slow"]: return "BEAR"
    return "NEUTRAL"


def cfg_for_symbol(symbol: str) -> dict:
    out = dict(CONFIG)
    ov = (CONFIG.get("symbol_overrides") or {}).get(symbol, {}) or {}
    for k, v in ov.items():
        if k != "enabled":
            out[k] = v
    return out


def symbol_enabled(symbol: str) -> bool:
    ov = (CONFIG.get("symbol_overrides") or {}).get(symbol, {}) or {}
    return bool(ov.get("enabled", True))


def market_mode_from_btc_slice(bd_slice) -> str:
    forced = str(CONFIG.get("market_mode", "auto")).upper()
    if forced in ("BEAR", "RECOVERY", "BULL", "MIXED"):
        return "RECOVERY" if forced == "MIXED" else forced
    if bd_slice is None or len(bd_slice) < 200:
        return "RECOVERY"
    close = float(bd_slice["close"].iloc[-1])
    ema200 = float(bd_slice["ema200"].iloc[-1])
    ema50 = float(bd_slice["ema50"].iloc[-1]) if "ema50" in bd_slice else close
    if close > ema200:
        return "BULL"
    if CONFIG.get("mixed_mode_enabled", True) and close > ema50:
        return "RECOVERY"
    return "BEAR"


def get_manual_bias_pct(cfg=None) -> int:
    cfg = cfg or CONFIG
    try:
        pct = int(round(float(cfg.get("market_bias_pct", 50)) / 10) * 10)
    except Exception:
        pct = 50
    return max(0, min(100, pct))


def market_bias_weights(cfg=None) -> tuple:
    cfg = cfg or CONFIG
    pct = get_manual_bias_pct(cfg)
    return (100 - pct) / 100.0, pct / 100.0


def _auto_market_gate_and_size(signal: str, market_mode: str, cfg=None) -> tuple:
    cfg = cfg or CONFIG
    if cfg.get("bull_no_shorts", True) and signal == "SHORT" and market_mode == "BULL":
        return False, 0.0, "AUTO BULL blocks SHORT"
    if market_mode == "BEAR" and signal == "LONG" and not cfg.get("allow_longs_in_bear", False):
        return False, 0.0, "AUTO BEAR blocks LONG"
    if market_mode == "RECOVERY":
        return True, float(cfg.get("recovery_size_factor", 0.6)), "AUTO RECOVERY mixed size"
    return True, 1.0, f"AUTO {market_mode}"


def market_gate_and_size(signal: str, market_mode: str, cfg=None) -> tuple:
    cfg = cfg or CONFIG
    mode = str(cfg.get("market_bias_mode", "auto")).lower()
    pct = get_manual_bias_pct(cfg)
    bull_w, bear_w = market_bias_weights(cfg)
    manual_weight = bull_w if signal == "LONG" else bear_w
    min_factor = float(cfg.get("min_manual_bias_size_factor", 0.10))

    if mode == "manual":
        if manual_weight <= 0:
            return False, 0.0, f"MANUAL_BIAS {100-pct}% BULL / {pct}% BEAR blocks {signal}"
        return True, max(min_factor, manual_weight), f"MANUAL_BIAS {100-pct}% BULL / {pct}% BEAR"

    auto_ok, auto_factor, auto_label = _auto_market_gate_and_size(signal, market_mode, cfg)

    if mode in ("hybrid", "auto_manual", "auto+manual"):
        influence = float(cfg.get("manual_bias_influence_pct", 50)) / 100.0
        influence = max(0.0, min(1.0, influence))
        blended = (auto_factor * (1.0 - influence)) + (manual_weight * influence)
        if not auto_ok and manual_weight < 0.70:
            return False, 0.0, f"HYBRID {auto_label}; manual {100-pct}% BULL / {pct}% BEAR not strong enough"
        if blended <= 0:
            return False, 0.0, f"HYBRID blocks {signal}"
        return True, max(min_factor, blended), f"HYBRID {auto_label} + manual {100-pct}% BULL / {pct}% BEAR"

    return auto_ok, auto_factor, auto_label


def local_time_in_windows(ts, windows) -> bool:
    if not windows:
        return True
    cur = ts.hour * 60 + ts.minute
    for item in windows:
        try:
            sh, sm = [int(x) for x in item[0].split(":")[:2]]
            eh, em = [int(x) for x in item[1].split(":")[:2]]
            a = sh * 60 + sm
            b = eh * 60 + em
            if (a <= b and a <= cur < b) or (a > b and (cur >= a or cur < b)):
                return True
        except Exception:
            pass
    return False


def get_signal(df, htf_bias, cfg=None):
    """Backtest signal logic kept aligned with live bot.

    Mean-reversion SHORT requires 1h BEAR + moderate ADX.
    Momentum SHORT requires 1h BEAR + strong ADX.
    """
    if df is None or len(df) < 2:
        return "HOLD"

    c = cfg or CONFIG
    r, p = df.iloc[-1], df.iloc[-2]
    price, rsi, adx = r["close"], r["rsi"], r["adx"]
    ef, es, et = r["ema_fast"], r["ema_slow"], r["ema_trend"]

    if adx < c["adx_min_entry"]:
        return "HOLD"

    up, dn = ef > es, ef < es
    mom_min = c.get("rsi_momentum_min", 52)
    mom_max = c.get("rsi_momentum_max", 100 - mom_min)

    # Mean-reversion LONG: oversold dip in confirmed uptrend
    if (
        price > et
        and up
        and rsi < c["rsi_oversold"]
    ):
        return "LONG"

    # Mean-reversion SHORT: overbought peak in confirmed downtrend,
    # but only when 1h agrees and ADX is not too strong.
    if (
        price < et
        and dn
        and rsi > c["rsi_overbought"]
        and adx < 30
        and htf_bias == "BEAR"
    ):
        return "SHORT"

    # Momentum LONG: strong trend continuation
    if (
        mom_min > 0
        and adx >= c["adx_momentum"]
        and price > et
        and up
        and rsi > mom_min
        and rsi < c["rsi_overbought"]
        and htf_bias == "BULL"
    ):
        return "LONG"

    # Momentum SHORT: strong bearish trend continuation, only with 1h BEAR.
    if (
        mom_max > 0
        and adx >= c["adx_momentum"]
        and price < et
        and dn
        and rsi < mom_max
        and rsi > c["rsi_oversold"]
        and htf_bias == "BEAR"
    ):
        return "SHORT"

    return "HOLD"


def atr_sl_tp(entry, direction, atr, cfg=None):
    c = cfg or CONFIG
    sl_pct  = max(c["atr_sl_min"], min(c["atr_sl_max"], atr*c["atr_sl_mult"]/entry))
    sl_dist = entry * sl_pct
    if direction == "LONG":
        return entry - sl_dist, entry * (1 + c["take_profit_pct"])
    return entry + sl_dist, entry * (1 - c["take_profit_pct"])


def _interval_ms(interval: str) -> int:
    """Convert Binance interval string to milliseconds."""
    unit = interval[-1]
    value = int(interval[:-1])
    mult = {
        "m": 60_000,
        "h": 60 * 60_000,
        "d": 24 * 60 * 60_000,
        "w": 7 * 24 * 60 * 60_000,
    }.get(unit)
    if mult is None:
        raise ValueError(f"Unsupported interval: {interval}")
    return value * mult


def _fetch_batch(client, sym, interval, batch_limit, end_time=None):
    """Fetch one Binance kline batch with timeout protection."""
    import threading
    result = [None]
    error = [None]

    def _fetch():
        try:
            kwargs = {"symbol": sym, "interval": interval, "limit": batch_limit}
            if end_time is not None:
                kwargs["endTime"] = int(end_time)
            result[0] = client.futures_klines(**kwargs)
        except Exception as e:
            error[0] = e

    t = threading.Thread(target=_fetch, daemon=True)
    t.start()
    t.join(timeout=20)

    if t.is_alive():
        print(" TIMEOUT", end="", flush=True)
        return None
    if error[0] is not None:
        print(f" ERR:{str(error[0])[:40]}", end="", flush=True)
        return None
    return result[0]


def fetch(client, sym, interval, limit):
    """Fetch up to `limit` candles, paginating Binance's 1500-candle cap.

    This makes --days 7/14/30/60/90/180/360 real instead of always returning
    only the latest ~1500 candles. Data is fetched backwards in time, deduped,
    sorted, and trimmed to the requested candle count.
    """
    try:
        target = max(int(limit), 1)
        batch_limit = 1500
        all_rows = []
        end_time = None
        step = _interval_ms(interval)
        max_batches = max(1, (target // batch_limit) + 3)

        for _ in range(max_batches):
            need = min(batch_limit, target - len(all_rows))
            # Fetch full batches until we have enough; using full 1500 is more stable
            # when duplicates or unavailable early candles appear.
            rows = _fetch_batch(client, sym, interval, batch_limit, end_time=end_time)
            if not rows:
                break

            all_rows = rows + all_rows

            oldest_open = int(rows[0][0])
            new_end = oldest_open - 1
            if end_time is not None and new_end >= end_time:
                break
            end_time = new_end

            # Stop once enough unique candles are likely present.
            if len(all_rows) >= target:
                break

        if not all_rows:
            return None

        df = pd.DataFrame(all_rows, columns=[
            "ts","open","high","low","close","volume",
            "cts","qav","tr","tbbav","tbqav","ig"
        ])
        df = df.drop_duplicates(subset=["ts"]).sort_values("ts")
        for col in ["open","high","low","close","volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df.index = pd.to_datetime(df["ts"], unit="ms")
        df = df[["open","high","low","close","volume"]].dropna()
        return df.tail(target)
    except Exception as e:
        print(f" FETCH_FAIL:{str(e)[:60]}", end="", flush=True)
        return None

@dataclass
class Pos:
    symbol:str; direction:str; entry_price:float; qty:float
    stop_loss:float; take_profit:float; entry_time:object
    high_water:float=0.0; trailing_on:bool=False
    def __post_init__(self): self.high_water = self.entry_price
    def pnl(self, price):
        if self.direction=="LONG": return (price-self.entry_price)/self.entry_price*100
        return (self.entry_price-price)/self.entry_price*100
    def net(self, exit_price):
        gross = ((exit_price-self.entry_price) if self.direction=="LONG" else (self.entry_price-exit_price))*self.qty
        fees  = (self.entry_price+exit_price)*self.qty*CONFIG["fee_pct"]
        return gross - fees
    def trail(self, price):
        c = CONFIG
        if not c["trailing_stop_enabled"]: return
        if self.direction == "LONG":
            if price > self.high_water: self.high_water = price
            if not self.trailing_on and (price-self.entry_price)/self.entry_price >= c["trailing_activation_pct"]:
                self.trailing_on = True
            if self.trailing_on:
                ns = self.high_water*(1-c["trailing_distance_pct"])
                if ns > self.stop_loss: self.stop_loss = ns
        else:
            if price < self.high_water: self.high_water = price
            if not self.trailing_on and (self.entry_price-price)/self.entry_price >= c["trailing_activation_pct"]:
                self.trailing_on = True
            if self.trailing_on:
                ns = self.high_water*(1+c["trailing_distance_pct"])
                if ns < self.stop_loss: self.stop_loss = ns


def _bt_iso(value):
    """Return a JSON-safe ISO timestamp for pandas/python datetimes."""
    try:
        return value.isoformat()
    except Exception:
        return str(value)


def export_backtest_report(days, initial_balance, final_balance, total_pnl, roi,
                           max_dd, wins, losses, avg_w, avg_l, trades, equity,
                           sym_pnl, best, worst, out_json=None):
    """Write latest backtest result so bot_server.py can serve it to dashboard."""
    n = wins + losses
    symbol_stats = {}
    for t in trades:
        sym = t.get("symbol", "UNKNOWN")
        st = symbol_stats.setdefault(sym, {
            "net": 0.0, "trades": 0, "wins": 0, "losses": 0,
            "best": None, "worst": None,
        })
        pnl = float(t.get("pnl", 0.0))
        st["net"] += pnl
        st["trades"] += 1
        if pnl > 0:
            st["wins"] += 1
        else:
            st["losses"] += 1
        st["best"] = pnl if st["best"] is None else max(st["best"], pnl)
        st["worst"] = pnl if st["worst"] is None else min(st["worst"], pnl)

    for st in symbol_stats.values():
        st["win_rate"] = (st["wins"] / st["trades"] * 100) if st["trades"] else 0
        st["net"] = round(st["net"], 6)

    clean_trades = []
    for t in trades:
        clean_trades.append({
            "time": _bt_iso(t.get("time")),
            "symbol": t.get("symbol"),
            "direction": t.get("dir"),
            "entry": float(t.get("entry", 0.0)),
            "exit": float(t.get("exit", 0.0)),
            "pnl": float(t.get("pnl", 0.0)),
            "reason": t.get("reason"),
            "hold_h": float(t.get("hold_h", 0.0)),
        })

    report = {
        "ok": True,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "days": days,
        "initial_balance": float(initial_balance),
        "final_balance": float(final_balance),
        "total_pnl": float(total_pnl),
        "roi_pct": float(roi),
        "max_drawdown_pct": float(max_dd),
        "wins": int(wins),
        "losses": int(losses),
        "trades_count": int(n),
        "win_rate": (wins / n * 100) if n else 0,
        "avg_win": float(avg_w),
        "avg_loss": float(avg_l),
        "best_trade": clean_trades[trades.index(best)] if best in trades else None,
        "worst_trade": clean_trades[trades.index(worst)] if worst in trades else None,
        "symbols": sorted(symbol_stats.keys()),
        "symbol_stats": dict(sorted(symbol_stats.items(), key=lambda kv: kv[1]["net"], reverse=True)),
        "equity": [[_bt_iso(t), float(b)] for t, b in equity],
        "trades": clean_trades,
    }

    # Write to a stable per-instance location. This prevents two bot folders from
    # overwriting each other, and gives the dashboard/server one canonical file.
    out = Path(out_json) if out_json else BACKTEST_FILE
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")

    latest = BACKTEST_DIR / "latest_backtest.json"
    latest.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Small CSV exports are useful for manual review and GitHub issue debugging.
    try:
        pd.DataFrame(clean_trades).to_csv(BACKTEST_DIR / "latest_trades.csv", index=False)
        pd.DataFrame(report["equity"], columns=["time", "equity"]).to_csv(BACKTEST_DIR / "latest_equity.csv", index=False)
    except Exception as e:
        print(f"  CSV export warning: {e}")

    print(f"  Backtest report exported: {out}")
    print(f"  Latest dashboard copy: {latest}")
    return report


def run_backtest(days, initial_balance, symbols, show_chart=True, out_json=None):
    if not HAS_BINANCE:
        print("ERROR: pip install python-binance"); return

    load_dotenv(dotenv_path=str(BOT_DIR/".env"), override=True)
    # Try live keys first, fall back to testnet keys
    # Backtester always fetches from REAL Binance (historical data)
    # Prefer testnet keys — historical data works fine with them
    # and avoids IP restriction issues with live keys
    key    = (os.getenv("BINANCE_TESTNET_API_KEY")
              or os.getenv("BINANCE_LIVE_API_KEY")
              or os.getenv("BINANCE_API_KEY", ""))
    secret = (os.getenv("BINANCE_TESTNET_API_SECRET")
              or os.getenv("BINANCE_LIVE_API_SECRET")
              or os.getenv("BINANCE_API_SECRET", ""))
    if not key:
        print("  WARNING: No API keys found in .env — using public rate limits (slow)")
    else:
        print(f"  API key loaded: {key[:8]}...")
    client = Client(key, secret, testnet=False)

    print(f"\n{'='*56}")
    print(f"  APEX BACKTESTER v2  |  {days} days  |  ${initial_balance:,.2f}")
    print(f"  Tokens: {len(symbols)}  |  ATR SL: {CONFIG['atr_sl_mult']}x  |  Bear filter: {'ON' if CONFIG['bear_filter_enabled'] else 'OFF'}")
    print(f"{'='*56}\n")

    # Fetch data
    print("Fetching data...")
    limit_15m = days * 24 * 4 + 300   # 15m candles + warmup for EMA/ADX/ATR
    limit_1h  = days * 24 + 300       # 1h candles + warmup for HTF indicators
    data15, data1h = {}, {}
    for sym in symbols:
        print(f"  {sym} fetching 15m...", end="", flush=True)
        d15 = fetch(client, sym, "15m", limit_15m)
        print(f" got {len(d15) if d15 is not None else 0} rows, adding indicators...", end="", flush=True)
        if d15 is not None and len(d15) > 50:
            data15[sym] = add_indicators(d15)
            print(f" done ({len(data15[sym])} candles)", end="", flush=True)
        else:
            print(f" SKIP", end="", flush=True)
        print(f" | 1h...", end="", flush=True)
        d1h = fetch(client, sym, "1h", limit_1h)
        if d1h is not None and len(d1h) > 50:
            data1h[sym] = add_indicators(d1h)
            print(f" done")
        else:
            print(f" SKIP")

    # BTC daily for bear filter - use timeout-safe fetch
    btc_daily = None
    if CONFIG["bear_filter_enabled"]:
        print(f"  BTC daily...", end="", flush=True)
        try:
            kl = fetch(client, "BTCUSDT", "1d", max(220, days + 220))
            if kl is not None and len(kl) > 50:
                bd = kl.copy()
                bd["ema50"] = bd["close"].ewm(span=50, adjust=False).mean()
                bd["ema200"] = bd["close"].ewm(span=200, adjust=False).mean()
                btc_daily = bd[["close","ema50","ema200"]]
                print(f" {len(btc_daily)} candles")
            else:
                print(f" SKIP")
        except Exception as e:
            print(f" failed: {e}")

    valid = [s for s in symbols if s in data15 and symbol_enabled(s)]
    if not valid:
        print("ERROR: No data fetched."); return

    # Build timeline
    # Use timezone-naive cutoff to match Binance timestamps (no tz info)
    cutoff   = pd.Timestamp.now() - pd.Timedelta(days=days)
    all_ts   = set()
    for sym in valid:
        ts_list = data15[sym].index
        # Strip timezone if present to avoid tz-aware vs tz-naive comparison
        if ts_list.tz is not None:
            ts_list = ts_list.tz_localize(None)
        all_ts.update(ts_list[ts_list >= cutoff].tolist())
    timeline = sorted(all_ts)
    print(f"Timeline: {len(timeline)} candles | {timeline[0].strftime('%Y-%m-%d')} -> {timeline[-1].strftime('%Y-%m-%d')}\n")

    # Main loop
    balance    = initial_balance
    positions  = []
    trades     = []
    equity     = [(timeline[0], balance)]
    cooldowns  = {}
    candle_idx = 0
    market_mode = "RECOVERY"
    bear_cache = False
    last_bear  = -99
    ro         = {"weak":0, "normal":1, "strong":2}
    wins = losses = 0
    total_pnl = 0.0

    for i, ts in enumerate(timeline):
        candle_idx += 1

        # Bear market check every 20 candles
        if btc_daily is not None and candle_idx - last_bear >= 20:
            last_bear = candle_idx
            # Ensure compatible timezone for comparison
            bd_idx = btc_daily.index
            if bd_idx.tz is not None:
                bd_idx = bd_idx.tz_localize(None)
            ts_naive = ts.replace(tzinfo=None) if hasattr(ts, 'tzinfo') else ts
            bd_slice  = btc_daily[bd_idx <= ts_naive]
            if len(bd_slice) >= 200:
                new_mode = market_mode_from_btc_slice(bd_slice)
                if new_mode != market_mode:
                    print(f"  Market regime change: {new_mode} at {ts.strftime('%Y-%m-%d')}")
                market_mode = new_mode
                bear_cache = (market_mode == "BEAR")
            elif candle_idx == 21:
                print(f"  WARNING: Only {len(bd_slice)} daily candles — need 200 for bear filter")
                print(f"  bear_cache stays: {bear_cache} — bull_no_shorts={'active' if not bear_cache else 'inactive'}")

        # Global regime
        btc_slice = data15.get("BTCUSDT")
        if btc_slice is not None:
            ts_n = ts.replace(tzinfo=None) if hasattr(ts,'tzinfo') and ts.tzinfo else ts
            bs = btc_slice[btc_slice.index <= ts_n]
            g_regime = get_regime(bs) if len(bs) > 1 else "normal"
        else:
            g_regime = "normal"

        max_pos = CONFIG["max_positions"][g_regime]
        if bear_cache: max_pos = max(1, int(max_pos * CONFIG["bear_max_pos_factor"]))

        # Manage positions
        still_open = []
        for pos in positions:
            df = data15.get(pos.symbol)
            if df is None: still_open.append(pos); continue
            ts_n = ts.replace(tzinfo=None) if hasattr(ts,"tzinfo") and ts.tzinfo else ts
            sl = df[df.index <= ts_n]
            if len(sl) < 1: still_open.append(pos); continue
            price = float(sl["close"].iloc[-1])
            pos.trail(price)
            reason = None
            if pos.direction == "LONG":
                if price <= pos.stop_loss:
                    reason = "TRAILING_STOP" if pos.trailing_on else "STOP_LOSS"
                elif price >= pos.take_profit:
                    reason = "TAKE_PROFIT"
            else:
                if price >= pos.stop_loss:
                    reason = "TRAILING_STOP" if pos.trailing_on else "STOP_LOSS"
                elif price <= pos.take_profit:
                    reason = "TAKE_PROFIT"
            if reason:
                net = pos.net(price)
                balance += net; total_pnl += net
                wins += 1 if net > 0 else 0
                losses += 0 if net > 0 else 1
                trades.append({"time":ts,"symbol":pos.symbol,"dir":pos.direction,
                    "entry":pos.entry_price,"exit":price,"pnl":net,"reason":reason,
                    "hold_h":(ts-pos.entry_time).total_seconds()/3600})
                cd_map = {"STOP_LOSS":CONFIG["cooldown_sl"],"TAKE_PROFIT":CONFIG["cooldown_tp"],
                          "TRAILING_STOP":CONFIG["cooldown_trail"]}
                cooldowns[(pos.symbol,pos.direction)] = candle_idx + cd_map.get(reason,2)
                equity.append((ts, balance))
            else:
                still_open.append(pos)
        positions = still_open

        if len(positions) >= max_pos: continue
        if CONFIG.get("trading_hours_enabled", False) and not local_time_in_windows(ts, CONFIG.get("trading_windows", [])):
            continue

        for sym in valid:
            if len(positions) >= max_pos: break
            if any(p.symbol == sym for p in positions): continue
            df = data15.get(sym)
            if df is None: continue
            ts_n = ts.replace(tzinfo=None) if hasattr(ts,"tzinfo") and ts.tzinfo else ts
            sl = df[df.index <= ts_n]
            if len(sl) < 2: continue
            if candle_idx < cooldowns.get((sym,"LONG"),0) and candle_idx < cooldowns.get((sym,"SHORT"),0): continue

            tok_raw = get_regime(sl)
            tok_reg = "normal" if ro[tok_raw] > ro[g_regime] and g_regime=="weak" else (g_regime if ro[tok_raw] > ro[g_regime] else tok_raw)

            d1h = data1h.get(sym)
            htf_bias = "NEUTRAL"
            if d1h is not None:
                h = d1h[d1h.index <= ts]
                if len(h) > 50: htf_bias = get_htf_bias(h)

            sym_cfg = cfg_for_symbol(sym)
            signal = get_signal(sl, htf_bias, sym_cfg)
            if signal not in ("LONG","SHORT"): continue
            if candle_idx < cooldowns.get((sym,signal),0): continue

            # Market bias gate / sizing.
            # AUTO uses BTC regime. MANUAL uses market_bias_pct:
            # 0=BULL 100%, 50=MIXED, 100=BEAR 100%.
            bias_ok, bias_factor, _bias_label = market_gate_and_size(signal, market_mode, sym_cfg)
            if not bias_ok:
                continue

            adx_val = float(sl["adx"].iloc[-1])
            neutral_ok = htf_bias=="NEUTRAL" and adx_val >= sym_cfg["adx_momentum"]
            if htf_bias=="BULL" and signal=="SHORT": continue
            if htf_bias=="BEAR" and signal=="LONG": continue
            if htf_bias=="NEUTRAL" and not neutral_ok: continue

            price  = float(sl["close"].iloc[-1])
            atr_v  = float(sl["atr"].iloc[-1]) if "atr" in sl.columns else None
            sz_pct = sym_cfg["trade_size_pct"][tok_reg] * bias_factor

            if bear_cache and CONFIG["bear_filter_enabled"]:
                rsi_v = float(sl["rsi"].iloc[-1])
                if signal == "LONG":
                    if rsi_v > sym_cfg["bear_rsi_long"]: continue
                    sz_pct *= sym_cfg["bear_size_factor"]

            notional = balance * sz_pct * CONFIG["leverage"]
            qty      = notional / price

            if atr_v and atr_v > 0:
                sl_price, tp_price = atr_sl_tp(price, signal, atr_v, sym_cfg)
            else:
                f  = 1 - sym_cfg["stop_loss_pct"] if signal=="LONG" else 1 + sym_cfg["stop_loss_pct"]
                tf = 1 + sym_cfg["take_profit_pct"] if signal=="LONG" else 1 - sym_cfg["take_profit_pct"]
                sl_price, tp_price = price*f, price*tf

            positions.append(Pos(sym, signal, price, qty, sl_price, tp_price, ts))

    # Close remaining
    for pos in positions:
        df = data15.get(pos.symbol)
        if df is not None:
            price = float(df["close"].iloc[-1])
            net   = pos.net(price)
            balance += net; total_pnl += net
            if net > 0: wins += 1
            else:        losses += 1
            trades.append({"time":timeline[-1],"symbol":pos.symbol,"dir":pos.direction,
                "entry":pos.entry_price,"exit":price,"pnl":net,"reason":"END",
                "hold_h":(timeline[-1]-pos.entry_time).total_seconds()/3600})
    equity.append((timeline[-1], balance))

    # Results
    n       = wins + losses
    wr      = wins/n*100 if n else 0
    roi     = (balance-initial_balance)/initial_balance*100
    avg_w   = sum(t["pnl"] for t in trades if t["pnl"]>0)/max(wins,1)
    avg_l   = sum(t["pnl"] for t in trades if t["pnl"]<0)/max(losses,1)
    peak    = initial_balance; max_dd = 0.0
    for _,b in equity:
        if b > peak: peak = b
        dd = (peak-b)/peak*100
        if dd > max_dd: max_dd = dd
    sym_pnl = {}
    for t in trades: sym_pnl[t["symbol"]] = sym_pnl.get(t["symbol"],0)+t["pnl"]
    best  = max(trades, key=lambda t:t["pnl"], default=None)
    worst = min(trades, key=lambda t:t["pnl"], default=None)

    print(f"\n{'='*56}")
    print(f"  RESULTS - {days} days")
    print(f"{'='*56}")
    print(f"  Start balance:  ${initial_balance:>10,.2f}")
    print(f"  Final balance:  ${balance:>10,.2f}")
    print(f"  Total P&L:      ${total_pnl:>+10,.2f}  ({roi:+.1f}%)")
    print(f"  Max drawdown:   {max_dd:.1f}%")
    print(f"{'-'*56}")
    print(f"  Trades:  {n}   Wins: {wins} ({wr:.0f}%)   Losses: {losses}")
    print(f"  Avg win: ${avg_w:+.2f}   Avg loss: ${avg_l:+.2f}")
    if best:  print(f"  Best:   ${best['pnl']:+.2f}  {best['symbol']} {best['dir']}")
    if worst: print(f"  Worst:  ${worst['pnl']:+.2f}  {worst['symbol']} {worst['dir']}")
    print(f"{'-'*56}")
    print("  PER-TOKEN:")
    mv = max(abs(v) for v in sym_pnl.values()) if sym_pnl else 1
    for sym, pnl in sorted(sym_pnl.items(), key=lambda x:-x[1]):
        bar = ("#"*int(abs(pnl)/mv*18)) if mv else ""
        print(f"    {sym:<16} {'+' if pnl>=0 else ''}${pnl:>8.2f}  {bar}")
    print(f"{'-'*56}")
    print("  LAST 10 TRADES:")
    for t in trades[-10:]:
        s = "+" if t["pnl"]>=0 else ""
        print(f"    {t['time'].strftime('%m-%d %H:%M')}  {t['symbol']:<14} {t['dir']:<5}  {s}${t['pnl']:>7.2f}  {t['reason']}")
    print(f"{'='*56}\n")

    # Export JSON report for bot_server.py /backtest endpoint and dashboard integration
    export_backtest_report(days, initial_balance, balance, total_pnl, roi, max_dd,
                           wins, losses, avg_w, avg_l, trades, equity, sym_pnl,
                           best, worst, out_json=out_json)

    # Chart
    if show_chart and HAS_PLOT and len(equity) > 1:
        times = [e[0] for e in equity]
        bals  = [e[1] for e in equity]
        fig   = plt.figure(figsize=(14,8), facecolor="#0d1117")
        grid  = gs.GridSpec(2,2,figure=fig,hspace=0.35,wspace=0.3)

        ax1 = fig.add_subplot(grid[0,:])
        ax1.set_facecolor("#161b22")
        ax1.step(times, bals, where="post", color="#00d4ff", lw=1.5)
        ax1.axhline(y=initial_balance, color="#484f58", ls="--", lw=0.8)
        ax1.fill_between(times,initial_balance,bals,where=[b>=initial_balance for b in bals],
                         alpha=0.15,color="#3fb950",step="post")
        ax1.fill_between(times,initial_balance,bals,where=[b<initial_balance for b in bals],
                         alpha=0.15,color="#f85149",step="post")
        ax1.set_title(f"APEX - {days}d  ROI:{roi:+.1f}%  WinRate:{wr:.0f}%  MaxDD:{max_dd:.1f}%",
                      color="#e6edf3",fontsize=11)
        ax1.tick_params(colors="#8b949e")
        [s.set_color("#30363d") for s in ax1.spines.values()]
        ax1.yaxis.set_major_formatter(plt.FuncFormatter(lambda x,_: f"${x:,.0f}"))

        ax2 = fig.add_subplot(grid[1,0])
        ax2.set_facecolor("#161b22")
        pnls = [t["pnl"] for t in trades]
        ax2.bar(range(len(pnls)),pnls,color=["#3fb950" if p>0 else "#f85149" for p in pnls],width=0.8)
        ax2.axhline(y=0,color="#484f58",lw=0.8)
        ax2.set_title("Trade P&L",color="#e6edf3",fontsize=10)
        ax2.tick_params(colors="#8b949e")
        [s.set_color("#30363d") for s in ax2.spines.values()]

        ax3 = fig.add_subplot(grid[1,1])
        ax3.set_facecolor("#161b22")
        s_names = [s.replace("USDT","") for s in sym_pnl]
        s_pnls  = list(sym_pnl.values())
        ax3.barh(s_names,s_pnls,color=["#3fb950" if p>0 else "#f85149" for p in s_pnls],height=0.7)
        ax3.axvline(x=0,color="#484f58",lw=0.8)
        ax3.set_title("P&L by Token",color="#e6edf3",fontsize=10)
        ax3.tick_params(colors="#8b949e",labelsize=8)
        [s.set_color("#30363d") for s in ax3.spines.values()]

        fig.suptitle("APEX Trading Engine - Backtest Report",
                     color="#00d4ff",fontsize=13,fontweight="bold",y=1.01)
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            plt.tight_layout(rect=[0,0,1,0.97])
        plt.show(block=False)
        plt.pause(0.1)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="APEX Backtester v2")
    p.add_argument("--days",    type=int,   default=90, choices=[7,14,30,60,90,180,360])
    p.add_argument("--balance", type=float, default=5000.0)
    p.add_argument("--symbols", nargs="+",  default=None)
    p.add_argument("--no-chart",action="store_true")
    p.add_argument("--out-json", default=None, help="Optional output JSON path; default is local backtest_results.json")
    args = p.parse_args()
    run_backtest(args.days, args.balance,
                 args.symbols or CONFIG["symbols"],
                 show_chart=not args.no_chart,
                 out_json=args.out_json)
