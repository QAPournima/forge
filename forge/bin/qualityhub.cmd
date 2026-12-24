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
if /I "%~1"=="serve" goto server
if /I "%~1"=="form" goto server
if /I "%~1"=="tick" goto server
"%PY%" -m ondemand.ide_cli %*
exit /b %ERRORLEVEL%
:server
"%PY%" -m ondemand.cli %*
exit /b %ERRORLEVEL%
