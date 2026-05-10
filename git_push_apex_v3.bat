@echo off
cd /d "%~dp0"

echo This will push this clean release folder to GitHub.
echo Make sure config_override.json and .env are NOT present or are ignored.
pause

git init
git branch -M main
git remote remove origin 2>nul
git remote add origin https://github.com/karizma1977/apex-trading-engine-v2.git

git add .
git status

echo.
echo Check the files above. Press Ctrl+C to cancel, or any key to commit and push.
pause

git commit -m "Clean APEX v3 control center release"
git push -u origin main

pause
