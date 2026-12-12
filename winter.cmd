@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if exist "engine\.venv\Scripts\python.exe" (
    "engine\.venv\Scripts\python.exe" -V >nul 2>&1
    if not errorlevel 1 goto local_python
)
py -3 -V >nul 2>&1
if not errorlevel 1 goto py_launcher
python -V >nul 2>&1
if not errorlevel 1 goto path_python
echo Winter needs 64-bit Python 3.12 or later. Install it from python.org, then run winter.cmd again.
set "WINTER_EXIT=1"
goto finished
:local_python
"engine\.venv\Scripts\python.exe" -B bootstrap.py %*
goto capture_exit
:py_launcher
py -3 -B bootstrap.py %*
goto capture_exit
:path_python
python -B bootstrap.py %*
:capture_exit
set "WINTER_EXIT=%ERRORLEVEL%"
:finished
if "%WINTER_EXIT%"=="0" goto exit_winter
:check_background
if /I "%~1"=="--background" goto exit_winter
if "%~1"=="" goto wait_for_user
shift
goto check_background
:wait_for_user
pause
:exit_winter
popd
exit /b %WINTER_EXIT%
