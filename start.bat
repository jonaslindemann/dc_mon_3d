@echo off
rem Start the data center monitor.
rem   start.bat                          the sample data center
rem   start.bat path\to\inventory.json   another inventory
rem   start.bat --help                   all options
rem
rem Python is chosen in this order:
rem   1. DCMON_PYTHON, the full path of a python.exe
rem   2. the conda environment DCMON_ENV (default ivf2-env) under miniconda3 or anaconda3
rem   3. python on the PATH
setlocal
cd /d "%~dp0"

if not defined DCMON_ENV set "DCMON_ENV=ivf2-env"
set "PY="
if defined DCMON_PYTHON set "PY=%DCMON_PYTHON%"
if not defined PY for %%B in ("%USERPROFILE%\miniconda3" "%USERPROFILE%\anaconda3" "%LOCALAPPDATA%\miniconda3" "%LOCALAPPDATA%\anaconda3" "%ProgramData%\miniconda3" "%ProgramData%\anaconda3") do (
    if not defined PY if exist "%%~B\envs\%DCMON_ENV%\python.exe" set "PY=%%~B\envs\%DCMON_ENV%\python.exe"
)
if not defined PY set "PY=python"

"%PY%" -c "import ivf2, pydantic" >nul 2>&1
if errorlevel 1 (
    echo Could not import ivf2 and pydantic with "%PY%".
    echo Set DCMON_PYTHON to a python.exe that has them, or DCMON_ENV to the conda environment name.
    exit /b 1
)

"%PY%" -m dcviz %*
exit /b %errorlevel%
