@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo [错误] 找不到 .venv，请先在项目目录执行 uv sync
  pause
  exit /b 1
)
set PYTHONPATH=%CD%\src
start "" "%CD%\.venv\Scripts\pythonw.exe" -m digital_human.main --pet
exit /b 0
