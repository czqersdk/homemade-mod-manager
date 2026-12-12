@echo off
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py) || (set PY=python)

echo Installing CustomTkinter, Pillow and PyInstaller (only needed on the PC that builds it)...
%PY% -m pip install --upgrade -r requirements.txt pyinstaller
if errorlevel 1 goto fail

echo.
echo Building HomemadeModManager.exe...
%PY% -m PyInstaller --onefile --noconsole --clean --noconfirm --name HomemadeModManager --icon icon.ico --collect-all customtkinter homemade_mod_manager.pyw
if errorlevel 1 goto fail

echo.
echo Done! The program is dist\HomemadeModManager.exe
explorer dist
pause
exit /b

:fail
echo.
echo The build failed. The error is in the lines above.
pause
exit /b 1
