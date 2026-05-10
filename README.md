# APEX Trading Engine v3

Portable trading bot package.

## Main rule

Control Center = all settings and controls.  
Dashboard = monitor-only.

## First setup

```bat
pip install -r requirements.txt
copy config_override.example.json config_override.json
```

Edit `config_override.json` and add your own Binance/Telegram credentials locally. Do not commit secrets.

## Start

```bat
run_apex_control_center_v3_silent.bat
```

Then inside Control Center:

1. Start SERVER
2. Start BOT
3. Open Dashboard

## Server port

Each bot folder must use a different port:

```json
"server_port": 5010
```

Example second bot:

```json
"server_port": 5011
```

Dashboard:

```text
http://127.0.0.1:5010/
```

## Build EXE

```bat
build_apex_v3_exe.bat
```

Recommended production style is a portable folder:

```text
APEX_v3.exe
apex_trading_engine_v8.py
bot_server.py
bot_control_panel.html
config_override.json
```

A true single-file EXE is possible, but less reliable for a multi-process bot/server/dashboard system.
