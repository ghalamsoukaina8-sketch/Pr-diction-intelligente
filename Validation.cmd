@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" scripts\validation.py
if errorlevel 1 pause
