@echo off
setlocal
if exist "%~dp0runtime\python.exe" goto bundled
where py >nul 2>nul
if errorlevel 1 goto python
py -3.11 "%~dp0devicekit_host.py" %*
exit /b %errorlevel%
:python
python "%~dp0devicekit_host.py" %*
exit /b %errorlevel%
:bundled
"%~dp0runtime\python.exe" -I -B -c "import runpy,sys;from pathlib import Path;p=Path(sys.argv.pop(1));sys.path.insert(0,str(p.parent));sys.argv[0]=str(p);runpy.run_path(str(p),run_name='__main__')" "%~dp0devicekit_host.py" %*
exit /b %errorlevel%
