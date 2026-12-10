@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Install Python 3.10 or later and enable Add Python to PATH.
  pause
  exit /b 1
)
if not exist config\members.json copy /y config\members.example.json config\members.json >nul
echo Open http://127.0.0.1:8760/ in your browser. Keep this window open.
python src\server.py
pause
