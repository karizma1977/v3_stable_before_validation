# APEX v3 FIX8 Web UI

This build changes the main workflow:

1. Run `APEX_v3.exe`.
2. It starts only `bot_server.py`.
3. It opens `http://127.0.0.1:5050/terminal`.
4. Use the Web Terminal for General, Tokens, Strategy, Risk, Positions, Analytics, Backtest, Logs, and System.

Tkinter remains in the folder as fallback, but it is no longer the main interface.
