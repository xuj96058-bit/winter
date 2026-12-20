@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
"engine\.venv\Scripts\python.exe" -B launch_continuous_research.py --start
set "WINTER_CODE=%ERRORLEVEL%"
popd
if not "%WINTER_CODE%"=="0" pause
exit /b %WINTER_CODE%
