@echo off
title J.A.R.V.I.S. - Setup
cd /d "%~dp0"
rem The real work is in setup.ps1; batch cannot detect and install things
rem cleanly. Bypass applies to this one process only, not the machine policy.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
