@echo off
cd /d "%~dp0"
echo Choose New Game for local play, or join a LAN room.
if exist "dist\DhoniClient.exe" (
    "dist\DhoniClient.exe"
) else (
    python client_gui.py
)
if errorlevel 1 pause
