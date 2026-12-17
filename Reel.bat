@echo off
rem Starts Reel and opens it in your browser. Close this window to stop it.
cd /d "%~dp0"
python reel_server.py %*
if errorlevel 1 pause
