@echo off
cd /d "%~dp0shell"
where dotnet >nul 2>nul
if errorlevel 1 (
  echo 没找到 dotnet SDK，请先安装 .NET 8 SDK
  pause & exit /b 1
)
dotnet build -c Release
echo.
echo 完成：shell\bin\Release\net8.0-windows\FamilyShell.exe
pause
