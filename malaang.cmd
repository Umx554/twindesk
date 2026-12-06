@echo off
rem Windows command line: malaang on | off | toggle | status | quit | key
set "PYTHONPATH=%~dp0;%PYTHONPATH%"
py -m malaang %*
