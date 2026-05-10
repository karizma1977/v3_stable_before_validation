# FIX14 START/STOP + TOKEN MENU

Fixes:
- Corrected recursive `_current_bot_pid()` bug that broke Web START/STOP.
- Web START now returns JSON with process-log tail if engine exits immediately.
- Added `/process/status`, `/process/start`, `/process/stop`, `/process/restart` aliases.
- Improved Web API error handling: no more generic `bad json`; UI shows real backend error.
- Replaced primitive datalist with styled searchable futures token menu.
- Added bundled fallback USDT perpetual list when Binance symbol fetch fails due to SSL/network.

Rebuild with `build_apex_v3_onedir.bat`, then Ctrl+F5 in browser.
