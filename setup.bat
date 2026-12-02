@echo off
title J.A.R.V.I.S. - Setup
cd /d "%~dp0"
echo.
echo  Installing JARVIS dependencies...
echo.
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
echo.
echo  Checking hardware, models and providers...
echo.
python jarvis.py --diagnose
echo.
echo  Setup complete. Launch with JARVIS.bat
pause
