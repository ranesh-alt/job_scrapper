@echo off
rem Mesa job scrape - run by Windows Task Scheduler every 6 hours (also safe to double-click)
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PY="C:\Users\Admin\AppData\Local\hermes\tools\python-3.14.9+20261021-win32-x64\python.exe"
if not exist %PY% set PY=python
echo ===== %date% %time% ===== >> cache\scheduled.log
%PY% pipeline.py >> cache\scheduled.log 2>&1
