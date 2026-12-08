@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\Restart-Garden.ps1" %*
if errorlevel 1 pause
