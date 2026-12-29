@echo off
rem Launch the 3DOF head tracker on demand and keep the console open if it fails
title Audeze Maxwell - Waves NX 3DOF Head Tracker
python "%~dp0maxwell-headtracker.py" %*
if errorlevel 1 pause
