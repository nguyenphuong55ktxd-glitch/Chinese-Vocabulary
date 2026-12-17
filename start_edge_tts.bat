@echo off
title Giong doc Microsoft Edge - Chinese Vocab Mastery
cd /d "%~dp0"

set "PY="
python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
  py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
)
if not defined PY (
  echo Khong tim thay Python.
  echo Hay cai Python 3.9 tro len tai https://www.python.org/downloads/
  echo ^(nho tick o "Add python.exe to PATH" luc cai^), roi chay lai file nay.
  pause
  exit /b 1
)

%PY% -c "import edge_tts" >nul 2>nul
if errorlevel 1 (
  echo Dang cai thu vien edge-tts ^(chi lam mot lan^) ...
  %PY% -m pip install -U edge-tts
  if errorlevel 1 (
    echo Cai dat that bai. Kiem tra ket noi Internet roi chay lai.
    pause
    exit /b 1
  )
)

echo.
%PY% edge_tts_server.py %*
echo.
echo Server da dung.
pause
