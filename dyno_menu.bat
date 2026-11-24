@echo off
rem Double-click this file to open the shock dyno menu.
rem It finds the ESP32's COM port by itself. Close the Arduino Serial Monitor first.
cd /d "%~dp0"
py dyno.py %*
pause
