@echo off
setlocal
title SOUNDchop Engine
cd /d "%~dp0"
set "VENV=%LOCALAPPDATA%\SOUNDchop\venv"

if not exist "%VENV%\Scripts\python.exe" (
  echo.
  echo  First-time setup: installing the SOUNDchop Engine.
  echo  This downloads a few GB and can take 10-20 minutes. Grab a snack.
  echo.
  py -3 "engine\setup_engine.py"
  if errorlevel 1 python "engine\setup_engine.py"
  if errorlevel 1 (
    echo.
    echo  Setup did not finish. Is Python 3.10+ installed?  https://www.python.org/downloads/
    echo  ^(tick "Add python.exe to PATH" in the installer^)
    pause
    exit /b 1
  )
)

echo.
echo  If Windows asks whether Python may use the network, click Allow so the iPad can connect.
echo.
"%VENV%\Scripts\python.exe" "engine\server.py" %*
echo.
echo  The engine has stopped.
pause
