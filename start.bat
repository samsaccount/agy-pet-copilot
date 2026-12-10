@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%.venv\Lib\site-packages"

if "%~1"=="--console" (
    shift
    py -3.12 "%ROOT%run.py" %*
) else (
    start "" pyw -3.12 "%ROOT%run.py" %*
)
