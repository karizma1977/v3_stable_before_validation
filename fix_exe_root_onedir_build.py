# APEX v3 EXE ROOT + ONEDIR BUILD FIX
# Run inside your clean release folder:
#   C:\Users\Sasa Gavrilovic\Desktop\Trading_bot_v3\APEX_v3_RELEASE
#
# Command:
#   python fix_exe_root_onedir_build.py

from pathlib import Path
import shutil
import datetime
import py_compile
import re

ROOT = Path.cwd()
APP = ROOT / 'apex_control_center_v3.py'

if not APP.exists():
    raise SystemExit('ERROR: apex_control_center_v3.py not found. Run inside APEX_v3_RELEASE folder.')

backup_dir = ROOT / 'patch_backups'
backup_dir.mkdir(exist_ok=True)
backup = backup_dir / f"apex_control_center_v3.py.exe_onedir_fix.{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.bak"
shutil.copy2(APP, backup)

src = APP.read_text(encoding='utf-8', errors='ignore')

if 'import sys' not in src:
    src = re.sub(r'(^import .*$)', r'\1\nimport sys', src, count=1, flags=re.M)

root_helper = (
    'def app_base_dir() -> Path:\n'
    '    try:\n'
    '        if getattr(sys, "frozen", False):\n'
    '            return Path(sys.executable).resolve().parent\n'
    '    except Exception:\n'
    '        pass\n'
    '    return Path(__file__).resolve().parent\n\n'
)

if 'def app_base_dir() -> Path:' not in src:
    markers = ['ROOT =', 'BASE_DIR =', 'APP_DIR =', 'HERE =', 'SCRIPT_DIR =']
    positions = [src.find(m) for m in markers if src.find(m) != -1]
    if positions:
        idx = min(positions)
        src = src[:idx] + root_helper + '\n' + src[idx:]
    else:
        src = root_helper + '\n' + src

for var in ['ROOT', 'BASE_DIR', 'APP_DIR', 'HERE', 'SCRIPT_DIR']:
    src = re.sub(
        rf'^{var}\s*=\s*Path\(__file__\)\.resolve\(\)\.parent\s*$',
        f'{var} = app_base_dir()',
        src,
        flags=re.M,
    )
    src = re.sub(
        rf'^{var}\s*=\s*Path\(__file__\)\.parent\s*$',
        f'{var} = app_base_dir()',
        src,
        flags=re.M,
    )
    src = re.sub(
        rf'^{var}\s*=\s*Path\.cwd\(\)\s*$',
        f'{var} = app_base_dir()',
        src,
        flags=re.M,
    )

if not re.search(r'^ROOT\s*=', src, flags=re.M):
    insert_at = src.find('\n\n', src.find('def app_base_dir()'))
    if insert_at != -1:
        src = src[:insert_at+2] + 'ROOT = app_base_dir()\n' + src[insert_at+2:]

python_helper = (
    'def apex_python_exe():\n'
    '    try:\n'
    '        if getattr(sys, "frozen", False):\n'
    '            import shutil as _shutil\n'
    '            found = _shutil.which("python.exe") or _shutil.which("python")\n'
    '            if found:\n'
    '                return found\n'
    '    except Exception:\n'
    '        pass\n\n'
    '    p = Path(sys.executable)\n'
    '    if p.name.lower() == "pythonw.exe":\n'
    '        candidate = p.with_name("python.exe")\n'
    '        if candidate.exists():\n'
    '            return str(candidate)\n'
    '    return str(p)\n\n'
)

m = re.search(r'def apex_python_exe\(\):.*?(?=\n\ndef |\nclass |\n[A-Z_]+\s*=|\Z)', src, flags=re.S)
if m:
    src = src[:m.start()] + python_helper.strip() + '\n\n' + src[m.end():]
else:
    idx = src.find('class ApexControlCenter')
    if idx != -1:
        src = src[:idx] + python_helper + '\n' + src[idx:]
    else:
        src = python_helper + '\n' + src

APP.write_text(src, encoding='utf-8')

try:
    py_compile.compile(str(APP), doraise=True)
except Exception as e:
    shutil.copy2(backup, APP)
    raise SystemExit(f'ERROR: syntax check failed, restored backup: {e}')

build_lines = [
    '@echo off',
    'cd /d "%~dp0"',
    '',
    'echo Installing PyInstaller if missing...',
    'python -m pip install pyinstaller',
    '',
    'echo Cleaning old build...',
    'rmdir /s /q build 2>nul',
    'rmdir /s /q dist 2>nul',
    '',
    'echo Building APEX_v3 as ONE-FOLDER app...',
    'python -m PyInstaller ^',
    '  --noconfirm ^',
    '  --clean ^',
    '  --onedir ^',
    '  --windowed ^',
    '  --name APEX_v3 ^',
    '  apex_control_center_v3.py',
    '',
    'echo.',
    'echo Copying runtime files next to EXE...',
    'copy /Y apex_trading_engine_v8.py dist\\APEX_v3\\ >nul',
    'copy /Y bot_server.py dist\\APEX_v3\\ >nul',
    'copy /Y backtester.py dist\\APEX_v3\\ >nul',
    'copy /Y apex_backtester_manager_v3.py dist\\APEX_v3\\ >nul',
    'copy /Y apex_position_manager_v3.py dist\\APEX_v3\\ >nul',
    'copy /Y apex_order_guard.py dist\\APEX_v3\\ >nul',
    'copy /Y bot_control_panel.html dist\\APEX_v3\\ >nul',
    'copy /Y bot_control.html dist\\APEX_v3\\ >nul',
    'copy /Y requirements.txt dist\\APEX_v3\\ >nul',
    '',
    'if exist config_override.json (',
    '  copy /Y config_override.json dist\\APEX_v3\\ >nul',
    ') else (',
    '  copy /Y config_override.example.json dist\\APEX_v3\\config_override.json >nul',
    ')',
    '',
    'mkdir dist\\APEX_v3\\logs 2>nul',
    'mkdir dist\\APEX_v3\\process_logs 2>nul',
    'mkdir dist\\APEX_v3\\backtest_results 2>nul',
    '',
    'echo.',
    'echo DONE.',
    'echo Run this:',
    'echo   dist\\APEX_v3\\APEX_v3.exe',
    'echo.',
    'echo Important: use the EXE inside dist\\APEX_v3 folder, not old dist one-file EXE.',
    'pause',
]
(ROOT / 'build_apex_v3_onedir.bat').write_text('\n'.join(build_lines) + '\n', encoding='utf-8')

print('=' * 70)
print('APEX v3 EXE root + one-dir build fixed')
print('=' * 70)
print(f'Backup saved: {backup}')
print()
print('Now run:')
print('  build_apex_v3_onedir.bat')
print()
print('Then start:')
print('  dist\\APEX_v3\\APEX_v3.exe')
print()
print('Do NOT use the old one-file APEX_v3.exe.')
