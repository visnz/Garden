@echo off
pushd "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m garden_web --set-owner-password
) else (
    python -m garden_web --set-owner-password
)
popd
pause
