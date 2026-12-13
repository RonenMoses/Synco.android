@echo off
chcp 65001 >nul
REM ============================================================
REM  Hunyuan3D-2mini installer (Windows)
REM  IMPORTANT: set PYTHON to the python.exe the 3D server uses.
REM  Example: set PYTHON=C:\my3dserver\venv\Scripts\python.exe
REM  Leave empty to use the default "python".
REM ============================================================
set PYTHON=C:\Users\Ronen\AppData\Local\Programs\Python\Python312\python.exe

if "%PYTHON%"=="" set PYTHON=python
cd /d "%~dp0"
"%PYTHON%" install_hunyuan3d.py %*
echo.
pause
