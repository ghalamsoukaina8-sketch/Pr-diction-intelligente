@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
    py -3.13 -m venv .venv || goto failed
)
fc /b requirements.txt .venv\installed-requirements.txt >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
    copy /y requirements.txt .venv\installed-requirements.txt >nul
)
".venv\Scripts\python.exe" -u -m scripts.release || goto failed
exit /b 0
:failed
echo Echec du lancement. Consultez le message ci-dessus et les journaux dans runtime.
pause
exit /b 1
