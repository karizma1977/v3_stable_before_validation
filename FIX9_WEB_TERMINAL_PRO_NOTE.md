# FIX9 Web Terminal Pro

This build moves APEX closer to the final browser-based trading terminal architecture.

## Main changes
- Replaced the first web terminal page with a richer professional terminal UI.
- Added full tab structure: General, Tokens, Strategy, Risk, Positions, Analytics, Backtest, Logs, System.
- General tab now has the premium card/slider design direction.
- Positions tab is Binance-style with per-token partial closes and grouped close actions.
- Logs tab has selectable BOT/SERVER/SYSTEM/BACKTEST log views.
- Web UI is now the main operator interface; Tkinter remains only as fallback.
- Default server port remains 5050.

## Run
Build as usual, start the EXE, then open:

http://127.0.0.1:5050/terminal
