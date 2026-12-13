@echo off
title J.A.R.V.I.S.
cd /d "%~dp0"

rem JARVIS runs from its own environment so it never disturbs the packages
rem other tools on this machine depend on. setup.bat creates it.
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" jarvis.py %*
) else (
    echo.
    echo   JARVIS has not been set up yet. Run setup.bat first.
    echo.
    pause
    exit /b 1
)
if errorlevel 1 pause
