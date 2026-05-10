@echo off
setlocal
cd /d "%~dp0"

echo ============================================================
echo APEX v3 ONEDIR BUILD - folder-local runtime
echo ============================================================
echo.

echo Installing/updating PyInstaller if missing...
python -m pip install --upgrade pyinstaller
if errorlevel 1 goto :fail

echo.
echo Validating Python files before build...
python validate_apex_v3.py
if errorlevel 1 goto :fail

echo.
echo Cleaning old build output...
rmdir /s /q build 2>nul
rmdir /s /q dist 2>nul

echo.
echo Building with APEX_v3.spec...
python -m PyInstaller --noconfirm --clean APEX_v3.spec
if errorlevel 1 goto :fail

echo.
echo Creating runtime folders...
mkdir dist\APEX_v3\logs 2>nul
mkdir dist\APEX_v3\process_logs 2>nul
mkdir dist\APEX_v3\backtest_results 2>nul
mkdir dist\APEX_v3\runtime 2>nul
mkdir dist\APEX_v3\state 2>nul
mkdir dist\APEX_v3\data 2>nul
mkdir dist\APEX_v3\config_backups 2>nul
mkdir dist\APEX_v3\archived_logs 2>nul

echo.
echo Copying runtime scripts beside APEX_v3.exe...
for %%F in (
  bot_server.py
  apex_server_launcher.py
  apex_trading_engine_v8.py
  apex_backtester_manager_v3.py
  backtester.py
  apex_order_guard.py
  apex_position_manager_v3.py
  runtime_paths.py
  apex_web_terminal.html
  script.js
  dashboard_monitor.html
  bot_control.html
  bot_control_panel.html
  config_override.example.json
  README.md
  README_V3.md
  APEX_v3_CLEANUP_NOTES.md
  APEX_HELP_GUIDE.html
  APEX_MOVE_TO_ANOTHER_PC.html
  GITHUB_RELEASE_CHECKLIST.md
) do (
  if exist "%%F" copy /Y "%%F" "dist\APEX_v3\%%F" >nul
)

if not exist dist\APEX_v3\config_override.json (
  if exist config_override.json copy /Y config_override.json dist\APEX_v3\config_override.json >nul
  if not exist dist\APEX_v3\config_override.json if exist config_override.example.json copy /Y config_override.example.json dist\APEX_v3\config_override.json >nul
)

echo.
echo Checking required runtime files...
if not exist dist\APEX_v3\APEX_v3.exe goto :missing_exe
if not exist dist\APEX_v3\bot_server.py goto :missing_server
if not exist dist\APEX_v3\apex_trading_engine_v8.py goto :missing_engine
if not exist dist\APEX_v3\config_override.json goto :missing_config
if not exist dist\APEX_v3\apex_web_terminal.html goto :missing_terminal
if not exist dist\APEX_v3\dashboard_monitor.html goto :missing_dashboard

echo.
echo DONE.
echo Portable app folder:
echo   dist\APEX_v3\
echo.
echo Important: run the EXE from this folder, or copy the WHOLE dist\APEX_v3 folder.
echo.
echo Run:
echo   dist\APEX_v3\APEX_v3.exe
echo It starts server only and opens http://127.0.0.1:5050/terminal
echo.
echo For two bots, copy the whole dist\APEX_v3 folder twice and change server_port in each config_override.json.
echo Example: Bot A = 5010, Bot B = 5011.
echo.
pause
exit /b 0

:missing_exe
echo ERROR: dist\APEX_v3\APEX_v3.exe is missing.
goto :fail
:missing_server
echo ERROR: dist\APEX_v3\bot_server.py is missing after build copy.
goto :fail
:missing_engine
echo ERROR: dist\APEX_v3\apex_trading_engine_v8.py is missing after build copy.
goto :fail
:missing_config
echo ERROR: dist\APEX_v3\config_override.json is missing after build copy.
goto :fail
:missing_dashboard
echo ERROR: dist\APEX_v3\dashboard_monitor.html is missing after build copy.
goto :fail

:fail
echo.
echo BUILD FAILED. Check messages above.
pause
exit /b 1
