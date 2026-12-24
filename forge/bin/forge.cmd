@echo off
setlocal
set "ROOT=%~dp0.."
set "PYTHONPATH=%ROOT%\src;%PYTHONPATH%"
if defined FORGE_PYTHON (
  set "PY=%FORGE_PYTHON%"
) else if exist "%ROOT%\.venv\Scripts\python.exe" (
  set "PY=%ROOT%\.venv\Scripts\python.exe"
) else (
  set "PY=python"
)
"%PY%" -c "import yaml,fastapi" >nul 2>&1
if errorlevel 1 (
  echo FORGE needs a Python that has its libraries.
  echo From this folder run:
  echo   python -m venv .venv
  echo   .venv\Scripts\pip install -e ".[dev]"
  exit /b 1
)
"%PY%" -m ondemand.forge_cli %*
exit /b %ERRORLEVEL%
