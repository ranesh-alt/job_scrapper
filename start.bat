@echo off
rem Starts the Mesa job sourcing dashboard and opens it in the browser.
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo Starting the Mesa job sourcing dashboard...
echo It opens at http://localhost:8765 - keep this window open while you use it.
python server.py %*
pause
