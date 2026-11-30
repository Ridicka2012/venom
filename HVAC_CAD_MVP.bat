@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist "runtime\pythonw.exe" (
    start "" "runtime\pythonw.exe" -m hvac_cad.main
    exit /b 0
)

set "PYTHONPATH=%~dp0app\src"

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m hvac_cad.main
    exit /b 0
)

where py >nul 2>nul
if %errorlevel%==0 (
    echo [HVAC CAD MVP] Папка runtime не найдена — создаю локальное окружение .venv...
    py -3 -m venv .venv
    if errorlevel 1 goto :no_runtime
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto :no_runtime
    start "" ".venv\Scripts\pythonw.exe" -m hvac_cad.main
    exit /b 0
)

where python >nul 2>nul
if %errorlevel%==0 (
    echo [HVAC CAD MVP] Папка runtime не найдена — создаю локальное окружение .venv...
    python -m venv .venv
    if errorlevel 1 goto :no_runtime
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto :no_runtime
    start "" ".venv\Scripts\pythonw.exe" -m hvac_cad.main
    exit /b 0
)

:no_runtime
echo.
echo ОШИБКА: Не найдена папка runtime и не установлен Python 3.11+.
echo Скачайте готовый архив HVAC_CAD_MVP.zip из раздела Releases на GitHub
echo (в него уже встроен Python и все библиотеки) и полностью распакуйте его в отдельную папку.
echo.
pause
exit /b 1
