@echo off
rem Mesa job sourcing - run by Windows Task Scheduler every 6 hours (also safe to double-click)
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PY="C:\Users\Admin\AppData\Local\hermes\tools\python-3.14.9+20261021-win32-x64\python.exe"
if not exist %PY% set PY=python
if not exist logs mkdir logs
echo ===== %date% %time% ===== >> logs\scheduled.log
%PY% -u -m mesa.scheduled >> logs\scheduled.log 2>&1
echo exit code %errorlevel% >> logs\scheduled.log
