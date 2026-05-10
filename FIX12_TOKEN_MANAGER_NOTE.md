# FIX12 Token Manager

Added a proper Web Terminal token manager:

- Searchable Binance Futures add-symbol field.
- Server-side Binance USDT perpetual symbol cache.
- Only active USDT PERPETUAL contracts are allowed.
- Expired/delisted contracts are hidden.
- Duplicate basket symbols are blocked.
- Active basket table with scanner status, mini signal indicators, enable/disable toggle, remove action, and quick backtest button.
- Token changes are saved instantly to `config_override.json` through the safe merge config writer.
- Backtest remains available in the Backtest tab, with quick single-token backtest shortcuts from Tokens.

Open Web Terminal:

`http://127.0.0.1:5050/terminal`

Use Ctrl+F5 after rebuilding to avoid browser cache.
