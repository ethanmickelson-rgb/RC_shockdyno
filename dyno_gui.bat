@echo off
cd /d "%~dp0"
py -c "import PySide6, matplotlib, serial, numpy" 2>NUL || (
  echo First run: installing the packages the window needs. This takes a minute or two.
  py -m pip install pyside6 matplotlib pyserial numpy
)
py dyno_gui.py %*
if errorlevel 1 pause
