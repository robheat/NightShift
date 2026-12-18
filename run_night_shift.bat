@echo off
REM Night Shift runner for Windows Task Scheduler.
REM It only spends DIEM in the last 2 hours before the 00:00 UTC reset (7 PM ET in winter, 8 PM in summer).
cd /d "%~dp0"
python -m nightshift run >> "logs\run.log" 2>&1
