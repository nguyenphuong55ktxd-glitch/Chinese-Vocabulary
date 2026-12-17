@echo off
title Tao am thanh giong Edge cho GitHub Pages - Chinese Vocab Mastery
cd /d "%~dp0"

if "%~1"=="" (
  echo.
  echo CACH DUNG: trong app chon Kho tu vung -^> Xuat JSON,
  echo roi KEO THA file .json vua tai ve vao file .bat nay.
  echo.
  pause
  exit /b 1
)

set "PY="
python -c "import sys" >nul 2>nul && set "PY=python"
if not defined PY (
  py -3 -c "import sys" >nul 2>nul && set "PY=py -3"
)
if not defined PY (
  echo Khong tim thay Python. Hay cai Python 3.9 tro len tai https://www.python.org/downloads/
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

echo Dang tao am thanh cho tat ca tu + cau vi du + tung chu Han (toc do 0.85 / 0.6 / 0.5) ...
%PY% edge_tts_server.py --prefetch "%~1" --rates -15,-40,-50 --with-chars
%PY% edge_tts_server.py --make-index

echo.
echo ============================================================
echo  XONG. Buoc tiep theo:
echo  Chep CA THU MUC  tts_cache  (vua mo ra) vao thu muc repo GitHub,
echo  dat canh file index.html, roi Commit + Push bang GitHub Desktop.
echo ============================================================
explorer "%~dp0tts_cache"
pause
