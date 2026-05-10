# FIX13 — Web Process Manager

This build keeps the FIX12 Token Manager work and adds reliable Web Terminal START/STOP process tracking.

## Added
- Web STOP now discovers the running `apex_trading_engine_v8.py` process even if the PID file is missing.
- Repairs stale or missing `runtime/apex_bot.pid` when an engine is already running.
- Prevents duplicate engine starts per bot folder.
- `/terminal/control/process_state` diagnostic endpoint.
- `/status` now reports actual engine process truth:
  - `bot_pid`
  - `bot_pid_running`
  - `engine_pids`
- STOP behavior is now explicit:
  - Stops trading engine only.
  - Keeps server/Web Terminal running.
  - Does not close Binance positions.

## Important
Use STOP for bot engine only. Use position controls / emergency close for exchange positions.
