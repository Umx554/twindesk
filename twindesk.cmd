@echo off
rem Windows command line: twindesk on | off | toggle | status | quit | key
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
py -m twindesk %*
