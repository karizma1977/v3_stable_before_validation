# APEX v3 cleanup notes

This cleaned package focuses on multi-bot isolation and monitor-only dashboard stability.

## Changed

- Added `runtime_paths.py` as the central folder-local path helper.
- Updated `bot_server.py` to use the bot folder as its base directory instead of relying on the current working directory.
- Replaced `bot_control.html` and `bot_control_panel.html` with a new read-only dashboard copied from `dashboard_monitor.html`.
- Dashboard now uses `location.origin`, so it follows the configured server port automatically.
- Updated the server home route to prefer `dashboard_monitor.html`.
- Updated `apex_position_manager_v3.py` to read `server_port` from `config_override.json` instead of hardcoding `5010`.
- Updated `APEX_v3.spec` so ONEDIR builds include runtime files, server, engine, dashboard, helper module, and config example.
- Reset one-shot runtime flags in packaged config files:
  - `safe_stop_requested`
  - `safe_stop`
  - `safe_stop_active`
  - `close_all_now`
  - `emergency_close_all`
  - `shutdown_after_flat`
  - `close_selected_now`
  - `stop_bot_only`
- Removed packaged Telegram/API secret values from config fields if present.

## Multi-bot rule

Each independent bot must live in its own folder and use its own port:

```text
APEX_BOT_A/config_override.json -> "server_port": 5010
APEX_BOT_B/config_override.json -> "server_port": 5011
```

Do not run two bot folders on the same `server_port`.

## Build rule

Use ONEDIR, not onefile:

```bat
pyinstaller --clean --noconfirm APEX_v3.spec
```

The old `APEX_v3.exe` from the uploaded ZIP was intentionally not treated as current. Rebuild after this cleanup.

## Validation performed

The following files compile successfully with `python -m py_compile`:

- `apex_control_center_v3.py`
- `bot_server.py`
- `apex_trading_engine_v8.py`
- `apex_backtester_manager_v3.py`
- `backtester.py`
- `apex_position_manager_v3.py`
- `apex_order_guard.py`
- `runtime_paths.py`

## Launcher / EXE build update

- `build_apex_v3_onedir.bat` is now the recommended builder.
- It validates Python files before building.
- It builds from `APEX_v3.spec` instead of relying on ad-hoc PyInstaller copy commands.
- It creates local runtime folders inside `dist/APEX_v3`:
  - `logs`
  - `process_logs`
  - `backtest_results`
  - `runtime`
  - `state`
  - `data`
  - `config_backups`
  - `archived_logs`
- `build_apex_v3_exe.bat` is now only a compatibility wrapper that calls the ONEDIR builder.
- Avoid PyInstaller `--onefile`; APEX needs runtime files next to the executable.

## Control Center organization update

The Runtime tab is now separated into clear sections:

1. Server / Dashboard
2. Bot Process
3. Position / Safety Commands

Dangerous actions are separated and labeled:

- Safe Stop — no new entries
- Shutdown After Flat
- Close All Positions Now
- Emergency Close All + Stop Bot
- Clear stop/close flags

Hover tooltips were added/expanded for the main runtime controls so it is clear whether a button stops only the local process or requests Binance position closure through the bot.
