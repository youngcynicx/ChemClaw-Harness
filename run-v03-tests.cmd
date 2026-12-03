@echo off
setlocal
pushd "%~dp0"
set "HARNESS_V03_LOCAL=%HARNESS_V03_PYTHON%"
if not defined HARNESS_V03_LOCAL if exist "%~dp0mujoco-env\Scripts\python.exe" set "HARNESS_V03_LOCAL=%~dp0mujoco-env\Scripts\python.exe"
if not defined HARNESS_V03_LOCAL if exist "%~dp0..\mujoco-env\Scripts\python.exe" set "HARNESS_V03_LOCAL=%~dp0..\mujoco-env\Scripts\python.exe"
if not defined HARNESS_V03_LOCAL set "HARNESS_V03_LOCAL=python.exe"
"%HARNESS_V03_LOCAL%" -B -X utf8 -m unittest discover -s tests -v %*
set "HARNESS_V03_RESULT=%ERRORLEVEL%"
popd
exit /b %HARNESS_V03_RESULT%
