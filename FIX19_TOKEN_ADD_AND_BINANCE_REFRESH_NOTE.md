# FIX19 Token Add + Binance Refresh

Changes:
- Add Token now accepts one or many symbols separated by comma, semicolon, space, or newline.
- Multi-token input is split and validated symbol-by-symbol.
- Invalid symbols are rejected before saving and never saved as one combined fake symbol.
- Duplicate symbols are skipped safely.
- Binance Futures symbol refresh now tries secure SSL first, then an insecure SSL fallback for symbol-list fetch only.
- If Binance refresh fails, the server uses existing local cache; if no cache exists, it creates a bundled fallback USDT perpetual list.
- Token UI now shows whether the symbol list came from Binance live, cache, or bundled fallback.

Test examples:
- BTCUSDT
- ETHFIUSDT, FIDAUSDT, LAYERUSDT
- RUNEUSDT SOLUSDT AVAXUSDT
