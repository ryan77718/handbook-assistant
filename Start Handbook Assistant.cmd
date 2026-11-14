@echo off
rem Double-click to start the Handbook Assistant and open it in your browser.
rem Keep this window open while you use it; close it to stop.
cd /d "%~dp0"
if not exist "data\passages.jsonl" (
  echo First run: downloading the handbook sections. This takes about a minute.
  uv run handbook download
  uv run handbook build
)
start "" "http://127.0.0.1:8770"
uv run handbook serve
pause
