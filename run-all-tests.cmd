@echo off
rem Run every offline check (Python and front-end tests, build, frozen study hashes). No model call.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First install, one command per line:
  echo   py -3.12 -m venv .venv
  echo   .venv\Scripts\python.exe -m pip install -r requirements-tested.txt -e .
  exit /b 1
)
if not exist "web\node_modules" (pushd web & call npm ci & popd)
".venv\Scripts\python.exe" scripts\run_all_tests.py %*
exit /b %ERRORLEVEL%
