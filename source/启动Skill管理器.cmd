@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
python -X utf8 -I -S main.py manager
if errorlevel 1 pause
endlocal

