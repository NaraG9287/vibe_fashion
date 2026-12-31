@echo off
setlocal
cd /d "%~dp0"

python -m pip install -r requirements.txt -r requirements-build.txt
if errorlevel 1 exit /b %errorlevel%

python -m PyInstaller --noconfirm --clean VibeFashion.spec
exit /b %errorlevel%
