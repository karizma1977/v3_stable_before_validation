# FIX18 HARD UI REPAIR

This build replaces the broken web terminal JavaScript with a clean, validated runtime.

Fixes:
- Removed broken compressed/truncated JavaScript that caused `Uncaught SyntaxError`.
- Rebuilt `apex_web_terminal.html` with clean event listeners.
- Restored working tabs and buttons.
- Restored Start / Stop / Safe Stop calls.
- Restored token manager with searchable Binance symbol menu.
- Restored positions, logs, system, analytics and backtest panels.
- JS syntax validated with `node --check` before packaging.

Open: http://127.0.0.1:5050/terminal
Console should show: `APEX Web Terminal FIX18 loaded`
