@echo off
setlocal
where python >nul 2>nul
if errorlevel 1 (
    py -3 "%~dp0launcher.py" %*
) else (
    python "%~dp0launcher.py" %*
)
set "rc=%ERRORLEVEL%"
if "%~1"=="" pause
exit /b %rc%
