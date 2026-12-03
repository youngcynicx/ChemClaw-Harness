@echo off
call "%~dp0run-v03.cmd" serve %*
exit /b %ERRORLEVEL%
