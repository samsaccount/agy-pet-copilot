@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%.venv\Lib\site-packages"

set "PY_EXE="
for /f "delims=" %%P in ('py -3.12 -c "import sys; print(sys.executable)" 2^>nul') do set "PY_EXE=%%P"
if not defined PY_EXE (
    for /f "delims=" %%P in ('where python.exe 2^>nul') do (
        set "PY_EXE=%%P"
        goto :found_py
    )
)
:found_py
if not defined PY_EXE (
    echo [ERROR] Python 3.12 not found. Please install Python 3.12.
    pause
    exit /b 1
)

set "PYW_EXE=!PY_EXE:python.exe=pythonw.exe!"
if not exist "!PYW_EXE!" set "PYW_EXE=!PY_EXE!"

set "CONSOLE_MODE=0"
if /i "%~1"=="--console" (
    set "CONSOLE_MODE=1"
    shift
)

set "ARGS="
:collect_args
if "%~1"=="" goto :args_done
set "ARGS=!ARGS! "%~1""
shift
goto :collect_args
:args_done

if "!CONSOLE_MODE!"=="1" (
    if not defined ARGS set "ARGS=--demo-bubble"
    "!PY_EXE!" "%ROOT%run.py" !ARGS!
    if errorlevel 1 (
        echo [ERROR] Pet exited with code !errorlevel!. See "%ROOT%data\startup.log" if present.
        exit /b !errorlevel!
    )
) else (
    if not defined ARGS set "ARGS=--demo-bubble"
    start "" "!PYW_EXE!" "%ROOT%run.py" !ARGS!
)
