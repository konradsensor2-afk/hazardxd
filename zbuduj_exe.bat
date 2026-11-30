@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Budowanie AutoBot32.exe ===
set PY=
py -3-32 -c "" >nul 2>nul && set PY=py -3-32
if "%PY%"=="" (python -c "" >nul 2>nul && set PY=python)
if "%PY%"=="" (
  echo Nie znaleziono Pythona. Zainstaluj Python 3.11 "Windows installer 32-bit" z python.org
  echo i zaznacz "Add python.exe to PATH". Potem uruchom ten plik ponownie.
  pause & exit /b 1
)
%PY% -c "import struct;print('Python', struct.calcsize('P')*8, 'bit')"
%PY% test_bot.py || (echo Testy nie przeszly & pause & exit /b 1)
%PY% -m pip install --upgrade pyinstaller || (echo Brak internetu do instalacji PyInstaller & pause & exit /b 1)
%PY% -m PyInstaller --onefile --windowed --name AutoBot32 --distpath . --workpath build --noconfirm AutoBot.pyw
if exist AutoBot32.exe (
  rmdir /s /q build 2>nul & del AutoBot32.spec 2>nul
  echo.
  echo GOTOWE: AutoBot32.exe jest w tym folderze.
) else (
  echo Budowanie nie powiodlo sie.
)
pause
