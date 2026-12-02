@echo off
rem Double-click to start KepilDik. Arguments go to start.ps1, e.g.: start.cmd -Port 8800
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 pause
