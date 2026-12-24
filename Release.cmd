@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -m scripts.release
if errorlevel 1 pause
