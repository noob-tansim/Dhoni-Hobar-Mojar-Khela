@echo off
cd /d "%~dp0"
echo Local practice only. For LAN play start DhoniServer and join from separate computers.
if exist "dist\DhoniClient.exe" (
    "dist\DhoniClient.exe" --demo
) else (
    python client_gui.py --demo
)
if errorlevel 1 pause
