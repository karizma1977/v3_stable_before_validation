# FIX21 Release Help and Positions Sync

Changes:
- Added /help and /move_pc documentation pages.
- Added GitHub release checklist.
- Group close now accepts: winners, losers, longs, shorts, all.
- Positions endpoint now merges bot-tracked positions with live Binance exchange positions.
- Exchange positions outside this bot basket are shown with EXCHANGE badge instead of being hidden.
- UI label updated to FIX21.

Important:
- STOP stops bot only; it does not close positions.
- CLOSE ALL closes all open exchange positions visible to this account.
- For live multi-bot deployment, use separate Binance subaccounts/API keys.
