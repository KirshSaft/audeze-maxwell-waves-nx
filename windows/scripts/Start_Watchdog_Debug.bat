@echo off
rem Run the Cantabile auto-reconnect watchdog in a foreground console with live logs
title Audeze Maxwell - Cantabile Auto-Reconnect Watchdog
python "%~dp0maxwell-cantabile-watchdog.py" --debug %*
if errorlevel 1 pause
