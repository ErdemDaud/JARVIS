@echo off
title J.A.R.V.I.S.
cd /d "%~dp0"
python jarvis.py %*
if errorlevel 1 pause
