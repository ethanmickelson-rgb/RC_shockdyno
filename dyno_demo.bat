@echo off
rem Double-click to try the whole menu on a pretend dyno. No hardware needed.
cd /d "%~dp0"
py dyno.py --sim-ads1220 %*
pause
