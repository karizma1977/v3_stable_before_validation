# apex_order_guard.py
# Protective Binance order cleanup / dedupe helpers for APEX.
# Safe target: reduceOnly STOP/TP/trailing orders only.

from __future__ import annotations

import time

PROTECTIVE_TYPES = {
    "STOP", "STOP_MARKET", "TAKE_PROFIT", "TAKE_PROFIT_MARKET",
    "TRAILING_STOP_MARKET"
}


def _as_float(x, default=0.0):
    try:
        return float(x)
    except Exception:
        return default


def _order_ts(o):
    return int(o.get("updateTime") or o.get("time") or 0)


def _is_reduce_only(o):
    v = o.get("reduceOnly")
    return v is True or str(v).lower() == "true"


def _is_protective(o):
    return str(o.get("type", "")).upper() in PROTECTIVE_TYPES and _is_reduce_only(o)


def get_open_orders_safe(client, symbol=None):
    try:
        if symbol:
            return client.futures_get_open_orders(symbol=symbol) or []
        return client.futures_get_open_orders() or []
    except Exception:
        return []


def get_live_position_symbols(client):
    out = set()
    try:
        for p in client.futures_position_information() or []:
            amt = _as_float(p.get("positionAmt"))
            if abs(amt) > 0:
                out.add(str(p.get("symbol", "")).upper())
    except Exception:
        pass
    return out


def cancel_order_safe(client, symbol, order_id, log=None, reason=""):
    try:
        client.futures_cancel_order(symbol=symbol, orderId=order_id)
        if log:
            log(f"[ORDER CLEAN] {symbol:<10} cancelled order {order_id} {reason}".rstrip())
        return True
    except Exception as e:
        if log:
            log(f"[ORDER CLEAN] {symbol:<10} cancel failed order {order_id}: {e}")
        return False


def cleanup_protective_orders(client, log=None, symbols=None):
    """
    Conservative cleanup:
      - if a symbol has no live position, cancel all reduceOnly protective orders for that symbol
      - if a symbol has live position, keep newest protective order per type+side and cancel older duplicates
    Returns summary dict for dashboard/server.
    """
    live_symbols = get_live_position_symbols(client)
    orders = []
    if symbols:
        for s in symbols:
            orders.extend(get_open_orders_safe(client, s))
    else:
        orders = get_open_orders_safe(client)

    protective = [o for o in orders if _is_protective(o)]
    by_symbol = {}
    cancelled = 0

    for o in protective:
        sym = str(o.get("symbol", "")).upper()
        by_symbol.setdefault(sym, []).append(o)

    for sym, arr in by_symbol.items():
        # stale symbol: no live position -> cancel all protective reduceOnly orders
        if sym not in live_symbols:
            for o in arr:
                if cancel_order_safe(client, sym, o.get("orderId"), log, "stale/no live position"):
                    cancelled += 1
            continue

        # dedupe live symbols: keep newest per (type, side, positionSide)
        groups = {}
        for o in arr:
            key = (
                str(o.get("type", "")).upper(),
                str(o.get("side", "")).upper(),
                str(o.get("positionSide", "BOTH")).upper(),
            )
            groups.setdefault(key, []).append(o)
        for key, group in groups.items():
            if len(group) <= 1:
                continue
            group.sort(key=_order_ts, reverse=True)
            keep = group[0]
            for old in group[1:]:
                if cancel_order_safe(client, sym, old.get("orderId"), log, f"duplicate; kept {keep.get('orderId')}"):
                    cancelled += 1

    summary = {
        "live_symbols": sorted(live_symbols),
        "protective_order_count": len(protective),
        "protective_by_symbol": {k: len(v) for k, v in sorted(by_symbol.items())},
        "cancelled": cancelled,
        "ts": int(time.time()),
    }
    return summary


def calc_tp_sl_usd_for_position(pos, tp_price=None, sl_price=None):
    """Return approx TP/SL PnL dollars for dashboard. Long/short aware."""
    entry = _as_float(pos.get("entryPrice") or pos.get("entry") or pos.get("entry_price"))
    qty = abs(_as_float(pos.get("positionAmt") or pos.get("qty") or pos.get("amount")))
    side = (pos.get("side") or ("LONG" if _as_float(pos.get("positionAmt")) > 0 else "SHORT")).upper()
    out = {}
    if entry > 0 and qty > 0 and tp_price:
        tp = _as_float(tp_price)
        out["tp_usd"] = (tp - entry) * qty if side == "LONG" else (entry - tp) * qty
    if entry > 0 and qty > 0 and sl_price:
        sl = _as_float(sl_price)
        out["sl_usd"] = (sl - entry) * qty if side == "LONG" else (entry - sl) * qty
    return out
