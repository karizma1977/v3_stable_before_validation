from __future__ import annotations
import json, py_compile, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = [
    'apex_control_center_v3.py', 'bot_server.py', 'apex_trading_engine_v8.py',
    'apex_backtester_manager_v3.py', 'backtester.py', 'apex_position_manager_v3.py',
    'apex_order_guard.py', 'runtime_paths.py'
]
print('APEX v3 validation')
print('Folder:', ROOT)
errors = 0
for name in FILES:
    try:
        py_compile.compile(str(ROOT / name), doraise=True)
        print('OK compile:', name)
    except Exception as e:
        errors += 1
        print('FAIL compile:', name, e)
try:
    cfg = json.loads((ROOT / 'config_override.json').read_text(encoding='utf-8-sig'))
    port = int(cfg.get('server_port', 5010))
    print('OK config server_port:', port)
    for k in ['safe_stop_requested','safe_stop','close_all_now','emergency_close_all','shutdown_after_flat']:
        if cfg.get(k) is True:
            errors += 1
            print('WARN runtime flag still true:', k)
except Exception as e:
    errors += 1
    print('FAIL config:', e)
for name in ['dashboard_monitor.html','bot_control.html','bot_control_panel.html']:
    if not (ROOT / name).exists():
        errors += 1
        print('FAIL missing:', name)
    else:
        print('OK exists:', name)
sys.exit(1 if errors else 0)
