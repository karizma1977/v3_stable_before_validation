# -*- mode: python ; coding: utf-8 -*-
# APEX v3: ONEDIR build only. Do not use --onefile for this project.

from pathlib import Path

ROOT = Path.cwd()

datas = [
    ('apex_server_launcher.py', '.'),
    ('bot_server.py', '.'),
    ('apex_trading_engine_v8.py', '.'),
    ('apex_backtester_manager_v3.py', '.'),
    ('backtester.py', '.'),
    ('apex_order_guard.py', '.'),
    ('apex_position_manager_v3.py', '.'),
    ('runtime_paths.py', '.'),
    ('apex_web_terminal.html', '.'),
    ('script.js', '.'),
    ('dashboard_monitor.html', '.'),
    ('bot_control.html', '.'),
    ('bot_control_panel.html', '.'),
    ('config_override.example.json', '.'),
    ('requirements.txt', '.'),
    ('README.md', '.'),
    ('README_V3.md', '.'),
    ('APEX_v3_CLEANUP_NOTES.md', '.'),
    ('APEX_HELP_GUIDE.html', '.'),
    ('APEX_MOVE_TO_ANOTHER_PC.html', '.'),
    ('GITHUB_RELEASE_CHECKLIST.md', '.'),
]

a = Analysis(
    ['apex_server_launcher.py'],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pytest', 'unittest'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='APEX_v3',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='APEX_v3',
)
