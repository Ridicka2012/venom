@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist "runtime\python.exe" (
    "runtime\python.exe" -m hvac_cad.main
    if errorlevel 1 pause
    exit /b %errorlevel%
)

set "PYTHONPATH=%~dp0app\src"

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m hvac_cad.main
    if errorlevel 1 pause
    exit /b %errorlevel%
)

echo ОШИБКА: Не найдена папка runtime (или .venv).
echo Сначала запустите HVAC_CAD_MVP.bat или распакуйте полный архив HVAC_CAD_MVP.zip из Releases.
pause
exit /b 1
