@echo off
setlocal

cd /d "%~dp0"
if errorlevel 1 (
    echo Failed to change directory to %~dp0
    pause
    exit /b 1
)

set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"

if not exist "%PYTHON_EXE%" (
    echo Python virtual environment not found: "%PYTHON_EXE%"
    echo Create it first with:
    echo     python -m venv .venv
    echo     .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

"%PYTHON_EXE%" tui.py
if errorlevel 1 (
    echo.
    echo anchor exited with an error.
    pause
    exit /b 1
)
