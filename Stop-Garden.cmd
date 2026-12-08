@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Stop-Garden.ps1" %*
if errorlevel 1 pause
