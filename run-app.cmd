@echo off
rem Start Feed Control on real KuaiRec at http://127.0.0.1:8995/ (the one demo URL); takes the options of scripts\run_app.py.
rem   Manual controls (and Model setup with your own OpenAI or Anthropic key):
rem   .\run-app.cmd
rem   The demo, Claude CLI subscription in the dedicated tmux session (first: scripts\claude_terminal.py start):
rem   .\run-app.cmd --provider claude-cli --model claude-opus-5-5 --effort medium --claude-terminal feedctrl-claude
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First install, one command per line:
  echo   py -3.12 -m venv .venv
  echo   .venv\Scripts\python.exe -m pip install -r requirements-tested.txt -e .
  exit /b 1
)
if not exist "data\processed.json" (
  echo Fetch the KuaiRec assets first: .\fetch-assets.cmd
  exit /b 1
)
".venv\Scripts\python.exe" scripts\run_app.py %*
exit /b %ERRORLEVEL%
