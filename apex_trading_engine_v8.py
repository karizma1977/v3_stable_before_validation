"""
==============================================================================
   RUNE / BTC / SOL  —  Binance USDT-M Futures Bot  v1.0                    
   2x leverage · Long + Short · Hybrid profit mode · Trailing stop           
==============================================================================
  Strategy   : RSI + EMA crossover + ADX regime filter                       
  Risk/trade : +1.2% TP  /  -0.8% SL  (trailing, activates at +0.6%)        
  Profit     : Hybrid — reinvest_ratio kept in wallet, rest → savings wallet 
  Target     : 0.5% net daily minimum, uncapped upside                       
==============================================================================
  DISCLAIMER : Futures trading with leverage carries significant risk of     
  loss. Backtest and paper-trade on testnet before using real capital.        
  Never trade money you cannot afford to lose.                               
==============================================================================
  Install    : pip install python-binance pandas ta python-dotenv            
  Keys       : create .env (see template at bottom of file)                  
  Testnet    : https://testnet.binancefuture.com                             
==============================================================================
"""

import os
import sys
import json
import time
import logging
import atexit
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from dataclasses import dataclass, field
from typing import Optional
from pathlib import Path

import pandas as pd
import ta as ta_lib
import requests
from binance.client import Client
from binance.exceptions import BinanceAPIException
from dotenv import load_dotenv


# ==============================================================================
#  CONFIG  ── review every value before going live
# ==============================================================================
CONFIG = {
    # ZEC note: ZECUSDT perpetual — validator will warn if not on testnet
    # Full default basket — keep in sync with config_override.json
    "symbols": ["FETUSDT","CRVUSDT","ETHFIUSDT","RENDERUSDT","IPUSDT","ENAUSDT","THEUSDT","TIAUSDT","XVGUSDT","AVNTUSDT","RUNEUSDT"],
    "leverage":    2,
    "margin_type": "ISOLATED",
    "position_mode": "ONE_WAY",   # ONE_WAY = single position mode; HEDGE = long/short hedge mode

    # 6 tokens: conservative sizing so 4 simultaneous positions
    # don't exceed 40% margin at most in strong markets.
    "trade_size_pct": {
        "weak":   0.04,   # 4%  per slot — 1 slot  = 4%  total
        "normal": 0.06,   # 6%  per slot — 3 slots = 18% total
        "strong": 0.10,   # 10% per slot — 4 slots = 40% total
    },
    "max_positions": {
        "weak":   1,      # Choppy — 1 position max across all 6 tokens
        "normal": 3,      # Normal — up to 3 simultaneous
        "strong": 4,      # Strong trend — up to 4 simultaneous
    },

    "take_profit_pct":         0.015,
    "stop_loss_pct":           0.008,
    "trailing_stop_enabled":   True,
    "trailing_activation_pct": 0.008,
    "trailing_distance_pct":   0.004,

    "profit_mode":    "hybrid",
    "reinvest_ratio": 0.50,
    "daily_profit_target_pct": 0.5,

    "interval":         Client.KLINE_INTERVAL_15MINUTE,
    "lookback_candles": 500,

    "rsi_period":  14,
    "ema_fast":     9,
    "ema_slow":    21,
    "ema_trend":  200,
    "adx_period":  14,

    "adx_min_entry": 20,
    "adx_weak":      20,
    "adx_strong":    30,
    "rsi_oversold":  30,   # mean-reversion entry: buy when genuinely oversold
    "rsi_overbought": 70,  # mean-reversion entry: short when genuinely overbought

    # Momentum entry — fires when price is trending strongly mid-range
    # Catches moves like "BTC pumping with RSI 55-65 and strong ADX"
    # Set both to 0 to disable momentum entries entirely
    "rsi_momentum_min": 52,   # LONG if RSI > this (momentum, not oversold)
    "rsi_momentum_max": 48,   # SHORT if RSI < this (momentum, not overbought)
    "adx_momentum":     35,   # ADX must be this strong for momentum entries

    "atr_period":       14,
    "atr_sl_mult":      1.5,     # SL = entry +/- (ATR x this)
    "atr_tp_mult":      0.0,     # 0 = use fixed TP pct
    "atr_sl_min":       0.005,   # minimum SL 0.5%
    "atr_sl_max":       0.025,   # maximum SL 2.5%
    "stop_hunt_buffer": 0.003,   # extra 0.3% buffer below ATR SL vs stop hunts
    "bull_no_shorts":       True,   # disable SHORT signals when BTC > 200d EMA
    "funding_filter_enabled": True,
    "funding_long_max":  0.0005,
    "funding_short_max": 0.0005,
    "funding_size_reduce": 0.5,
    "vwap_filter_enabled":    True,
    "vwap_max_deviation":     0.015,
    "vwap_reduce_deviation":  0.008,
    "session_filter_enabled": True,
    "session_open":           6,
    "session_close":          22,
    "cooldown_candles": 3,       # default fallback
    "cooldown_sl":      3,       # after stop loss — be cautious (45 min on 15m)
    "cooldown_tp":      1,       # after take profit — quick reset (15 min)
    "cooldown_trail":   2,       # after trailing stop — moderate wait (30 min)
    "cooldown_signal":  2,       # after signal reversal exit
    "stale_candles":    6,       # cycles before flagging stale data
    # Volume confirmation — set to 0.0 on testnet because testnet volume
    # data is unreliable (often shows 0.1-5% of real exchange volume).
    # Restore to 1.1 before going live.
    "volume_factor": 0.0,   # 0.0 = disabled on testnet | 1.1 = live trading
    "volume_period": 20,

    # ── Multi-timeframe (HTF) settings ───────────────────────────────────────
    "htf_interval":   Client.KLINE_INTERVAL_1HOUR,
    "htf_candles":    100,
    "htf_ema_fast":   9,
    "htf_ema_slow":   21,
    "htf_rsi_period": 14,

    "funding_rate_estimate": 0.0001,
    "poll_interval_sec":     30,
    "fee_pct":               0.00040,
    "notional_buffer_usdt":  1.0,
    # ── Upgrade 1: Kelly-lite risk sizing ────────────────────────────────────
    "use_risk_sizing":        True,    # True = risk-per-trade, False = % of wallet
    "target_risk_pct":        0.01,    # risk 1% of wallet per trade
    "min_risk_usdt":          2.0,     # minimum risk in USDT (floor)
    "max_risk_usdt":          50.0,    # maximum risk in USDT (cap)
    # ── Upgrade 2: Global exposure cap ───────────────────────────────────────
    "max_portfolio_exposure":  0.40,   # max 40% of wallet in open margin
    "max_correlated_longs":    3,      # max simultaneous LONG positions
    "max_correlated_shorts":   3,      # max simultaneous SHORT positions
    # ── Upgrade 3: Daily loss limit ──────────────────────────────────────────
    "daily_loss_limit_pct":   0.03,    # stop trading if down 3% in one day
    "daily_loss_enabled":     True,    # enable/disable daily loss limit

    "testnet":  True,
    "dry_run":  False,

    # ── Operator controls / safety layer ─────────────────────────────────────
    # These are hot-reloaded from config_override.json or control_command.json.
    "safe_stop": False,              # True = no new entries; manage until flat, then exit
    "trading_hours_enabled": False,  # False = 24h trading
    "trading_windows": [["00:00", "23:59"]],  # local computer time windows
    "market_mode": "auto",          # auto / BEAR / RECOVERY / BULL / MIXED
    "mixed_mode_enabled": True,      # allow RECOVERY mixed long+short mode
    # Manual market-bias override. mode=auto keeps BTC/EMA regime logic.
    # mode=manual uses market_bias_pct: 0=BULL 100%, 50=MIXED, 100=BEAR 100%.
    "market_bias_mode": "auto",
    "market_bias_pct": 50,
    "manual_bias_influence_pct": 50,   # HYBRID mode: 0=mostly auto, 100=mostly manual
    "min_manual_bias_size_factor": 0.10,
    # Bias-change exit policy. Safe default: never force-close on bias change.
    # soft_exit=True closes only opposite positions already in profit.
    "close_opposite_on_bias_change": False,
    "soft_exit_opposite_on_bias_change": False,
    "soft_exit_min_profit_pct": 0.05,
    "symbol_overrides": {},          # per-token TP/SL/trailing/size/enabled overrides
}



# ==============================================================================
#  HOT-RELOAD CONFIG
#  The bot checks config_override.json every cycle.
#  Keys in that file override CONFIG values without restarting.
#  The control panel writes to this file.
# ==============================================================================
# Always resolve config file relative to THIS script's location
# This ensures it works whether launched from CMD, IDE, or APEX.exe
CONFIG_OVERRIDE_FILE = Path(__file__).parent / "config_override.json"
CONTROL_FILE = Path(__file__).parent / "control_command.json"
RUNTIME_STATUS_FILE = Path(__file__).parent / "bot_runtime_status.json"
BOT_PID_FILE = Path(os.environ.get("APEX_BASE_DIR", Path(__file__).parent)) / "runtime" / "apex_bot.pid"
LAST_CONFIG_ERROR = None
EXCHANGE_HEDGE_MODE = None  # actual Binance account mode; True=hedge, False=one-way



def mask_config_value(key, value):
    """Mask API/Telegram secrets before logging config changes."""
    try:
        k = str(key).lower()
        v = "" if value is None else str(value)
        if any(x in k for x in ("token", "secret", "api", "chat_id", "password", "key")):
            if len(v) <= 8:
                return "***"
            return v[:4] + "..." + v[-4:]
        return value
    except Exception:
        return "***"

def _deep_merge_dict(base: dict, updates: dict) -> dict:
    """Deep merge helper used to preserve Telegram/API/custom config fields."""
    out = dict(base or {})
    for k, v in (updates or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dict(out[k], v)
        else:
            out[k] = v
    return out


def save_config_symbols_safely(symbols: list):
    """Persist validated symbols back to config_override.json without wiping secrets."""
    try:
        current = {}
        if CONFIG_OVERRIDE_FILE.exists():
            current = json.loads(CONFIG_OVERRIDE_FILE.read_text(encoding="utf-8-sig"))
        current = _deep_merge_dict(current, {"symbols": list(symbols)})
        # timestamped backup before write
        try:
            bdir = Path(__file__).parent / "config_backups"
            bdir.mkdir(exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            if CONFIG_OVERRIDE_FILE.exists():
                (bdir / f"config_override_before_symbol_cleanup_{ts}.json").write_text(
                    CONFIG_OVERRIDE_FILE.read_text(encoding="utf-8-sig"), encoding="utf-8"
                )
        except Exception:
            pass
        CONFIG_OVERRIDE_FILE.write_text(json.dumps(current, indent=2), encoding="utf-8")
        log.info("  [CONFIG] saved validated symbols back to config_override.json")
    except Exception as e:
        log.warning("  [CONFIG] could not persist validated symbols: %s", e)


def write_bot_pid_file():
    """Write this engine process PID for dashboard runtime detection only."""
    try:
        BOT_PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        BOT_PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass


def remove_bot_pid_file():
    """Remove this engine process PID file on graceful shutdown only."""
    try:
        if BOT_PID_FILE.exists():
            current = BOT_PID_FILE.read_text(encoding="utf-8", errors="ignore").strip()
            if current == str(os.getpid()):
                BOT_PID_FILE.unlink()
    except Exception:
        pass


atexit.register(remove_bot_pid_file)


def write_runtime_status(status: str, cfg: dict = None, extra: dict = None):
    """Small status file used by server/dashboard/launcher. Never affects trading."""
    try:
        payload = {
            "bot_status": status,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "safe_stop": bool((cfg or {}).get("safe_stop", False)),
            "config_error": LAST_CONFIG_ERROR,
        }
        if cfg:
            payload.update({
                "symbols_count": len(cfg.get("symbols", [])),
                "market_bias_mode": cfg.get("market_bias_mode", "auto"),
                "market_bias_pct": cfg.get("market_bias_pct", 50),
                "position_mode": cfg.get("position_mode", "ONE_WAY"),
            })
        if CONFIG_OVERRIDE_FILE.exists():
            payload["config_mtime"] = CONFIG_OVERRIDE_FILE.stat().st_mtime
        if extra:
            payload.update(extra)
        RUNTIME_STATUS_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except Exception:
        pass


def load_config_override(cfg: dict, client=None,
                         sym_info: dict = None) -> dict:
    """
    Load override file and merge into cfg. Returns updated cfg.
    If client and sym_info are provided, automatically sets up
    leverage and fetches info for any newly added symbols.
    """
    global LAST_CONFIG_ERROR
    if not CONFIG_OVERRIDE_FILE.exists():
        LAST_CONFIG_ERROR = None
        return cfg
    try:
        with open(CONFIG_OVERRIDE_FILE, "r", encoding="utf-8-sig", errors="replace") as f:
            overrides = json.load(f)
        if overrides:
            cfg = dict(cfg)
            old_symbols = set(cfg.get("symbols", []))
            for key, val in overrides.items():
                old = cfg.get(key, "")
                cfg[key] = val
                if old != val:
                    log.info("  [CONFIG] %s updated: %s -> %s", key, mask_config_value(key, old), mask_config_value(key, val))

            # Handle newly added symbols — validate + set leverage + fetch info
            if client is not None and sym_info is not None:
                new_symbols = set(cfg.get("symbols", [])) - old_symbols
                if new_symbols:
                    try:
                        all_futures = {
                            s["symbol"]
                            for s in client.futures_exchange_info()["symbols"]
                        }
                    except Exception as e:
                        log.warning("  [CONFIG] could not fetch exchange info: %s", e)
                        all_futures = set()

                    removed_symbols = []
                    for sym in list(new_symbols):
                        # Step 1 — exists on Binance Futures?
                        if all_futures and sym not in all_futures:
                            log.error(
                                "  [CONFIG] %-10s NOT FOUND on Binance Futures "
                                "— check spelling. Removing.", sym
                            )
                            if sym in cfg.get("symbols", []):
                                cfg["symbols"].remove(sym)
                            removed_symbols.append(sym)
                            continue
                        # Step 2 — set leverage, margin, fetch precision info
                        try:
                            log.info("  [CONFIG] new symbol %-10s setting up...", sym)
                            setup_symbol(client, sym, cfg["leverage"],
                                         cfg["margin_type"], cfg["dry_run"])
                            sym_info[sym] = get_symbol_info(client, sym)
                            # Step 3 — confirm live price feed
                            price = futures_price(client, sym)
                            log.info(
                                "  [CONFIG] %-10s READY  leverage=%dx  "
                                "price=%.5f  step=%s  qty_prec=%d",
                                sym, cfg["leverage"], price,
                                sym_info[sym]["step"],
                                sym_info[sym]["qty_prec"]
                            )
                        except Exception as e:
                            log.error("  [CONFIG] %-10s FAILED: %s — removing", sym, e)
                            if sym in cfg.get("symbols", []):
                                cfg["symbols"].remove(sym)
                            removed_symbols.append(sym)
                            sym_info.pop(sym, None)
                    if removed_symbols:
                        save_config_symbols_safely(cfg.get("symbols", []))

            LAST_CONFIG_ERROR = None
            return cfg
    except Exception as e:
        LAST_CONFIG_ERROR = str(e)
        log.warning("  [CONFIG] override load failed: %s", e)
        write_runtime_status("CONFIG_ERROR", cfg, {"config_error": LAST_CONFIG_ERROR})
    return cfg


# ==============================================================================
#  LOGGING — auto-archives previous log on startup
# ==============================================================================
import sys, shutil
from apex_order_guard import cleanup_protective_orders



class ApexNoiseFilter(logging.Filter):
    """Suppress repetitive harmless startup/indicator noise from INFO logs."""
    def filter(self, record):
        msg = record.getMessage()
        noisy = (
            "[SKIP] Insufficient data:" in msg
            or "missing indicators:" in msg
            or "Skipping indicators." in msg
        )
        return not noisy


# PATCH: APEX noise kill switch
# Suppress repeated harmless testnet/indicator skip spam.
class ApexNoiseFilter(logging.Filter):
    def filter(self, record):
        try:
            msg = record.getMessage()
            if ("Insufficient data:" in msg and "Skipping indicators" in msg) or ("missing indicators:" in msg):
                return False
        except Exception:
            pass
        return True

class ApexQuietStream:
    def __init__(self, wrapped):
        self.wrapped = wrapped

    def write(self, text):
        try:
            s = str(text)
            if ("Insufficient data:" in s and "Skipping indicators" in s) or ("missing indicators:" in s):
                return len(text)
        except Exception:
            pass
        return self.wrapped.write(text)

    def flush(self):
        try:
            return self.wrapped.flush()
        except Exception:
            pass

    def isatty(self):
        try:
            return self.wrapped.isatty()
        except Exception:
            return False

    @property
    def encoding(self):
        return getattr(self.wrapped, "encoding", "utf-8")


def _setup_logging():
    log_file = Path("futures_bot.log")
    archive_dir = Path("logs")
    archive_dir.mkdir(exist_ok=True)

    if log_file.exists():
        try:
            # 1. Back up the data without moving/deleting the original
            timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
            archive = archive_dir / f"futures_bot_{timestamp}.log"
            
            # Use copy2 instead of move - this works even if the file is open for reading
            shutil.copy2(str(log_file), str(archive))
            
            # 2. Clear the file content instead of deleting the file
            # This keeps the dashboard connection alive
            with open(log_file, 'w') as f:
                f.truncate(0) 
                
        except PermissionError:
            # If even clearing fails, we just skip and append
            print("Warning: Log file is locked by Dashboard. Appending instead of archiving.")
        except Exception as e:
            print(f"Logging setup warning: {e}")

    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(message)s',
        datefmt='%H:%M:%S',
        handlers=[
            logging.FileHandler(log_file, mode='a'), # 'a' for Append
            logging.StreamHandler()
        ]
    )
    try:
        noise_filter = ApexNoiseFilter()
        root_logger = logging.getLogger()
        root_logger.addFilter(noise_filter)
        for h in root_logger.handlers:
            h.addFilter(noise_filter)
    except Exception:
        pass
    # PATCH: apply noise filter to logger and process streams
    try:
        nf = ApexNoiseFilter()
        root_logger = logging.getLogger()
        root_logger.addFilter(nf)
        for h in root_logger.handlers:
            h.addFilter(nf)
        sys.stdout = ApexQuietStream(sys.stdout)
        sys.stderr = ApexQuietStream(sys.stderr)
    except Exception:
        pass

    return logging.getLogger(__name__)

log = _setup_logging()


# ==============================================================================
#  CLIENT
# ==============================================================================
def make_client(testnet: bool) -> Client:
    # Explicitly load .env from the bot's own directory
    # This works correctly whether launched from CMD, IDE, or the launcher exe
    _env_path = Path(__file__).parent / ".env"
    load_dotenv(dotenv_path=str(_env_path), override=True)
    if testnet:
        # Use testnet-specific keys if available, fall back to default
        key    = os.getenv("BINANCE_TESTNET_API_KEY") or os.getenv("BINANCE_API_KEY", "")
        secret = os.getenv("BINANCE_TESTNET_API_SECRET") or os.getenv("BINANCE_API_SECRET", "")
    else:
        # Use live keys — separate from testnet for safety
        key    = os.getenv("BINANCE_LIVE_API_KEY") or os.getenv("BINANCE_API_KEY", "")
        secret = os.getenv("BINANCE_LIVE_API_SECRET") or os.getenv("BINANCE_API_SECRET", "")

    if not key or not secret:
        env_var = "BINANCE_TESTNET_API_KEY" if testnet else "BINANCE_LIVE_API_KEY"
        raise EnvironmentError(
            f"Missing API credentials for {'testnet' if testnet else 'LIVE'} mode.\n"
            f"  Add {env_var} and corresponding SECRET to your .env file.\n"
            "  Futures testnet keys: https://testnet.binancefuture.com\n"
            "  Live keys:            https://www.binance.com/en/my/settings/api-management\n"
            "  See .env.example for the correct format."
        )
    client = Client(key, secret, testnet=testnet)

    # ── Auto-sync clock offset (fixes Windows timestamp drift) ───────────────
    server_ms  = client.futures_time()["serverTime"]
    local_ms   = int(time.time() * 1000)
    offset_ms  = server_ms - local_ms
    client.timestamp_offset = offset_ms
    log.info("Clock offset corrected: %+d ms", offset_ms)

    # Validate connection
    client.futures_ping()
    ts = datetime.fromtimestamp(server_ms / 1000, tz=timezone.utc)
    log.info("Connected to Binance Futures %s | %s",
             "Testnet" if testnet else "LIVE", ts)
    return client


# ==============================================================================
#  FUTURES SETUP  (leverage + margin type, called once per symbol at startup)
# ==============================================================================
def setup_symbol(client: Client, symbol: str, leverage: int, margin_type: str,
                 dry_run: bool):
    if dry_run:
        log.info("[DRY RUN] Would set %s: %dx leverage, %s margin",
                 symbol, leverage, margin_type)
        return

    # --- POSITION MODE SETUP ---
    # Position mode is configured once in configure_position_mode().
    # Do NOT change it per-symbol; Binance rejects mode changes while positions
    # or open orders exist. Orders will use the actual detected exchange mode.

    # --- LEVERAGE SETUP ---
    try:
        client.futures_change_leverage(symbol=symbol, leverage=leverage)
        log.info("%-10s  leverage set to %dx", symbol, leverage)
    except BinanceAPIException as e:
        log.warning("%-10s  leverage: %s", symbol, e.message)

    # --- MARGIN SETUP ---
    try:
        client.futures_change_margin_type(symbol=symbol, marginType=margin_type)
        log.info("%-10s  margin type: %s", symbol, margin_type)
    except BinanceAPIException as e:
        if "No need" not in str(e):
            log.warning("%-10s  margin type: %s", symbol, e.message)


# ==============================================================================
#  SYMBOL METADATA
# ==============================================================================
def get_symbol_info(client: Client, symbol: str) -> dict:
    info    = client.futures_exchange_info()
    sym     = next(s for s in info["symbols"] if s["symbol"] == symbol)
    filters = {f["filterType"]: f for f in sym["filters"]}
    return {
        "step":          float(filters["LOT_SIZE"]["stepSize"]),
        "min_qty":       float(filters["LOT_SIZE"]["minQty"]),
        "min_notional":  float(filters.get("MIN_NOTIONAL", {}).get("notional", 5.0)),
        "price_prec":    sym["pricePrecision"],
        "qty_prec":      sym["quantityPrecision"],
    }


def floor_qty(qty: float, step: float) -> float:
    return float(Decimal(str(qty)).quantize(Decimal(str(step)), rounding=ROUND_DOWN))


def format_qty(qty: float, qty_prec: int) -> str:
    """
    Format quantity as string with EXACT decimal places the exchange expects.
    Avoids float rounding artifacts like 5.0000001 or trailing zeros.
    qty_prec=0 -> "5"   not  "5.0"
    qty_prec=1 -> "5.4"
    qty_prec=3 -> "5.123"
    """
    if qty_prec == 0:
        return str(int(qty))
    fmt = f"{{:.{qty_prec}f}}"
    return fmt.format(qty)


def safe_get_balance(client: Client, asset: str = "USDT",
                     retries: int = 3, delay: float = 1.0) -> Optional[float]:
    """
    Fetch free margin with retry logic.
    Returns None if all retries fail — caller MUST handle this and skip the cycle.
    Never falls back to a stale local value.
    """
    for attempt in range(1, retries + 1):
        try:
            bal_info = client.futures_account_balance()
            for b in bal_info:
                if b["asset"] == asset:
                    return float(b["availableBalance"])
            return 0.0
        except (requests.exceptions.ReadTimeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout) as e:
            log.warning("Balance fetch network error (attempt %d/%d): %s",
                        attempt, retries, e)
            time.sleep(delay * attempt)
        except BinanceAPIException as e:
            log.warning("Balance fetch API error (attempt %d/%d): %s",
                        attempt, retries, e)
            # Binance -1021 means local timestamp drifted ahead of server.
            # Resync immediately and keep a small negative buffer.
            if getattr(e, "code", None) == -1021:
                try:
                    server_ms = client.futures_time()["serverTime"]
                    local_ms = int(time.time() * 1000)
                    client.timestamp_offset = server_ms - local_ms - 500
                    log.warning("Clock offset resynced after -1021: %+d ms", client.timestamp_offset)
                except Exception as e2:
                    log.warning("Clock resync failed after -1021: %s", e2)
            time.sleep(delay * attempt)
        except Exception as e:
            log.error("Balance fetch unexpected error: %s", e)
            return None
    log.error("Balance fetch failed after %d retries — skipping cycle", retries)
    return None


def futures_price(client: Client, symbol: str) -> float:
    return float(client.futures_symbol_ticker(symbol=symbol)["price"])


# ==============================================================================
#  MARKET DATA & INDICATORS
# ==============================================================================
def fetch_ohlcv(client: Client, symbol: str, interval: str, limit: int) -> pd.DataFrame:
    raw = client.futures_klines(symbol=symbol, interval=interval, limit=limit)
    df  = pd.DataFrame(raw, columns=[
        "open_time","open","high","low","close","volume",
        "close_time","qav","trades","tbbav","tbqav","ignore"
    ])
    for col in ["open","high","low","close","volume"]:
        df[col] = df[col].astype(float)
    df["open_time"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
    return df.set_index("open_time")


def add_indicators(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    if len(df) < 201:
        log.debug(f"[SKIP] Insufficient data: {len(df)} candles. Skipping indicators.")
        return df
    # RSI
    df["rsi"] = ta_lib.momentum.RSIIndicator(
        close=df["close"], window=cfg["rsi_period"]
    ).rsi()

    # EMA fast, slow, and 200 trend filter
    df["ema_fast"]  = ta_lib.trend.EMAIndicator(
        close=df["close"], window=cfg["ema_fast"]
    ).ema_indicator()
    df["ema_slow"]  = ta_lib.trend.EMAIndicator(
        close=df["close"], window=cfg["ema_slow"]
    ).ema_indicator()
    df["ema_trend"] = ta_lib.trend.EMAIndicator(
        close=df["close"], window=cfg["ema_trend"]
    ).ema_indicator()

    # ADX
    adx_ind = ta_lib.trend.ADXIndicator(
        high=df["high"], low=df["low"], close=df["close"],
        window=cfg["adx_period"]
    )
    df["adx"] = adx_ind.adx()

    # Volume rolling average
    df["vol_avg"] = df["volume"].rolling(window=cfg["volume_period"]).mean()

    # ATR — dynamic stop loss
    df["atr"] = ta_lib.volatility.AverageTrueRange(
        high=df["high"], low=df["low"], close=df["close"],
        window=cfg.get("atr_period", 14)
    ).average_true_range()

    # VWAP — daily volume-weighted average price (resets at midnight UTC)
    try:
        df["_date"] = df.index.date
        df["vwap"]  = (
            (df["close"] * df["volume"]).groupby(df["_date"]).cumsum()
            / df["volume"].groupby(df["_date"]).cumsum()
        )
        df.drop(columns=["_date"], inplace=True)
    except Exception:
        df["vwap"] = df["close"].rolling(50).mean()  # fallback

    return df.dropna()


# ==============================================================================
#  MARKET REGIME
# ==============================================================================
def calc_atr_sl_tp(entry: float, direction: str,
                   atr: float, cfg: dict) -> tuple:
    """Dynamic SL/TP based on ATR + stop hunt buffer."""
    mult        = cfg.get("atr_sl_mult",      1.5)
    sl_min      = cfg.get("atr_sl_min",       0.005)
    sl_max      = cfg.get("atr_sl_max",       0.025)
    tp_mult     = cfg.get("atr_tp_mult",      0.0)
    hunt_buffer = cfg.get("stop_hunt_buffer", 0.003)

    raw_pct = (atr * mult) / entry if entry > 0 else sl_min
    sl_pct  = max(sl_min, min(sl_max, raw_pct)) + hunt_buffer
    sl_dist = entry * sl_pct

    if direction == "LONG":
        sl = entry - sl_dist
        tp = entry + (atr * tp_mult) if tp_mult > 0              else entry * (1 + cfg["take_profit_pct"])
    else:
        sl = entry + sl_dist
        tp = entry - (atr * tp_mult) if tp_mult > 0              else entry * (1 - cfg["take_profit_pct"])
    return sl, tp


def fetch_funding_rate(client, symbol: str) -> float:
    """Fetch latest funding rate. Returns 0.0 on failure."""
    try:
        rates = client.futures_funding_rate(symbol=symbol, limit=1)
        if rates:
            return float(rates[-1]["fundingRate"])
    except Exception:
        pass
    return 0.0


def tg_send(cfg: dict, message: str):
    """Send Telegram message. Silent fail if not configured."""
    if not cfg.get("telegram_enabled"):
        # Removing log.info to keep console clean, but leaving error tracking
        return
    
    token   = cfg.get("telegram_token", "")
    chat_id = cfg.get("telegram_chat_id", "")
    
    if not token or not chat_id:
        return

    try:
        import urllib.request, urllib.parse, ssl
        
        # FIX: Create a context that ignores the certificate handshake error [ASN1]
        context = ssl._create_unverified_context()
        
        url  = "https://api.telegram.org/bot" + token + "/sendMessage"
        data = urllib.parse.urlencode({
            "chat_id":    chat_id,
            "text":       message
        }).encode()
        
        # FIX: Pass the 'context' to the urlopen call
        urllib.request.urlopen(
            urllib.request.Request(url, data=data),
            timeout=8,
            context=context
        )
        log.info("  [TELEGRAM] sent")
    except Exception as e:
        # Keep this visible; otherwise users think Telegram is enabled but silent.
        log.warning("  [TELEGRAM] send failed: %s | message_len=%s", e, len(str(message)))

def tg_heartbeat(cfg: dict, balance: float, daily_pnl: float,
                 positions: list, regime: str, adx: float):
    """Send periodic status heartbeat."""
    mode  = "TESTNET" if cfg.get("testnet") else "LIVE"
    sign  = "+" if daily_pnl >= 0 else ""
    lines = [
        "APEX HEARTBEAT [" + mode + "]",
        "Wallet: $" + str(round(balance, 2)),
        "Daily P&L: " + sign + "$" + str(round(daily_pnl, 2)),
        "Positions: " + str(len(positions)) + "  "
        "Regime: " + regime.upper() + "  ADX: " + str(round(adx, 1)),
    ]
    for p in positions[:4]:
        pct = p.pnl_pct(p.entry_price)
        lines.append("  " + p.symbol + " " + p.direction
                     + " " + ("+" if pct >= 0 else "") + str(round(pct, 2)) + "%")
    tg_send(cfg, chr(10).join(lines))


def get_regime(df: pd.DataFrame, cfg: dict) -> str:
    if "adx" not in df.columns:
        return "normal"
    if df is None or len(df) < 1:
        return "normal"
    adx = df["adx"].iloc[-1]
    if adx >= cfg["adx_strong"]:
        return "strong"
    if adx < cfg["adx_weak"]:
        return "weak"
    return "normal"


# ==============================================================================
#  SIGNAL  -- live-grade, 5-filter logic
#
#  LONG  requires ALL of:
#    1. Price ABOVE 200 EMA        (macro uptrend confirmed)
#    2. ADX >= adx_min_entry       (real trend, not choppy sideways)
#    3. EMA9 > EMA21               (short-term momentum is up)
#    4. RSI < rsi_oversold         (genuine oversold dip)
#       OR fresh EMA9/21 cross up  (momentum just turned up)
#    5. Volume > average * factor  (conviction behind the move)
#
#  SHORT requires ALL of:
#    1. Price BELOW 200 EMA        (macro downtrend confirmed)
#    2. ADX >= adx_min_entry       (real trend, not choppy sideways)
#    3. EMA9 < EMA21               (short-term momentum is down)
#    4. RSI > rsi_overbought       (genuine overbought)
#       OR fresh EMA9/21 cross down (momentum just turned down)
#    5. Volume > average * factor  (conviction behind the move)
#
#  Any single filter fails -> HOLD. No trade. No exceptions.
#  This eliminates: whipsawing, buying crashes, shorting pumps,
#  trading in choppy markets, and low-volume fakeouts.
# ==============================================================================
def get_signal(df: pd.DataFrame, cfg: dict, htf_bias: str = "NEUTRAL") -> str:
    """Live signal logic aligned with backtester.

    Mean-reversion SHORT requires 1h BEAR + moderate ADX.
    Momentum SHORT requires 1h BEAR + strong ADX.
    """
    if df is None or len(df) < 2:
        return "HOLD"

    latest = df.iloc[-1]

    # PATCH: protect against missing indicators
    required_cols = [
        "rsi",
        "adx",
        "ema_fast",
        "ema_slow",
    ]

    for col in required_cols:
        if col not in latest.index:
            return "HOLD"

    price     = latest["close"]
    rsi       = latest["rsi"]
    adx       = latest["adx"]
    ema_fast  = latest["ema_fast"]
    ema_slow  = latest["ema_slow"]
    ema_trend = latest["ema_trend"]
    volume    = latest["volume"]
    vol_avg   = latest["vol_avg"]

    uptrend   = ema_fast > ema_slow
    downtrend = ema_fast < ema_slow

    # No trading in choppy/weak markets.
    if adx < cfg["adx_min_entry"]:
        return "HOLD"

    # Volume confirmation. With volume_factor=0 this is always true.
    vol_ok = volume > vol_avg * cfg["volume_factor"]

    mom_min = cfg.get("rsi_momentum_min", 52)
    mom_max = cfg.get("rsi_momentum_max", 100 - mom_min)

    # Mean-reversion LONG: oversold dip in confirmed uptrend.
    if (
        price > ema_trend
        and uptrend
        and vol_ok
        and rsi < cfg["rsi_oversold"]
    ):
        return "LONG"

    # Mean-reversion SHORT: overbought peak in confirmed downtrend,
    # but only when 1h agrees and ADX is not too strong.
    if (
        price < ema_trend
        and downtrend
        and vol_ok
        and rsi > cfg["rsi_overbought"]
        and adx < 30
        and htf_bias == "BEAR"
    ):
        return "SHORT"

    # Momentum LONG: strong trend continuation.
    if (
        mom_min > 0
        and adx >= cfg["adx_momentum"]
        and price > ema_trend
        and uptrend
        and vol_ok
        and rsi > mom_min
        and rsi < cfg["rsi_overbought"]
        and htf_bias == "BULL"
    ):
        return "LONG"

    # Momentum SHORT: strong bearish trend continuation, only with 1h BEAR.
    if (
        mom_max > 0
        and adx >= cfg["adx_momentum"]
        and price < ema_trend
        and downtrend
        and vol_ok
        and rsi < mom_max
        and rsi > cfg["rsi_oversold"]
        and htf_bias == "BEAR"
    ):
        return "SHORT"

    return "HOLD"


# ==============================================================================
#  HTF BIAS  -- 1h trend direction filter
#  Returns "BULL", "BEAR", or "NEUTRAL"
#  BULL  -> only LONG trades allowed on 15m
#  BEAR  -> only SHORT trades allowed on 15m
#  NEUTRAL -> no new trades (mixed signals)
# ==============================================================================
def get_htf_bias(df_1h, cfg: dict) -> str:
    if df_1h is None or len(df_1h) < 30:
        return "NEUTRAL"
    try:
        ema_fast = ta_lib.trend.EMAIndicator(
            close=df_1h["close"], window=cfg["htf_ema_fast"]
        ).ema_indicator().iloc[-1]
        ema_slow = ta_lib.trend.EMAIndicator(
            close=df_1h["close"], window=cfg["htf_ema_slow"]
        ).ema_indicator().iloc[-1]
        rsi_1h = ta_lib.momentum.RSIIndicator(
            close=df_1h["close"], window=cfg["htf_rsi_period"]
        ).rsi().iloc[-1]
        price = df_1h["close"].iloc[-1]

        bull = ema_fast > ema_slow and rsi_1h > 50 and price > ema_slow
        bear = ema_fast < ema_slow and rsi_1h < 50 and price < ema_slow

        if bull: return "BULL"
        if bear: return "BEAR"
        return "NEUTRAL"
    except Exception as e:
        log.warning("HTF bias calculation failed: %s", e)
        return "NEUTRAL"


# ==============================================================================
#  ORDER EXECUTION
# ==============================================================================
def _detect_exchange_hedge_mode(client: Client) -> Optional[bool]:
    """Return actual Binance position mode: True=HEDGE, False=ONE_WAY.
    Falls back to None if the client/library cannot query it.
    """
    try:
        if hasattr(client, "futures_get_position_mode"):
            data = client.futures_get_position_mode()
        else:
            data = client.futures_position_mode()
        val = data.get("dualSidePosition")
        if isinstance(val, str):
            return val.lower() == "true"
        return bool(val)
    except Exception as e:
        log.warning("Position mode detect failed; using config fallback: %s", e)
        return None


def configure_position_mode(client: Client, cfg: dict):
    """Set/detect exchange position mode once.

    If user asks ONE_WAY but Binance cannot switch because positions/open orders
    exist, we keep the actual exchange mode and send compatible orders. This
    prevents -4061 order failures.
    """
    global EXCHANGE_HEDGE_MODE
    desired_hedge = str(cfg.get("position_mode", "ONE_WAY")).upper() == "HEDGE"
    actual = _detect_exchange_hedge_mode(client)

    if actual is not None and actual == desired_hedge:
        EXCHANGE_HEDGE_MODE = actual
    else:
        try:
            if hasattr(client, "futures_change_position_mode"):
                client.futures_change_position_mode(dualSidePosition="true" if desired_hedge else "false")
                EXCHANGE_HEDGE_MODE = desired_hedge
                log.info("Position mode changed to %s", "HEDGE" if desired_hedge else "ONE_WAY")
            else:
                EXCHANGE_HEDGE_MODE = actual if actual is not None else desired_hedge
        except Exception as e:
            EXCHANGE_HEDGE_MODE = actual if actual is not None else desired_hedge
            log.warning(
                "Position mode change to %s failed: %s — using detected mode: %s",
                "HEDGE" if desired_hedge else "ONE_WAY", e,
                "HEDGE" if EXCHANGE_HEDGE_MODE else "ONE_WAY"
            )

    log.info("Position mode active: %s", "HEDGE" if EXCHANGE_HEDGE_MODE else "ONE_WAY")


def _is_hedge_mode() -> bool:
    if EXCHANGE_HEDGE_MODE is not None:
        return bool(EXCHANGE_HEDGE_MODE)
    return str(CONFIG.get("position_mode", "ONE_WAY")).upper() == "HEDGE"


def _order_kwargs_for_mode(direction: str, closing: bool = False) -> dict:
    """Return Binance order kwargs matching ACTUAL exchange position mode.

    ONE_WAY: do not send positionSide. Use reduceOnly for closing orders.
    HEDGE: send positionSide LONG/SHORT and do not use reduceOnly.
    """
    if _is_hedge_mode():
        return {"positionSide": direction}
    if closing:
        return {"reduceOnly": True}
    return {}


def place_exchange_stop(client: Client, symbol: str, direction: str,
                        qty: float, stop_price: float,
                        qty_prec: int, price_prec: int,
                        dry_run: bool) -> Optional[str]:
    """
    Place a STOP_MARKET order on Binance as exchange-side protection.
    This fires even if the bot crashes, loses network, or is too slow.
    Returns the orderId string or None on failure.
    """
    close_side = "SELL" if direction == "LONG" else "BUY"
    qty_str    = format_qty(qty, qty_prec)
    # Round stop price to exchange precision
    sp_str     = f"{stop_price:.{price_prec}f}"

    log.info("  [XCHG-SL] %-10s %-5s STOP_MARKET qty=%s stopPrice=%s",
             symbol, direction, qty_str, sp_str)
    if dry_run:
        log.info("  [DRY RUN] exchange SL not placed")
        return "DRY_RUN_SL"
    try:
        kwargs = _order_kwargs_for_mode(direction, closing=True)
        order = client.futures_create_order(
            symbol=symbol,
            side=close_side,
            type="STOP_MARKET",
            quantity=qty_str,
            stopPrice=sp_str,
            closePosition=False,
            workingType="MARK_PRICE",  # use mark price to avoid wicks
            priceProtect=True,
            **kwargs,
        )
        sl_id = str(order.get("orderId", ""))
        log.info("  [XCHG-SL] placed orderId=%s", sl_id)
        return sl_id
    except BinanceAPIException as e:
        log.warning("  [XCHG-SL] failed to place: %s — software SL still active", e)
        return None


def cancel_exchange_stop(client: Client, symbol: str,
                         order_id: str, dry_run: bool):
    """Cancel exchange-side stop order when position closes normally."""
    if not order_id or order_id == "DRY_RUN_SL":
        return
    try:
        client.futures_cancel_order(symbol=symbol, orderId=int(order_id))
        log.info("  [XCHG-SL] cancelled orderId=%s", order_id)
    except BinanceAPIException as e:
        log.warning("  [XCHG-SL] cancel failed: %s", e)


def place_futures_order(client: Client, symbol: str, side: str,
                        qty: float, qty_prec: int,
                        dry_run: bool) -> Optional[dict]:
    """
    side: "BUY" (open long) or "SELL" (open short)
    qty_prec: exchange decimal precision for this symbol
    Quantity sent as exchange-exact string to avoid float artifacts.
    """
    position_side = "LONG" if side == "BUY" else "SHORT"
    price   = futures_price(client, symbol)
    qty_str = format_qty(qty, qty_prec)

    log.info("  %-10s  %-5s  %-5s  qty=%s  ~$%.2f",
             symbol, side, position_side, qty_str, qty * price)

    if dry_run:
        log.info("  [DRY RUN] order not sent")
        return {"avgPrice": str(price), "executedQty": qty_str, "side": side}

    try:
        kwargs = _order_kwargs_for_mode(position_side, closing=False)
        order = client.futures_create_order(
            symbol=symbol,
            side=side,
            type="MARKET",
            quantity=qty_str,
            **kwargs,
        )
        # Testnet sometimes returns avgPrice=0 — patch it with current price
        avg = float(order.get("avgPrice") or 0)
        if avg == 0:
            order["avgPrice"] = str(price)
        log.info("  Order filled: orderId=%s avgPrice=%s",
                 order.get("orderId"), order.get("avgPrice"))
        return order
    except BinanceAPIException as e:
        log.error("  Order failed (%s %s): %s", side, symbol, e)
        return None


def close_futures_position(client: Client, symbol: str, direction: str,
                            qty: float, qty_prec: int,
                            dry_run: bool) -> Optional[dict]:
    """
    direction: "LONG" -> close with SELL; "SHORT" -> close with BUY
    qty_prec: exchange decimal precision for this symbol
    """
    close_side = "SELL" if direction == "LONG" else "BUY"
    price   = futures_price(client, symbol)
    qty_str = format_qty(qty, qty_prec)

    log.info("  %-10s  CLOSE %-5s  qty=%s  ~$%.2f",
             symbol, direction, qty_str, qty * price)

    if dry_run:
        log.info("  [DRY RUN] close not sent")
        return {"avgPrice": str(price), "executedQty": qty_str}

    try:
        kwargs = _order_kwargs_for_mode(direction, closing=True)
        order = client.futures_create_order(
            symbol=symbol,
            side=close_side,
            type="MARKET",
            quantity=qty_str,
            **kwargs,
        )
        # Testnet sometimes returns avgPrice=0 — patch with current price
        avg = float(order.get("avgPrice") or 0)
        if avg == 0:
            order["avgPrice"] = str(price)
        log.info("  Close filled: orderId=%s avgPrice=%s",
                 order.get("orderId"), order.get("avgPrice"))
        return order
    except BinanceAPIException as e:
        log.error("  Close failed (%s %s): %s", direction, symbol, e)
        # Check if position actually closed despite the error
        # -2022 often means position no longer exists (already closed)
        if e.code in (-2022, -4061):
            try:
                positions = client.futures_position_information(symbol=symbol)
                for p in positions:
                    pos_side = p.get("positionSide", "")
                    amt = float(p.get("positionAmt", 0))
                    if ((_is_hedge_mode() and pos_side == direction) or (not _is_hedge_mode())) and abs(amt) > 0:
                        return None  # still open, genuine failure
                # Position is gone — treat as successful close
                log.info("  Position confirmed closed on exchange (code %d)", e.code)
                return {"avgPrice": str(price), "executedQty": qty_str,
                        "confirmed_closed": True}
            except Exception as e2:
                log.warning("  Could not verify position status: %s", e2)
        return None
    except (requests.exceptions.ReadTimeout,
            requests.exceptions.ConnectionError) as e:
        # Network timeout — order may have gone through, verify position
        log.warning("  Close network timeout (%s %s): %s — verifying position...",
                    direction, symbol, e)
        try:
            time.sleep(2)  # brief wait for order to process
            positions = client.futures_position_information(symbol=symbol)
            for p in positions:
                pos_side = p.get("positionSide", "")
                amt = float(p.get("positionAmt", 0))
                if ((_is_hedge_mode() and pos_side == direction) or (not _is_hedge_mode())) and abs(amt) > 0:
                    log.warning("  Position still open after timeout — will retry")
                    return None
            # Position gone — close went through despite timeout
            log.info("  Close confirmed via position check (timeout recovery)")
            return {"avgPrice": str(price), "executedQty": qty_str,
                    "timeout_recovery": True}
        except Exception as e2:
            log.warning("  Could not verify after timeout: %s", e2)
            return None


# ==============================================================================
#  POSITION  (with trailing stop, works for both LONG and SHORT)
# ==============================================================================
@dataclass
class Position:
    symbol:      str
    direction:   str          # "LONG" or "SHORT"
    qty:         float
    entry_price: float
    cfg:         dict
    label:       str = ""
    opened_at:   datetime = field(default_factory=lambda: datetime.now(tz=timezone.utc))

    atr_sl_price: float = 0.0   # ATR-based SL price override (0 = use fixed %)
    atr_tp_price: float = 0.0   # ATR-based TP price override (0 = use fixed %)

    def __post_init__(self):
        tp_mult = (1 + self.cfg["take_profit_pct"]) if self.direction == "LONG" \
                  else (1 - self.cfg["take_profit_pct"])
        sl_mult = (1 - self.cfg["stop_loss_pct"])   if self.direction == "LONG" \
                  else (1 + self.cfg["stop_loss_pct"])
        # Use ATR-based prices if available, else fixed %
        self.take_profit = self.atr_tp_price if self.atr_tp_price > 0 \
                           else self.entry_price * tp_mult
        self.stop_loss   = self.atr_sl_price if self.atr_sl_price > 0 \
                           else self.entry_price * sl_mult
        self.high_water  = self.entry_price
        self.trailing_on = False
        sl_pct = abs(self.entry_price - self.stop_loss) / self.entry_price * 100
        log.info(
            "  [OPEN]  %-10s %-5s %s | qty=%.4f entry=%.4f "
            "TP=%.4f SL=%.4f (SL=%.2f%%)",
            self.symbol, self.direction, self.label,
            self.qty, self.entry_price,
            self.take_profit, self.stop_loss, sl_pct
        )

    def update_trail(self, price: float):
        if not self.cfg["trailing_stop_enabled"]:
            return
        if self.direction == "LONG":
            if price > self.high_water:
                self.high_water = price
            gain = (self.high_water - self.entry_price) / self.entry_price
            if gain >= self.cfg["trailing_activation_pct"]:
                new_sl = self.high_water * (1 - self.cfg["trailing_distance_pct"])
                if new_sl > self.stop_loss:
                    self.stop_loss   = new_sl
                    self.trailing_on = True
        else:  # SHORT
            if price < self.high_water:
                self.high_water = price
            gain = (self.entry_price - self.high_water) / self.entry_price
            if gain >= self.cfg["trailing_activation_pct"]:
                new_sl = self.high_water * (1 + self.cfg["trailing_distance_pct"])
                if new_sl < self.stop_loss:
                    self.stop_loss   = new_sl
                    self.trailing_on = True

    def should_close(self, price: float) -> Optional[str]:
        self.update_trail(price)
        if self.direction == "LONG":
            if price >= self.take_profit:
                return "TAKE_PROFIT"
            if price <= self.stop_loss:
                return "TRAILING_STOP" if self.trailing_on else "STOP_LOSS"
        else:
            if price <= self.take_profit:
                return "TAKE_PROFIT"
            if price >= self.stop_loss:
                return "TRAILING_STOP" if self.trailing_on else "STOP_LOSS"
        return None

    def pnl_pct(self, price: float) -> float:
        if self.direction == "LONG":
            return (price - self.entry_price) / self.entry_price * 100
        return (self.entry_price - price) / self.entry_price * 100

    def net_pnl_usdt(self, exit_price: float, fee_pct: float,
                     leverage: int, funding_rate: float) -> float:
        # gross = actual profit in USDT on the notional position
        # qty already reflects leverage (qty = notional/price, not margin/price)
        if self.direction == "LONG":
            gross = (exit_price - self.entry_price) * self.qty
        else:
            gross = (self.entry_price - exit_price) * self.qty

        # Fees on notional value (entry + exit)
        fees    = (self.entry_price + exit_price) * self.qty * fee_pct
        # Funding cost on margin (notional / leverage)
        funding = self.entry_price * self.qty / leverage * funding_rate
        # Do NOT multiply gross by leverage — it's already the notional P&L
        return gross - fees - funding

    def funding_cost_estimate(self, funding_rate: float, leverage: int) -> float:
        return self.entry_price * self.qty / leverage * funding_rate


# ==============================================================================
#  PROFIT MANAGER  (hybrid reinvest / withdraw logic)
# ==============================================================================
class ProfitManager:
    def __init__(self, cfg: dict, starting_balance: float):
        self.mode          = cfg["profit_mode"]
        self.reinvest_r    = cfg["reinvest_ratio"]
        self.effective_bal = starting_balance    # grows with reinvested profits
        self.total_withdrawn   = 0.0
        self.total_reinvested  = 0.0
        self.total_net_pnl     = 0.0

    def process(self, net_pnl_usdt: float):
        """Split profit per mode and update effective balance."""
        self.total_net_pnl += net_pnl_usdt

        if net_pnl_usdt <= 0:
            # Losses always reduce effective balance
            self.effective_bal += net_pnl_usdt
            return

        if self.mode == "compound":
            reinvested = net_pnl_usdt
            withdrawn  = 0.0
        elif self.mode == "withdraw":
            reinvested = 0.0
            withdrawn  = net_pnl_usdt
        else:  # hybrid
            reinvested = net_pnl_usdt * self.reinvest_r
            withdrawn  = net_pnl_usdt * (1 - self.reinvest_r)

        self.effective_bal    += reinvested
        self.total_reinvested += reinvested
        self.total_withdrawn  += withdrawn

        if withdrawn > 0:
            log.info(
                "  [PROFIT] net=%.4f USDT | reinvested=%.4f (%.0f%%) | "
                "withdrawn=%.4f (%.0f%%) | wallet_bal=%.2f",
                net_pnl_usdt,
                reinvested, self.reinvest_r * 100,
                withdrawn, (1 - self.reinvest_r) * 100,
                self.effective_bal
            )
        else:
            log.info(
                "  [PROFIT] net=%.4f USDT | fully reinvested | wallet_bal=%.2f",
                net_pnl_usdt, self.effective_bal
            )

    def summary(self):
        log.info(
            "  [WALLET] effective_balance=%.2f | total_reinvested=%.4f | "
            "total_withdrawn=%.4f | total_net_pnl=%.4f",
            self.effective_bal,
            self.total_reinvested,
            self.total_withdrawn,
            self.total_net_pnl,
        )


# ==============================================================================
#  DAILY TRACKER
# ==============================================================================
class DailyTracker:
    def __init__(self):
        self.date         = datetime.now(tz=timezone.utc).date()
        self.realized_pnl = 0.0
        self.trades       = 0
        self.wins         = 0

    def reset_if_new_day(self) -> bool:
        today = datetime.now(tz=timezone.utc).date()
        if today != self.date:
            log.info(
                "-- New UTC day --  P&L=%.4f USDT  trades=%d  wins=%d  losses=%d",
                self.realized_pnl, self.trades,
                self.wins, self.trades - self.wins
            )
            self.date         = today
            self.realized_pnl = 0.0
            self.trades       = 0
            self.wins         = 0
            return True
        return False

    def record(self, pnl: float):
        self.realized_pnl += pnl
        self.trades += 1
        if pnl > 0:
            self.wins += 1
        wr = self.wins / self.trades * 100 if self.trades else 0
        log.info(
            "  [DAY]  pnl=%+.4f USDT  trades=%d  win_rate=%.0f%%",
            self.realized_pnl, self.trades, wr
        )

    def target_reached(self, balance: float, target_pct: float) -> bool:
        return self.realized_pnl >= balance * (target_pct / 100)


# ==============================================================================
#  COOLDOWN TRACKER  -- prevents re-entering too soon after a close
# ==============================================================================
class CooldownTracker:
    """Tracks the last close candle index per symbol+direction."""
    def __init__(self):
        self.last_close: dict = {}   # key: (symbol, direction) -> candle_index

    def record_close(self, symbol: str, direction: str,
                     candle_idx: int, reason: str = "", cfg: dict = None):
        """Record close with reason-aware cooldown duration."""
        self.last_close[(symbol, direction)] = candle_idx
        # Store the reason so is_ready can use per-reason cooldown
        self.last_reason = getattr(self, "last_reason", {})
        self.last_reason[(symbol, direction)] = reason

    def is_ready(self, symbol: str, direction: str,
                 candle_idx: int, cooldown: int, cfg: dict = None) -> bool:
        last = self.last_close.get((symbol, direction))
        if last is None:
            return True
        # Use per-reason cooldown if available
        reason = getattr(self, "last_reason", {}).get((symbol, direction), "")
        if cfg:
            if "STOP_LOSS" in reason:
                cooldown = cfg.get("cooldown_sl", cooldown)
            elif "TAKE_PROFIT" in reason:
                cooldown = cfg.get("cooldown_tp", cooldown)
            elif "TRAILING_STOP" in reason:
                cooldown = cfg.get("cooldown_trail", cooldown)
            elif "SIGNAL_REVERSAL" in reason:
                cooldown = cfg.get("cooldown_signal", cooldown)
        ready = (candle_idx - last) >= cooldown
        if not ready:
            remaining = cooldown - (candle_idx - last)
            reason_short = reason.split("_")[0] if reason else "CLOSE"
            log.info("  %-10s %-5s cooldown[%s]: %d candles remaining",
                     symbol, direction, reason_short, remaining)
        return ready



# ==============================================================================
#  SAFETY / OPERATOR CONTROL HELPERS
# ==============================================================================


def sync_positions_from_exchange(client: Client, tracked: list, cfg: dict, sym_info: dict) -> list:
    """Make Binance live positions the source of truth.

    - Adds positions that exist on Binance but are missing from bot memory.
    - Removes positions from memory when Binance is flat.
    - Preserves trailing/high-water state for positions already tracked.
    """
    try:
        rows = client.futures_position_information()
    except Exception as e:
        log.warning("  [SYNC] Binance position sync failed: %s", e)
        return tracked

    existing = {(p.symbol, p.direction): p for p in tracked}
    active_keys = set()
    synced = []

    for r in rows:
        try:
            amt = float(r.get("positionAmt", 0) or 0)
            if abs(amt) < 1e-12:
                continue
            sym = r.get("symbol")
            if not sym:
                continue
            pos_side = str(r.get("positionSide", "BOTH")).upper()
            if _is_hedge_mode() and pos_side in ("LONG", "SHORT"):
                direction = pos_side
            else:
                direction = "LONG" if amt > 0 else "SHORT"
            qty = abs(amt)
            entry = float(r.get("entryPrice", 0) or 0)
            if entry <= 0:
                continue

            key = (sym, direction)
            active_keys.add(key)
            if key in existing:
                pos = existing[key]
                if abs(pos.qty - qty) > 1e-12:
                    log.info("  [SYNC] %-10s %-5s qty %.8f -> %.8f", sym, direction, pos.qty, qty)
                    pos.qty = qty
                if abs(pos.entry_price - entry) / max(entry, 1e-12) > 0.002:
                    log.info("  [SYNC] %-10s %-5s entry %.8f -> %.8f", sym, direction, pos.entry_price, entry)
                    pos.entry_price = entry
                synced.append(pos)
            else:
                local_cfg = cfg_for_symbol(cfg, sym) if 'cfg_for_symbol' in globals() else cfg
                pos = Position(sym, direction, qty, entry, local_cfg, label="EXCHANGE_SYNC")
                pos.exchange_sl_id = ""
                log.warning("  [SYNC] imported live Binance position: %-10s %-5s qty=%.8f entry=%.8f",
                            sym, direction, qty, entry)
                synced.append(pos)
                try:
                    if sym not in sym_info:
                        sym_info[sym] = get_symbol_info(client, sym)
                except Exception:
                    pass
        except Exception as e:
            log.warning("  [SYNC] could not parse exchange position row: %s", e)

    for p in tracked:
        if (p.symbol, p.direction) not in active_keys:
            log.info("  [SYNC] %-10s %-5s no longer on Binance — removed from bot memory",
                     p.symbol, p.direction)
            # Write a proper CLOSE line so server adds it to trade history
            try:
                last_price = getattr(p, "_last_price", p.entry_price)
                net = p.net_pnl_usdt(last_price, cfg.get("fee_pct", 0.0004),
                                     cfg.get("leverage", 2), 0)                       if hasattr(p, "net_pnl_usdt") else 0.0
                log.info(
                    "  [CLOSE] %-10s %-5s EXCHANGE_SL | "
                    "entry=%.4f exit=%.4f pnl=%+.2f%% net=%+.4f USDT",
                    p.symbol, p.direction,
                    p.entry_price, last_price,
                    p.pnl_pct(last_price), net
                )
            except Exception:
                pass

    return synced


def read_control_command() -> dict:
    """Read one-shot commands written by dashboard/launcher/server."""
    if not CONTROL_FILE.exists():
        return {}
    try:
        with open(CONTROL_FILE, "r", encoding="utf-8-sig", errors="replace") as f:
            return json.load(f) or {}
    except Exception as e:
        log.warning("  [CONTROL] command read failed: %s", e)
        return {}


def write_control_command(cmd: dict):
    try:
        with open(CONTROL_FILE, "w", encoding="utf-8") as f:
            json.dump(cmd, f, indent=2)
    except Exception as e:
        log.warning("  [CONTROL] command write failed: %s", e)


def clear_one_shot_commands(cmd: dict = None) -> dict:
    """Clear all one-shot operator commands.

    Safe Stop must not survive a restart. Close commands must not repeat.
    """
    clean = dict(cmd or {})
    for k in (
        "safe_stop", "safe_stop_requested", "safe_stop_active",
        "close_all_now", "emergency_close_all", "close_selected_now",
        "stop_bot_only", "shutdown_after_flat",
    ):
        clean[k] = False
    clean["close_selected_symbols"] = []
    clean["market_close_selected_symbols"] = []
    write_control_command(clean)
    return clean

# backward-compatible name used by older code paths
def clear_close_commands(cmd: dict) -> dict:
    return clear_one_shot_commands(cmd)


def local_time_in_windows(windows) -> bool:
    """Return True when local HH:MM is inside any configured window.

    Windows may cross midnight, e.g. ["16:00", "09:00"].
    """
    if not windows:
        return True
    now = datetime.now()
    cur = now.hour * 60 + now.minute
    for item in windows:
        try:
            start, end = item[0], item[1]
            sh, sm = [int(x) for x in start.split(":")[:2]]
            eh, em = [int(x) for x in end.split(":")[:2]]
            a = sh * 60 + sm
            b = eh * 60 + em
            if a <= b:
                if a <= cur < b:
                    return True
            else:
                if cur >= a or cur < b:
                    return True
        except Exception:
            continue
    return False


def new_entries_allowed(cfg: dict, safe_stop_active: bool) -> bool:
    # safe_stop is a one-shot control command only. Do not read it from config.
    if safe_stop_active:
        return False
    if cfg.get("trading_hours_enabled", False):
        return local_time_in_windows(cfg.get("trading_windows", []))
    return True


def cfg_for_symbol(cfg: dict, symbol: str) -> dict:
    """Return a copy of cfg with per-symbol overrides applied."""
    out = dict(cfg)
    ov = (cfg.get("symbol_overrides") or {}).get(symbol, {}) or {}
    # enabled is handled separately; don't copy it into strategy math.
    for k, v in ov.items():
        if k == "enabled":
            continue
        out[k] = v
    return out


def symbol_enabled(cfg: dict, symbol: str) -> bool:
    ov = (cfg.get("symbol_overrides") or {}).get(symbol, {}) or {}
    return bool(ov.get("enabled", True))


def calc_market_mode(client: Client, cfg: dict) -> str:
    """BTC daily mixed regime: BEAR / RECOVERY / BULL.

    RECOVERY means BTC is still below EMA200, but above EMA50. This catches early
    bull transitions so the bot can reduce short bias and allow mixed trading.
    """
    forced = str(cfg.get("market_mode", "auto")).upper()
    if forced in ("BEAR", "RECOVERY", "BULL", "MIXED"):
        return "RECOVERY" if forced == "MIXED" else forced
    try:
        raw = client.futures_klines(symbol="BTCUSDT", interval=Client.KLINE_INTERVAL_1DAY, limit=220)
        if not raw or len(raw) < 200:
            return "RECOVERY"
        closes = pd.Series([float(r[4]) for r in raw])
        ema50 = closes.ewm(span=50, adjust=False).mean().iloc[-1]
        ema200 = closes.ewm(span=200, adjust=False).mean().iloc[-1]
        last = closes.iloc[-1]
        if last > ema200:
            return "BULL"
        if cfg.get("mixed_mode_enabled", True) and last > ema50:
            return "RECOVERY"
        if cfg.get("mixed_mode_enabled", True) and ema50 > ema200:
            return "RECOVERY"
        return "BEAR"
    except Exception as e:
        log.warning("  [REGIME] market mode check failed: %s", e)
        return "RECOVERY"


def get_manual_bias_pct(cfg: dict) -> int:
    """Return operator slider value: 0=BULL 100%, 50=mixed, 100=BEAR 100%."""
    try:
        pct = int(round(float(cfg.get("market_bias_pct", 50)) / 10) * 10)
    except Exception:
        pct = 50
    return max(0, min(100, pct))


def market_bias_weights(cfg: dict) -> tuple:
    """Return (bull_weight, bear_weight) from the manual bias slider."""
    pct = get_manual_bias_pct(cfg)
    bull_w = (100 - pct) / 100.0
    bear_w = pct / 100.0
    return bull_w, bear_w


def _auto_market_gate_and_size(signal: str, market_mode: str, cfg: dict) -> tuple:
    """Pure AUTO gate used by AUTO and HYBRID modes."""
    if signal == "SHORT" and cfg.get("bull_no_shorts", True) and market_mode == "BULL":
        return False, 0.0, "AUTO BULL blocks SHORT"
    if signal == "LONG" and market_mode == "BEAR" and not cfg.get("allow_longs_in_bear", False):
        return False, 0.0, "AUTO BEAR blocks LONG"
    if market_mode == "RECOVERY":
        return True, float(cfg.get("recovery_size_factor", 0.6)), "AUTO RECOVERY mixed size"
    return True, 1.0, f"AUTO {market_mode}"


def market_gate_and_size(signal: str, market_mode: str, cfg: dict) -> tuple:
    """Return (allowed, size_factor, label) for AUTO/HYBRID/MANUAL market bias.

    AUTO:
      Bot decides from BTC regime only.
    MANUAL:
      Operator slider controls side weights directly.
    HYBRID / AUTO_MANUAL:
      Bot still reads the market regime, but your slider influences sizing.
      Example 70% BULL with RECOVERY mode: LONG size is favored, SHORT reduced.
    """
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

        # If AUTO blocks a side completely, HYBRID can still allow a very small
        # position only when the operator strongly favors that side.
        if not auto_ok and manual_weight < 0.70:
            return False, 0.0, f"HYBRID {auto_label}; manual {100-pct}% BULL / {pct}% BEAR not strong enough"
        if blended <= 0:
            return False, 0.0, f"HYBRID blocks {signal}"
        return True, max(min_factor, blended), (
            f"HYBRID {auto_label} + manual {100-pct}% BULL / {pct}% BEAR "
            f"(influence {int(influence*100)}%)"
        )

    return auto_ok, auto_factor, auto_label


def dominant_bias_side(cfg: dict, market_mode: str) -> Optional[str]:
    """Return dominant side from AUTO/MANUAL bias, or None for mixed/neutral.

    LONG means bull-dominant; SHORT means bear-dominant. This is used only for
    optional soft-exit / close-opposite behavior on bias changes.
    """
    mode = str(cfg.get("market_bias_mode", "auto")).lower()
    if mode in ("manual", "hybrid", "auto_manual", "auto+manual"):
        pct = get_manual_bias_pct(cfg)
        if pct <= 40:
            return "LONG"
        if pct >= 60:
            return "SHORT"
        return None
    if market_mode == "BULL":
        return "LONG"
    if market_mode == "BEAR":
        return "SHORT"
    return None


def close_opposite_positions_on_bias_change(client: Client, positions: list, sym_info: dict,
                                            cfg: dict, dominant_side: str,
                                            soft_only: bool = True) -> list:
    """Close positions opposite to dominant bias.

    If soft_only=True, close only opposite positions already above
    soft_exit_min_profit_pct. Losing/flat positions continue with TP/SL/trailing.
    """
    if dominant_side not in ("LONG", "SHORT"):
        return positions
    threshold = float(cfg.get("soft_exit_min_profit_pct", 0.05))
    remaining = []
    for pos in positions:
        if pos.direction == dominant_side:
            remaining.append(pos)
            continue
        try:
            price = futures_price(client, pos.symbol)
            pnl_pct = pos.pnl_pct(price)
            if soft_only and pnl_pct < threshold:
                log.info(
                    "  [SOFT-EXIT] %-10s %-5s opposite bias but pnl=%.2f%% < %.2f%% — keep",
                    pos.symbol, pos.direction, pnl_pct, threshold,
                )
                remaining.append(pos)
                continue
            qprec = sym_info.get(pos.symbol, {}).get("qty_prec", 3)
            order = close_futures_position(client, pos.symbol, pos.direction, pos.qty, qprec, cfg.get("dry_run", False))
            if order:
                try:
                    cancel_exchange_stop(client, pos.symbol, getattr(pos, "exchange_sl_id", ""), cfg.get("dry_run", False))
                except Exception:
                    pass
                log.warning(
                    "  [BIAS-EXIT] %-10s %-5s closed at %.2f%% pnl after bias changed to %s",
                    pos.symbol, pos.direction, pnl_pct, dominant_side,
                )
            else:
                log.warning("  [BIAS-EXIT] %-10s close failed; keeping position", pos.symbol)
                remaining.append(pos)
        except Exception as e:
            log.warning("  [BIAS-EXIT] %-10s error: %s", getattr(pos, "symbol", "?"), e)
            remaining.append(pos)
    return remaining

def close_tracked_positions(client: Client, positions: list, sym_info: dict, cfg: dict,
                            symbols_to_close=None, reason="OPERATOR_CLOSE") -> list:
    """Close tracked bot positions at market. Returns remaining positions."""
    selected = None
    if symbols_to_close:
        selected = {s.upper().strip() for s in symbols_to_close if s}
    remaining = []
    for pos in positions:
        if selected is not None and pos.symbol not in selected:
            remaining.append(pos)
            continue
        try:
            qprec = sym_info.get(pos.symbol, {}).get("qty_prec", 3)
            order = close_futures_position(client, pos.symbol, pos.direction, pos.qty, qprec, cfg.get("dry_run", False))
            if order:
                try:
                    cancel_exchange_stop(client, pos.symbol, getattr(pos, "exchange_sl_id", ""), cfg.get("dry_run", False))
                except Exception:
                    pass
                log.info("  [CONTROL] %-10s %-5s closed by %s", pos.symbol, pos.direction, reason)
            else:
                log.warning("  [CONTROL] %-10s %-5s close failed; keeping position", pos.symbol, pos.direction)
                remaining.append(pos)
        except Exception as e:
            log.warning("  [CONTROL] %-10s close error: %s", getattr(pos, "symbol", "?"), e)
            remaining.append(pos)
    return remaining

# ==============================================================================
#  MAIN BOT LOOP
# ==============================================================================
def run_bot():
    cfg     = dict(CONFIG)  # start with defaults

    if not hasattr(run_bot, "_indicator_warned"):
        run_bot._indicator_warned = set()
    # Clear stale one-shot commands on every fresh bot start.
    try:
        clear_one_shot_commands(read_control_command())
    except Exception:
        pass
    for _k in ("safe_stop", "safe_stop_requested", "safe_stop_active",
               "close_all_now", "emergency_close_all", "close_selected_now",
               "stop_bot_only", "shutdown_after_flat"):
        cfg[_k] = False

    # ── Load config override BEFORE creating client ───────────────────────────
    # This ensures testnet/live mode is read from config_override.json
    cfg = load_config_override(cfg)

    client  = make_client(cfg["testnet"])
    configure_position_mode(client, cfg)
    symbols = cfg["symbols"]

    # ── One-time futures setup per symbol ─────────────────────────────────────
    # ── Validate symbols exist on exchange ───────────────────────────────────
    # POL was rebranded from MATIC — auto-fallback if POLUSDT not found
    all_futures = {
        s["symbol"] for s in client.futures_exchange_info()["symbols"]
    }
    validated = []
    removed_at_start = []
    for sym in symbols:
        if sym in all_futures:
            validated.append(sym)
        elif sym == "POLUSDT" and "MATICUSDT" in all_futures:
            log.warning("POLUSDT not found — using MATICUSDT (MATIC/POL rebrand)")
            validated.append("MATICUSDT")
        else:
            log.error("Symbol %s not found on exchange — REMOVING from basket", sym)
            removed_at_start.append(sym)
    symbols = validated
    cfg["symbols"] = symbols
    if removed_at_start:
        save_config_symbols_safely(symbols)
    log.info("Validated basket: %s", symbols)

    sym_info = {}
    for sym in symbols:
        setup_symbol(client, sym, cfg["leverage"], cfg["margin_type"], cfg["dry_run"])
        sym_info[sym] = get_symbol_info(client, sym)

    # ── Position mode note ──────────────────────────────────────────────────
    log.info("Order mode will follow Binance actual mode: %s", "HEDGE" if _is_hedge_mode() else "ONE_WAY")

    # ── Initial balance ────────────────────────────────────────────────────────
    bal_info    = client.futures_account_balance()
    usdt_bal    = next((float(b["balance"]) for b in bal_info if b["asset"] == "USDT"), 0.0)
    profit_mgr  = ProfitManager(cfg, usdt_bal)
    daily       = DailyTracker()
    cooldown         = CooldownTracker()
    positions: list[Position] = []
    positions = sync_positions_from_exchange(client, positions, cfg, sym_info)
    pos_counter      = len(positions)
    candle_idx       = 0     # real 15m candle counter for cooldown
    _last_candle_ts  = 0     # timestamp of last seen BTC candle
    daily_mkt_regime = "RECOVERY"  # BEAR / RECOVERY / BULL, refreshed periodically
    _regime_cycle    = 0       # counter for regime refresh
    _last_heartbeat  = 0.0     # timestamp of last Telegram heartbeat
    _last_bias_side   = None    # for optional soft-exit on bias changes
    _heartbeat_secs  = cfg.get("telegram_heartbeat_hrs", 4) * 3600

    write_bot_pid_file()
    write_runtime_status("RUNNING", cfg, {"phase": "started", "pid": os.getpid()})

    log.info(
        "=== Bot started ===  symbols=%s  leverage=%dx  mode=%s(%.0f%%)  "
        "TP=+%.1f%%  SL=-%.1f%%  daily_target=%.1f%%  balance=%.2f USDT",
        symbols, cfg["leverage"],
        cfg["profit_mode"], cfg.get("reinvest_ratio", 1) * 100,
        cfg["take_profit_pct"] * 100, cfg["stop_loss_pct"] * 100,
        cfg["daily_profit_target_pct"], usdt_bal
    )

    while True:
        try:
            # ── Daily reset ───────────────────────────────────────────────────

            # Hot-reload config overrides every cycle
            # Pass client + sym_info so new tokens get leverage + info set up
            cfg = load_config_override(cfg, client, sym_info)
            # Re-sync positions every cycle so Binance is source-of-truth.
            positions = sync_positions_from_exchange(client, positions, cfg, sym_info)

            # Operator commands from dashboard / launcher.
            control_cmd = read_control_command()
            # Safe Stop is one-shot runtime control only; never use config_override.json for it.
            safe_stop_active = bool(control_cmd.get("safe_stop"))
            write_runtime_status("SAFE_STOP" if safe_stop_active else "RUNNING", cfg, {"open_positions": len(positions), "safe_stop": safe_stop_active})
            if control_cmd.get("close_all_now"):
                log.warning("  [CONTROL] CLOSE ALL requested")
                positions = close_tracked_positions(client, positions, sym_info, cfg, reason="CLOSE_ALL")
                clear_close_commands(control_cmd)
                control_cmd = read_control_command()
            selected_to_close = control_cmd.get("close_selected_symbols") or []
            if selected_to_close:
                log.warning("  [CONTROL] CLOSE SELECTED requested: %s", selected_to_close)
                positions = close_tracked_positions(client, positions, sym_info, cfg, selected_to_close, reason="CLOSE_SELECTED")
                clear_close_commands(control_cmd)
                control_cmd = read_control_command()

            # Refresh broad market mode periodically. RECOVERY is mixed BEAR/BULL mode.
            _regime_cycle += 1
            if _regime_cycle == 1 or _regime_cycle >= 10:
                _regime_cycle = 1
                daily_mkt_regime = calc_market_mode(client, cfg)
                log.info("  [REGIME] market_mode=%s", daily_mkt_regime)

            # Optional: react to operator bias changes.
            # Safe default is no forced close. If soft_exit_opposite_on_bias_change=True,
            # only opposite positions already in profit are market-closed.
            current_bias_side = dominant_bias_side(cfg, daily_mkt_regime)
            if _last_bias_side is None:
                _last_bias_side = current_bias_side
            elif current_bias_side != _last_bias_side:
                log.warning("  [BIAS] dominant side changed: %s -> %s", _last_bias_side, current_bias_side)
                if current_bias_side in ("LONG", "SHORT"):
                    if cfg.get("close_opposite_on_bias_change", False):
                        positions = close_opposite_positions_on_bias_change(
                            client, positions, sym_info, cfg, current_bias_side, soft_only=False
                        )
                    elif cfg.get("soft_exit_opposite_on_bias_change", False):
                        positions = close_opposite_positions_on_bias_change(
                            client, positions, sym_info, cfg, current_bias_side, soft_only=True
                        )
                _last_bias_side = current_bias_side

            # Sync local symbols variable with cfg — picks up hot-reloaded tokens
            symbols = cfg["symbols"]

            # Handle removed tokens — clean up sym_info for removed symbols
            # Open positions on removed tokens are still managed until they close
            if client is not None:
                current = set(symbols)
                for sym in list(sym_info.keys()):
                    if sym not in current:
                        # Token was removed via control panel
                        # Don't close open positions — let them run to TP/SL naturally
                        has_open = any(p.symbol == sym for p in positions)
                        if has_open:
                            log.info(
                                "  [CONFIG] %-10s removed from basket but has "
                                "open position — will manage until close", sym
                            )
                        else:
                            sym_info.pop(sym, None)
                            log.info(
                                "  [CONFIG] %-10s removed from basket — "
                                "no open positions, cleaned up", sym
                            )

            if daily.reset_if_new_day():
                profit_mgr.summary()

            # ── Fetch 15m data for signals ────────────────────────────────────
            # Always fetch BTCUSDT as a market proxy, even when it is NOT in the
            # active trading basket. Without this, ADX(BTC) becomes 0.0 and the
            # global regime falls back to normal when BTCUSDT is removed.
            symbol_data = {}
            market_proxy_symbols = list(dict.fromkeys(list(symbols) + ["BTCUSDT"]))
            for sym in market_proxy_symbols:
                try:
                    df = fetch_ohlcv(client, sym, cfg["interval"], cfg["lookback_candles"])
                    df = add_indicators(df, cfg)
                    symbol_data[sym] = df
                except Exception as e:
                    log.warning("15m fetch failed for %s: %s", sym, e)

            # ── Fetch 1h data for HTF bias ────────────────────────────────────
            htf_data = {}
            for sym in symbols:
                try:
                    htf_data[sym] = fetch_ohlcv(
                        client, sym, cfg["htf_interval"], cfg["htf_candles"]
                    )
                except Exception as e:
                    log.warning("1h fetch failed for %s: %s", sym, e)

            # ── Increment candle_idx only on new real 15m candle ─────────────
            # Placed here AFTER symbol_data is fully populated
            btc_df_tmp = symbol_data.get("BTCUSDT")
            if btc_df_tmp is not None and len(btc_df_tmp) > 0:
                latest_ts = int(btc_df_tmp.index[-1].timestamp())
                if latest_ts != _last_candle_ts:
                    _last_candle_ts = latest_ts
                    candle_idx += 1
            else:
                candle_idx += 1  # fallback if no BTC data

            # ── Compute HTF bias per symbol ───────────────────────────────────
            biases = {sym: get_htf_bias(htf_data.get(sym), cfg) for sym in symbols}
            bias_str = "  ".join(
                f"{s.replace('USDT','')}={b}" for s, b in biases.items()
            )

            # ── Determine global regime (use BTC 15m ADX as market proxy) ────
            btc_df  = symbol_data.get("BTCUSDT")
            regime  = get_regime(btc_df, cfg) if btc_df is not None else "normal"
            sz_pct           = cfg["trade_size_pct"][regime]
            effective_sz_pct = sz_pct  # may be reduced by bear filter per token

            # Safe max_pos — never force-close if user reduces the limit
            # Effective max is the HIGHER of configured limit and current open count
            # This means: reducing from 6→4 won't close existing positions,
            # it just stops new ones from opening until natural closes bring
            # the count below the new limit
            configured_max = cfg["max_positions"][regime]
            effective_max  = max(configured_max, len(positions))
            max_pos        = effective_max
            if len(positions) > configured_max:
                log.info(
                    "  [INFO] max_positions reduced to %d but %d open — "
                    "holding existing, no new entries until count drops to %d",
                    configured_max, len(positions), configured_max
                )

            adx_val = btc_df["adx"].iloc[-1] if btc_df is not None and "adx" in btc_df else 0
            log.info(
                "-- Cycle --  regime=%-6s  ADX(BTC)=%.1f  open_pos=%d/%d  "
                "daily_pnl=%+.4f  wallet=%.2f",
                regime, adx_val, len(positions), max_pos,
                daily.realized_pnl, profit_mgr.effective_bal
            )
            log.info("  1h bias: %s", bias_str)

            # ── Manage open positions ─────────────────────────────────────────
            still_open = []
            for pos in positions:
                if pos.symbol not in symbol_data:
                    # Token was removed from basket but position still open
                    # Keep managing it — fetch price directly and check SL/TP
                    if pos.symbol not in symbols:
                        try:
                            price  = futures_price(client, pos.symbol)
                            reason = pos.should_close(price)
                            if reason:
                                log.info(
                                    "  [MANAGE] %-10s removed token — closing: %s",
                                    pos.symbol, reason
                                )
                                qprec = sym_info.get(pos.symbol, {}).get("qty_prec", 3)
                                order = close_futures_position(
                                    client, pos.symbol, pos.direction,
                                    pos.qty, qprec, cfg["dry_run"]
                                )
                                if order:
                                    cancel_exchange_stop(
                                        client, pos.symbol,
                                        pos.exchange_sl_id, cfg["dry_run"]
                                    )
                                    exit_price = float(order.get("avgPrice") or price)
                                    net = pos.net_pnl_usdt(
                                        exit_price, cfg["fee_pct"],
                                        cfg["leverage"], cfg["funding_rate_estimate"]
                                    )
                                    profit_mgr.process(net)
                                    daily.record(net)
                                    log.info(
                                        "  [CLOSE] %-10s %-5s %s | "
                                        "entry=%.4f exit=%.4f net=%+.4f USDT",
                                        pos.symbol, pos.direction, reason,
                                        pos.entry_price, exit_price, net
                                    )
                                else:
                                    still_open.append(pos)
                            else:
                                still_open.append(pos)
                        except Exception as e:
                            log.warning("  [MANAGE] %s price fetch failed: %s",
                                        pos.symbol, e)
                            still_open.append(pos)
                    else:
                        still_open.append(pos)
                    continue

                price  = futures_price(client, pos.symbol)
                reason = pos.should_close(price)

                # Also close if signal reversed against position
                df     = symbol_data[pos.symbol]
                signal = get_signal(df, cfg, biases.get(pos.symbol, "NEUTRAL"))
                signal_exit = (pos.direction == "LONG"  and signal == "SHORT") or \
                              (pos.direction == "SHORT" and signal == "LONG")

                if reason or signal_exit:
                    close_reason = reason or "SIGNAL_REVERSAL"
                    qprec = sym_info[pos.symbol]["qty_prec"]
                    order = close_futures_position(
                        client, pos.symbol, pos.direction, pos.qty,
                        qprec, cfg["dry_run"]
                    )
                    if order:
                        exit_price = float(order.get("avgPrice") or price)
                        cancel_exchange_stop(
                            client, pos.symbol,
                            pos.exchange_sl_id, cfg["dry_run"]
                        )
                        net = pos.net_pnl_usdt(
                            exit_price, cfg["fee_pct"],
                            cfg["leverage"], cfg["funding_rate_estimate"]
                        )
                        profit_mgr.process(net)
                        daily.record(net)
                        cooldown.record_close(
                            pos.symbol, pos.direction,
                            candle_idx, close_reason, cfg
                        )
                        log.info(
                            "  [CLOSE] %-10s %-5s %s | entry=%.4f exit=%.4f "
                            "pnl=%+.2f%% net=%+.4f USDT",
                            pos.symbol, pos.direction, close_reason,
                            pos.entry_price, exit_price,
                            pos.pnl_pct(exit_price), net
                        )
                        # Successfully closed — do NOT add to still_open
                    else:
                        # Close failed — keep in list, retry next cycle
                        log.warning(
                            "  [RETRY] %-10s %-5s close failed — retrying next cycle",
                            pos.symbol, pos.direction
                        )
                        still_open.append(pos)
                else:
                    trail = f"trail_SL={pos.stop_loss:.4f}" if pos.trailing_on else "fixed_SL"
                    unreal_usdt = pos.net_pnl_usdt(
                        price, cfg["fee_pct"],
                        cfg["leverage"], 0  # no funding for display
                    )
                    log.info(
                        "  [HOLD]  %-10s %-5s %s | price=%.4f pnl=%+.2f%% "
                        "unreal=%+.4f USDT  HWM=%.4f  SL=%.4f",
                        pos.symbol, pos.direction, trail,
                        price, pos.pnl_pct(price),
                        unreal_usdt, pos.high_water, pos.stop_loss
                    )
                    still_open.append(pos)

            positions = still_open

            # ── Open new positions ────────────────────────────────────────────
            target_hit = daily.target_reached(
                profit_mgr.effective_bal, cfg["daily_profit_target_pct"]
            )

            if safe_stop_active and not positions:
                log.warning("  [SAFE STOP] no open positions left — exiting bot loop")
                clear_one_shot_commands(control_cmd)
                write_runtime_status("STOPPED", cfg, {"reason": "safe_stop_complete", "open_positions": 0, "safe_stop": False})
                remove_bot_pid_file()
                break

            if target_hit:
                log.info("  Daily target %.1f%% reached — resting until tomorrow.",
                         cfg["daily_profit_target_pct"])
            elif not new_entries_allowed(cfg, safe_stop_active):
                if safe_stop_active:
                    log.info("  [SAFE STOP] managing %d open position(s); no new entries", len(positions))
                else:
                    log.info("  [SESSION] outside configured trading windows — no new entries")
            else:
                # Fetch REAL available balance with retry — never use stale local
                free_margin = safe_get_balance(client, "USDT", retries=3, delay=1.0)
                if free_margin is None:
                    log.warning(
                        "  Balance unavailable — skipping new positions this cycle"
                    )
                    free_margin = 0.0   # forces the size-check below to skip all
                else:
                    log.info("  Free margin: %.2f USDT", free_margin)

                for sym in symbols:
                    if not symbol_enabled(cfg, sym):
                        log.info("  [SKIP]  %-10s disabled by symbol_overrides", sym)
                        continue
                    sym_cfg = cfg_for_symbol(cfg, sym)
                    # Always scan for logging — even when slots are full
                    # Position limit is checked later, just before placing order
                    if sym not in symbol_data:
                        continue

                    df       = symbol_data[sym]
                    htf_bias = biases.get(sym, "NEUTRAL")
                    signal   = get_signal(df, sym_cfg, htf_bias)
                    price    = futures_price(client, sym)
                    info     = sym_info[sym]

                    # Per-token regime — blended with global BTC regime
                    # Token can move UP one level but not jump from weak to strong
                    # This allows LUNC/SOL to trade in weak BTC market
                    # but prevents over-sizing when BTC is consolidating
                    tok_regime_raw = get_regime(df, sym_cfg) if df is not None and len(df) >= 1 else "normal"
                    regime_order   = {"weak": 0, "normal": 1, "strong": 2}
                    if regime_order[tok_regime_raw] > regime_order[regime]:
                        # Token wants higher regime than global — cap at one step up
                        tok_regime = "normal" if regime == "weak" else regime
                    else:
                        tok_regime = tok_regime_raw
                    sz_pct           = sym_cfg["trade_size_pct"][tok_regime]
                    effective_sz_pct = sz_pct  # may adjust below via bear filter

                    if df is None or len(df) < 2:
                        continue  # skip token if insufficient data

                    required_cols = ["rsi", "adx", "ema_fast", "ema_slow", "ema_trend", "volume", "vol_avg"]
                    missing_cols = [c for c in required_cols if c not in df.columns]
                    if missing_cols:
                        if sym not in run_bot._indicator_warned:
                            log.warning(f"[INDICATOR-WAIT] {sym} not ready yet: {missing_cols}")
                            run_bot._indicator_warned.add(sym)
                        continue

                    run_bot._indicator_warned.discard(sym)
                    rsi_val  = df["rsi"].iloc[-1]
                    adx_val2 = df["adx"].iloc[-1]
                    ef       = df["ema_fast"].iloc[-1]
                    es       = df["ema_slow"].iloc[-1]
                    et       = df["ema_trend"].iloc[-1]
                    vol      = df["volume"].iloc[-1]
                    vol_avg  = df["vol_avg"].iloc[-1]

                                    # ── Stale data detection ─────────────────────────────
                    # On testnet, candles repeat 3-5 times before updating.
                    # Use 6 cycles (3 min) to avoid false positives on testnet.
                    # On live Binance, stale data is extremely rare.
                    stale_threshold = sym_cfg.get("stale_candles", 6)
                    stale_data = False
                    rsi_history = getattr(run_bot, f"_rsi_{sym}", [])
                    rsi_history.append(round(rsi_val, 1))
                    if len(rsi_history) > stale_threshold:
                        rsi_history.pop(0)
                    setattr(run_bot, f"_rsi_{sym}", rsi_history)
                    stale = (len(rsi_history) == stale_threshold
                             and len(set(rsi_history)) == 1)

                    # ── Build reason string ───────────────────────────────────
                    # When signal fired (LONG/SHORT): show WHAT triggered it
                    # When signal is HOLD: show WHY it is blocked
                    reasons = []

                    if signal in ("LONG", "SHORT"):
                        # Signal fired — show entry mode used
                        if stale:
                            reasons.append("STALE_DATA")
                        mom_adx = sym_cfg.get("adx_momentum", 35)
                        mom_min = sym_cfg.get("rsi_momentum_min", 52)
                        mom_max = sym_cfg.get("rsi_momentum_max", 48)
                        if rsi_val < sym_cfg["rsi_oversold"] or rsi_val > sym_cfg["rsi_overbought"]:
                            reasons.append("MEAN_REVERSION")
                        elif adx_val2 >= mom_adx:
                            reasons.append(f"MOMENTUM(ADX={adx_val2:.1f})")
                        else:
                            reasons.append("EMA_CROSS")
                        reason_str = "|".join(reasons) if reasons else "OK"
                    else:
                        # Signal is HOLD — show every blocking filter
                        if stale:
                            reasons.append("STALE_DATA")
                        if adx_val2 < sym_cfg["adx_min_entry"]:
                            reasons.append(f"ADX={adx_val2:.1f}<{cfg['adx_min_entry']}")
                        if sym_cfg["volume_factor"] > 0 and not (vol > vol_avg * sym_cfg["volume_factor"]):
                            reasons.append("VOL_LOW")
                        if htf_bias == "NEUTRAL":
                            if adx_val2 >= sym_cfg.get("adx_momentum", 35):
                                reasons.append(f"1h=NEUTRAL(ADX={adx_val2:.1f} allows momentum)")
                            else:
                                reasons.append("1h=NEUTRAL")
                        elif htf_bias == "BULL" and price < et:
                            reasons.append("price<EMA200(need LONG)")
                        elif htf_bias == "BEAR" and price > et:
                            reasons.append("price>EMA200(need SHORT)")
                        if not stale and adx_val2 >= sym_cfg["adx_min_entry"]:
                            mom_min = sym_cfg.get("rsi_momentum_min", 52)
                            mom_adx = sym_cfg.get("adx_momentum", 35)
                            mom_max = sym_cfg.get("rsi_momentum_max", 48)
                            if htf_bias == "BULL":
                                if rsi_val > mom_min and adx_val2 < mom_adx:
                                    reasons.append(f"RSI={rsi_val:.1f} need ADX>{mom_adx} for momentum")
                                elif rsi_val >= sym_cfg["rsi_oversold"]:
                                    reasons.append(f"RSI={rsi_val:.1f} need<{cfg['rsi_oversold']} or >{mom_min}+ADX>{mom_adx}")
                            elif htf_bias == "BEAR":
                                if rsi_val < mom_max and adx_val2 < mom_adx:
                                    reasons.append(f"RSI={rsi_val:.1f} need ADX>{mom_adx} for momentum")
                                elif rsi_val <= sym_cfg["rsi_overbought"]:
                                    reasons.append(f"RSI={rsi_val:.1f} need>{cfg['rsi_overbought']} or <{mom_max}+ADX>{mom_adx}")
                        reason_str = "|".join(reasons) if reasons else "OK"

                    log.info(
                        "  [SCAN]  %-10s signal=%-5s bias=%-7s "
                        "rsi=%.1f adx=%.1f [%s] vol_ok=%s  reason=%s",
                        sym, signal, htf_bias,
                        rsi_val, adx_val2, tok_regime,
                        "Y" if vol > vol_avg * sym_cfg["volume_factor"] else "N",
                        reason_str,
                    )

                    if signal not in ("LONG", "SHORT"):
                        continue

                    # HTF bias gate — 15m signal must align with 1h trend
                    if htf_bias == "NEUTRAL":
                        log.info("  [SKIP]  %-10s 1h bias NEUTRAL", sym)
                        continue
                    if htf_bias == "BULL" and signal == "SHORT":
                        log.info("  [SKIP]  %-10s 1h BULL but 15m SHORT", sym)
                        continue

                    # Market bias gate / sizing.
                    # AUTO uses BTC regime (BEAR/RECOVERY/BULL). MANUAL uses the dashboard
                    # slider: 0=BULL 100%, 50=MIXED, 100=BEAR 100%.
                    bias_ok, bias_factor, bias_label = market_gate_and_size(signal, daily_mkt_regime, sym_cfg)
                    if not bias_ok:
                        log.info("  [SKIP]  %-10s %s", sym, bias_label)
                        continue
                    if abs(bias_factor - 1.0) > 1e-9:
                        effective_sz_pct *= bias_factor
                        log.info("  [BIAS]  %-10s %s size x%.2f", sym, bias_label, bias_factor)

                    if htf_bias == "BEAR" and signal == "LONG":
                        log.info("  [SKIP]  %-10s 1h BEAR but 15m LONG", sym)
                        continue

                    # ── VWAP filter — align with institutional flow ───────────
                    if cfg.get("vwap_filter_enabled", True) and "vwap" in df.columns:
                        vwap_val  = float(df["vwap"].iloc[-1])
                        max_dev   = cfg.get("vwap_max_deviation", 0.02)
                        deviation = (price - vwap_val) / vwap_val if vwap_val > 0 else 0
                        if signal == "LONG" and deviation > max_dev:
                            log.info("  [VWAP]   %-10s LONG skip — %.2f%% above VWAP", sym, deviation*100)
                            continue
                        elif signal == "SHORT" and deviation < -max_dev:
                            log.info("  [VWAP]   %-10s SHORT skip — %.2f%% below VWAP", sym, deviation*100)
                            continue
                        elif signal == "LONG" and deviation > max_dev * 0.5:
                            effective_sz_pct *= 0.75
                            log.info("  [VWAP]   %-10s LONG 75%% size — %.2f%% above VWAP", sym, deviation*100)
                        elif signal == "SHORT" and deviation < -(max_dev * 0.5):
                            effective_sz_pct *= 0.75
                            log.info("  [VWAP]   %-10s SHORT 75%% size — %.2f%% below VWAP", sym, deviation*100)

                    # Trading windows are checked once before opening entries.
                    # Existing positions are always managed until TP/SL/trailing close.

                    # ── Funding rate filter ──────────────────────────────────
                    if cfg.get("funding_filter_enabled", True):
                        fr           = fetch_funding_rate(client, sym)
                        fr_long_max  = cfg.get("funding_long_max",  0.0005)
                        fr_short_max = cfg.get("funding_short_max", 0.0005)
                        fr_reduce    = cfg.get("funding_size_reduce", 0.5)
                        if signal == "LONG" and fr > fr_long_max:
                            log.info(
                                "  [FUNDING] %-10s LONG skip — longs overcrowded "
                                "funding=%+.4f%%", sym, fr*100)
                            continue
                        elif signal == "SHORT" and fr < -fr_short_max:
                            log.info(
                                "  [FUNDING] %-10s SHORT skip — shorts overcrowded "
                                "funding=%+.4f%%", sym, fr*100)
                            continue
                        elif signal == "LONG" and fr > fr_long_max * 0.5:
                            effective_sz_pct = effective_sz_pct * fr_reduce
                            log.info(
                                "  [FUNDING] %-10s LONG size reduced — "
                                "elevated funding=%+.4f%%", sym, fr*100)
                        elif signal == "SHORT" and fr < -(fr_short_max * 0.5):
                            effective_sz_pct = effective_sz_pct * fr_reduce
                            log.info(
                                "  [FUNDING] %-10s SHORT size reduced — "
                                "elevated funding=%+.4f%%", sym, fr*100)

                    # Max positions reached — log skip and move to next symbol
                    if len(positions) >= max_pos:
                        log.info(
                            "  [SKIP]  %-10s slots full (%d/%d)",
                            sym, len(positions), max_pos
                        )
                        continue

                    # Don't open a duplicate direction for same symbol
                    already = any(
                        p.symbol == sym and p.direction == signal
                        for p in positions
                    )
                    if already:
                        continue

                    # Cooldown — wait N candles after last close on this symbol
                    if not cooldown.is_ready(sym, signal, candle_idx,
                                             cfg["cooldown_candles"], cfg):
                        continue

                    # ── Upgrade 3: Daily loss limit check ────────────────
                    _bal = profit_mgr.effective_bal
                    if cfg.get("daily_loss_enabled", True):
                        loss_limit = _bal * cfg.get("daily_loss_limit_pct", 0.03)
                        if daily.realized_pnl < -loss_limit:
                            log.warning(
                                "  [SAFETY] Daily loss limit reached: "
                                "%.2f USDT (limit=%.2f) — no new trades today",
                                daily.realized_pnl, -loss_limit
                            )
                            break  # stop scanning for this cycle

                    # ── Upgrade 2: Global exposure cap ───────────────────────
                    total_margin_used = sum(
                        p.qty * p.entry_price / cfg["leverage"]
                        for p in positions
                    )
                    max_exposure = _bal * cfg.get("max_portfolio_exposure", 0.40)
                    bal_for_log = _bal if _bal > 0 else profit_mgr.effective_bal or 1.0
                    if total_margin_used >= max_exposure:
                        log.info(
                            "  [SAFETY] Portfolio exposure %.1f%% >= limit %.1f%% — skip",
                            total_margin_used / bal_for_log * 100,
                            cfg.get("max_portfolio_exposure", 0.40) * 100
                        )
                        continue

                    # Correlated positions check
                    n_longs  = sum(1 for p in positions if p.direction == "LONG")
                    n_shorts = sum(1 for p in positions if p.direction == "SHORT")
                    if signal == "LONG" and n_longs >= cfg.get("max_correlated_longs", 3):
                        log.info("  [SAFETY] Max correlated longs (%d) reached — skip", n_longs)
                        continue
                    if signal == "SHORT" and n_shorts >= cfg.get("max_correlated_shorts", 3):
                        log.info("  [SAFETY] Max correlated shorts (%d) reached — skip", n_shorts)
                        continue

                    # ── Upgrade 1: Kelly-lite sizing ──────────────────────────
                    # Calculate ATR SL first so we can size by risk
                    atr_val_pre = df["atr"].iloc[-1]                         if "atr" in df.columns and len(df) > 0 else None
                    if atr_val_pre and atr_val_pre > 0:
                        sl_pre, _ = calc_atr_sl_tp(price, signal, atr_val_pre, sym_cfg)
                    else:
                        sl_pct = sym_cfg["stop_loss_pct"]
                        sl_pre = price*(1-sl_pct) if signal=="LONG" else price*(1+sl_pct)

                    stop_dist = abs(price - sl_pre)

                    if sym_cfg.get("use_risk_sizing", True) and stop_dist > 0:
                        # Kelly-lite: size so that hitting SL = fixed dollar loss
                        # qty = risk_usdt / stop_dist
                        # But cap at normal % sizing to prevent oversizing
                        risk_usdt     = _bal * sym_cfg.get("target_risk_pct", 0.01)
                        risk_usdt     = max(sym_cfg.get("min_risk_usdt", 2.0),
                                           min(sym_cfg.get("max_risk_usdt", 50.0), risk_usdt))
                        qty_by_risk   = risk_usdt / stop_dist
                        notional_risk = qty_by_risk * price
                        margin_risk   = notional_risk / sym_cfg["leverage"]
                        # Cap: Kelly margin must not exceed normal % sizing
                        margin_normal = free_margin * effective_sz_pct
                        usdt_margin   = min(margin_risk, margin_normal)
                        log.info(
                            "  [KELLY]  %-10s risk=$%.2f  stop=%.4f  "
                            "margin_kelly=$%.2f  margin_cap=$%.2f  using=$%.2f",
                            sym, risk_usdt, stop_dist,
                            margin_risk, margin_normal, usdt_margin
                        )
                    else:
                        # Fallback: % of wallet sizing
                        usdt_margin = free_margin * effective_sz_pct

                    qty_raw     = (usdt_margin * sym_cfg["leverage"]) / price
                    qty         = floor_qty(qty_raw, info["step"])

                    # Format qty with exchange-exact precision (no float artifacts)
                    qty_str = format_qty(qty, info["qty_prec"])
                    qty     = float(qty_str)

                    if qty < info["min_qty"]:
                        log.warning(
                            "  %-10s qty %s below min %s — skip",
                            sym, qty_str, info["min_qty"]
                        )
                        continue

                    # FIX 5: Add buffer above min_notional to avoid edge-case
                    # rejections when price drops slightly between calc and order
                    notional        = qty * price
                    notional_buffer = info["min_notional"] + sym_cfg["notional_buffer_usdt"]
                    if notional < notional_buffer:
                        log.warning(
                            "  %-10s notional $%.2f below buffered min $%.2f — skip",
                            sym, notional, notional_buffer
                        )
                        continue

                    # Free margin check with safety buffer
                    required_margin = notional / sym_cfg["leverage"]
                    if required_margin > free_margin * 0.95:
                        log.warning(
                            "  %-10s needs %.2f USDT, only %.2f available — skip",
                            sym, required_margin, free_margin
                        )
                        continue

                    # Deduct so next symbol in same loop doesn't double-spend
                    free_margin -= required_margin

                    order_side = "BUY" if signal == "LONG" else "SELL"
                    order = place_futures_order(
                        client, sym, order_side, qty,
                        info["qty_prec"], cfg["dry_run"]
                    )
                    if order:
                        fill_price = float(order.get("avgPrice") or price)
                        pos_counter += 1
                        # ATR-based dynamic SL/TP
                        atr_val = df["atr"].iloc[-1] \
                            if "atr" in df.columns and len(df) > 0 else None
                        atr_sl, atr_tp = 0.0, 0.0
                        if atr_val and atr_val > 0:
                            atr_sl, atr_tp = calc_atr_sl_tp(
                                fill_price, signal, atr_val, sym_cfg
                            )
                            log.info(
                                "  [ATR-SL] %-10s ATR=%.5f -> SL=%.2f%%",
                                sym, atr_val,
                                abs(fill_price - atr_sl) / fill_price * 100
                            )
                        if cfg.get("telegram_on_open", True):
                            _mode = "TESTNET" if cfg.get("testnet") else "LIVE"
                            _sl_p = round(abs(fill_price - atr_sl) / fill_price * 100, 2)
                            tg_send(cfg,
                                "<b>APEX OPEN</b> [" + _mode + "]" + chr(10)
                                + sym + " " + signal
                                + " @ $" + str(round(fill_price, 4)) + chr(10)
                                + "SL: $" + str(round(atr_sl, 4))
                                + " (" + str(_sl_p) + "%)"
                                + "  TP: $" + str(round(atr_tp, 4))
                            )
                        new_pos = Position(
                            symbol=sym, direction=signal, qty=qty,
                            entry_price=fill_price, cfg=sym_cfg,
                            label=f"P{pos_counter}",
                            atr_sl_price=atr_sl,
                            atr_tp_price=atr_tp,
                        )
                        # Place exchange-side stop immediately after open
                        sl_id = place_exchange_stop(
                            client, sym, signal, qty,
                            new_pos.stop_loss,
                            info["qty_prec"], info["price_prec"],
                            cfg["dry_run"]
                        )
                        new_pos.exchange_sl_id = sl_id
                        positions.append(new_pos)

        except BinanceAPIException as e:
            log.error("Binance API error: %s", e)
            if cfg.get("telegram_on_error", True):
                tg_send(cfg, chr(9888) + " <b>APEX ERROR</b>" + chr(10) + str(e)[:200])
        except KeyboardInterrupt:
            write_runtime_status("STOPPED", cfg, {"reason": "keyboard_interrupt", "open_positions": len(positions)})
            remove_bot_pid_file()
            log.info("Bot stopped by user.")
            profit_mgr.summary()
            log.info("Open positions at shutdown: %d", len(positions))
            for p in positions:
                log.info("  %s %s qty=%.4f entry=%.4f", p.symbol, p.direction, p.qty, p.entry_price)
            break
        except Exception as e:
            write_runtime_status("ERROR", cfg, {"error": str(e), "open_positions": len(positions)})
            log.exception("Unexpected error: %s", e)

        time.sleep(cfg["poll_interval_sec"])


# ==============================================================================
#  ENTRY POINT
# ==============================================================================
if __name__ == "__main__":
    run_bot()


# ==============================================================================
#  .env  template  (save as  .env  in the same directory as this script)
# ==============================================================================
#
#   BINANCE_API_KEY=your_futures_api_key_here
#   BINANCE_API_SECRET=your_futures_api_secret_here
#
#   Futures Testnet : https://testnet.binancefuture.com
#   Live keys       : Binance → Profile → API Management
#                     Enable "Enable Futures" when creating the key
#
# ==============================================================================
#
#  QUICK START
#  ───────────
#  1.  pip install python-binance pandas ta python-dotenv
#  2.  Create .env with your testnet keys (see above)
#  3.  python rune_btc_sol_futures_bot.py
#  4.  Watch futures_bot.log — verify signals, P&L, regime detection
#  5.  When confident: set testnet=False in CONFIG
#
#  SWITCHING PROFIT MODE
#  ─────────────────────
#  "profit_mode": "compound"  →  reinvest everything, balance grows fastest
#  "profit_mode": "hybrid"    →  reinvest reinvest_ratio (default 50%)
#  "profit_mode": "withdraw"  →  keep capital fixed, take all daily profit
#
#  ADDING MORE TOKENS
#  ──────────────────
#  Just append to the symbols list:
#  "symbols": ["RUNEUSDT", "BTCUSDT", "SOLUSDT", "LINKUSDT", "DOGEUSDT"]
#  No other changes needed.
#
# ==============================================================================

# NOTE: apex_order_guard imported; automatic insertion point not found.


# ─────────────────────────────────────────────────────────────
# PATCH: Telegram portfolio heartbeat / bot health
# Sends periodic summary to Telegram without depending on dashboard/server.
# ─────────────────────────────────────────────────────────────
import time as _apex_time

_APEX_LAST_PORTFOLIO_TELEGRAM = 0.0

def _apex_cfg_get(cfg, key, default=None):
    try:
        if isinstance(cfg, dict):
            return cfg.get(key, default)
    except Exception:
        pass
    return default

def _apex_fmt_usd(x):
    try:
        return f"${float(x):,.2f}"
    except Exception:
        return "$0.00"

def _apex_collect_portfolio_snapshot(client=None, cfg=None, state=None):
    snap = {
        "wallet": None,
        "initial": _apex_cfg_get(cfg, "initial_balance", None),
        "daily_realized": None,
        "unrealized": 0.0,
        "total_if_closed": None,
        "open_positions": [],
        "bot_status": "RUNNING",
        "regime": None,
        "adx": None,
        "note": ""
    }

    try:
        if isinstance(state, dict):
            for k in ("wallet", "balance", "equity_current"):
                if k in state and state[k] is not None:
                    snap["wallet"] = float(state[k])
                    break
            for k in ("daily_pnl", "daily_realized", "realized_today"):
                if k in state and state[k] is not None:
                    snap["daily_realized"] = float(state[k])
                    break
            for k in ("unrealized", "unrealized_pnl", "open_pnl"):
                if k in state and state[k] is not None:
                    snap["unrealized"] = float(state[k])
                    break
            snap["regime"] = state.get("regime") or state.get("market_mode")
            snap["adx"] = state.get("btc_adx") or state.get("adx")
            if isinstance(state.get("positions"), list):
                snap["open_positions"] = state.get("positions")
    except Exception as e:
        snap["note"] += f" state_read_error={e}"

    try:
        if client is not None and hasattr(client, "futures_account"):
            acct = client.futures_account()
            if acct:
                if snap["wallet"] is None:
                    for k in ("totalWalletBalance", "totalMarginBalance"):
                        if k in acct:
                            snap["wallet"] = float(acct[k])
                            break
                upnl = 0.0
                positions = []
                for pos in acct.get("positions", []):
                    amt = float(pos.get("positionAmt", 0) or 0)
                    if abs(amt) > 0:
                        sym = pos.get("symbol", "")
                        entry = float(pos.get("entryPrice", 0) or 0)
                        mark = float(pos.get("markPrice", 0) or 0)
                        pnl = float(pos.get("unrealizedProfit", 0) or 0)
                        upnl += pnl
                        side = "LONG" if amt > 0 else "SHORT"
                        positions.append({
                            "symbol": sym, "side": side, "qty": abs(amt),
                            "entry": entry, "mark": mark, "unrealized": pnl
                        })
                snap["unrealized"] = upnl
                snap["open_positions"] = positions
    except Exception as e:
        snap["note"] += f" binance_snapshot_error={e}"

    if snap["daily_realized"] is not None:
        snap["total_if_closed"] = float(snap["daily_realized"]) + float(snap["unrealized"] or 0.0)
    elif snap["wallet"] is not None and snap["initial"] is not None:
        snap["total_if_closed"] = float(snap["wallet"]) - float(snap["initial"])

    return snap

def _apex_send_telegram_text(cfg, text):
    try:
        if not _apex_cfg_get(cfg, "telegram_enabled", False):
            return False
        token = _apex_cfg_get(cfg, "telegram_token", "")
        chat_id = _apex_cfg_get(cfg, "telegram_chat_id", "")
        if not token or not chat_id:
            return False
        import requests
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        r = requests.post(url, json={"chat_id": chat_id, "text": text}, timeout=10)
        return bool(r.ok)
    except Exception as e:
        try:
            log(f"[TELEGRAM] heartbeat failed: {e}")
        except Exception:
            pass
        return False

def apex_maybe_send_portfolio_heartbeat(client=None, cfg=None, state=None):
    global _APEX_LAST_PORTFOLIO_TELEGRAM
    try:
        if cfg is None:
            cfg = globals().get("cfg") or globals().get("CONFIG") or {}
        hrs = float(_apex_cfg_get(cfg, "telegram_portfolio_heartbeat_hrs", _apex_cfg_get(cfg, "telegram_heartbeat_hrs", 1)) or 1)
        if hrs <= 0:
            return
        now = _apex_time.time()
        if _APEX_LAST_PORTFOLIO_TELEGRAM and (now - _APEX_LAST_PORTFOLIO_TELEGRAM) < hrs * 3600:
            return

        snap = _apex_collect_portfolio_snapshot(client=client, cfg=cfg, state=state)
        positions = snap.get("open_positions") or []
        lines = []
        lines.append("🤖 APEX hourly portfolio report")
        lines.append(f"Status: {snap.get('bot_status','RUNNING')}")
        if snap.get("regime") is not None:
            lines.append(f"Regime: {snap.get('regime')}  ADX: {snap.get('adx')}")
        if snap.get("wallet") is not None:
            lines.append(f"Wallet: {_apex_fmt_usd(snap.get('wallet'))}")
        if snap.get("daily_realized") is not None:
            lines.append(f"Today realized: {_apex_fmt_usd(snap.get('daily_realized'))}")
        lines.append(f"Open PnL now: {_apex_fmt_usd(snap.get('unrealized') or 0)}")
        if snap.get("total_if_closed") is not None:
            lines.append(f"Today if closed now: {_apex_fmt_usd(snap.get('total_if_closed'))}")
        lines.append(f"Open positions: {len(positions)}")
        for pp in positions[:8]:
            try:
                lines.append(f"• {pp.get('symbol')} {pp.get('side')} PnL={_apex_fmt_usd(pp.get('unrealized', 0))} entry={pp.get('entry')} mark={pp.get('mark')}")
            except Exception:
                pass
        if len(positions) > 8:
            lines.append(f"... +{len(positions)-8} more")
        if snap.get("note"):
            lines.append(f"Note: {snap.get('note')[:180]}")

        if _apex_send_telegram_text(cfg, "\n".join(lines)):
            _APEX_LAST_PORTFOLIO_TELEGRAM = now
            try:
                log("[TELEGRAM] portfolio heartbeat sent")
            except Exception:
                pass
    except Exception as e:
        try:
            log(f"[TELEGRAM] heartbeat wrapper error: {e}")
        except Exception:
            pass

# NOTE: call apex_maybe_send_portfolio_heartbeat(client=client, cfg=cfg, state=state) once per bot cycle.



# PATCH: security masking + stale reset + VWAP safety

def apex_mask_secret_value(key, value):
    try:
        k = str(key).lower()
        v = "" if value is None else str(value)
        if any(w in k for w in ("token", "secret", "api_key", "apikey", "chat_id", "password", "key")):
            if len(v) <= 8:
                return "***"
            return v[:4] + "..." + v[-4:]
        return value
    except Exception:
        return "***"

def apex_is_stale_candle(ts, stale_candles=6, interval_seconds=900):
    try:
        import time
        import datetime as _dt
        if ts is None:
            return True
        if hasattr(ts, "timestamp"):
            t = float(ts.timestamp())
        elif isinstance(ts, (int, float)):
            t = float(ts)
            if t > 10000000000:
                t = t / 1000.0
        else:
            raw = str(ts).strip().replace("Z", "+00:00")
            try:
                t = _dt.datetime.fromisoformat(raw).timestamp()
            except Exception:
                return False
        age = time.time() - t
        if age < 0:
            return False
        return age > max(2, int(stale_candles)) * int(interval_seconds)
    except Exception:
        return False

def apex_vwap_action(price, vwap, side="LONG", skip_pct=0.015, reduce_pct=0.008):
    try:
        p = float(price)
        v = float(vwap)
        if v <= 0:
            return "OK", 0.0
        if str(side).upper() == "SHORT":
            dev = (v - p) / v
        else:
            dev = (p - v) / v
        if dev > float(skip_pct):
            return "SKIP", dev
        if dev > float(reduce_pct):
            return "REDUCE", dev
        return "OK", dev
    except Exception:
        return "OK", 0.0
