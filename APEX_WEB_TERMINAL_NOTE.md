# APEX Web Terminal

This package adds a browser-based APEX Web Terminal.

Open after starting the server:

```text
http://127.0.0.1:YOUR_PORT/terminal
```

The server root `/` now prefers `apex_web_terminal.html`, so the normal dashboard URL should open the Web Terminal first.

What is included:

- General tab with instance name, server port, Auto / Auto+Manual / Manual, Compound / Hybrid / Withdraw, sliders, soft-exit controls.
- Positions tab with Binance-style position table and per-token close 25/50/75/100.
- Dashboard tab for key live metrics and scanner rows.
- Backtest tab with result cards.
- Logs tab for local runtime logs.
- Web endpoints to start/stop the bot process from the web terminal.

Keep the old Tkinter Control Center as fallback until the Web Terminal is fully tested.
