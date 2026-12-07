@echo off
setlocal
set "CHEMCLAW_PYTHON=%CHEMCLAW_RUNTIME_PYTHON%"
if not defined CHEMCLAW_PYTHON if exist "%~dp0.venv\Scripts\python.exe" set "CHEMCLAW_PYTHON=%~dp0.venv\Scripts\python.exe"
if not defined CHEMCLAW_PYTHON if exist "%~dp0..\mujoco-env\Scripts\python.exe" set "CHEMCLAW_PYTHON=%~dp0..\mujoco-env\Scripts\python.exe"
if not defined CHEMCLAW_PYTHON set "CHEMCLAW_PYTHON=python.exe"
set "PYTHONPATH=%~dp0source;%~dp0;%PYTHONPATH%"
"%CHEMCLAW_PYTHON%" -B -X utf8 -m chemclaw_agent %*
exit /b %ERRORLEVEL%
