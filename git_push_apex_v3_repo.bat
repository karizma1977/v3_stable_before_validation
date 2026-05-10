@echo off
cd /d "%~dp0"

echo ============================================================
echo APEX v3 GitHub Push
echo Repo: https://github.com/karizma1977/apex-trading-engine-v3
echo ============================================================
echo.
echo SAFETY CHECK:
echo This folder should NOT contain:
echo   .env
echo   config_override.json with real API keys
echo   futures_bot.log
echo   process_logs
echo   patch_backups
echo.
pause

git --version
if errorlevel 1 (
  echo Git is not installed or not in PATH.
  pause
  exit /b 1
)

if not exist .git (
  git init
)

git branch -M main

git remote remove origin 2>nul
git remote add origin https://github.com/karizma1977/apex-trading-engine-v3.git

echo.
echo Git status before add:
git status

echo.
echo Adding files...
git add .

echo.
echo Files staged:
git status

echo.
echo Review above carefully.
echo Press Ctrl+C to cancel, or any key to commit and push.
pause

git commit -m "Clean APEX v3 release"
git push -u origin main

echo.
echo Push finished.
pause
