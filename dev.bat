@echo off
rem Keep both development servers in the same terminal.
where.exe pwsh.exe >nul 2>nul
if errorlevel 1 (
    powershell.exe -NoProfile -File "%~dp0dev.ps1" dev
) else (
    pwsh.exe -NoProfile -File "%~dp0dev.ps1" dev
)
exit /b %errorlevel%
