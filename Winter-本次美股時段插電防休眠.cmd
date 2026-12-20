@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
"engine\.venv\Scripts\python.exe" -B -s -X utf8 -m winter_agents.macro_session_watch --keep-awake
set "WINTER_CODE=%ERRORLEVEL%"
popd
pause
exit /b %WINTER_CODE%
