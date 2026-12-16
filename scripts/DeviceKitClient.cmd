@echo off
setlocal
if "%~1"=="" goto setup
"%~dp0runtime\python.exe" -I -B "%~dp0devicekit_remote.py" %*
exit /b %errorlevel%
:setup
"%~dp0runtime\python.exe" -I -B "%~dp0devicekit_remote.py" pair
if errorlevel 1 goto failed
echo.
echo Give the host operator the local IP and pairing hash above.
echo After access is granted, open PowerShell here and run .\DeviceKitClient.cmd list
pause
exit /b 0
:failed
pause
exit /b 1
