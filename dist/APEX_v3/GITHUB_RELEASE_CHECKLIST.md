# APEX GitHub Release Checklist

Do not push secrets or runtime data.

## Remove / ignore
- `.env`
- `logs/`
- `process_logs/`
- `runtime/`
- `state/`
- `backtest_results/`
- `config_backups/`
- `archived_logs/`
- `__pycache__/`
- `build/`
- `dist/`
- `*.log`

## Keep
- source Python files
- `apex_web_terminal.html`
- `config_override.example.json`
- build scripts
- help/move PC docs
- README files

## Before release
- run `python validate_apex_v3.py`
- build ONEDIR
- test `/terminal`, START, STOP, Tokens, Positions, Strategy, Risk
