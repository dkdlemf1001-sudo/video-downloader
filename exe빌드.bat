@echo off
cd /d "%~dp0"
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY where python >nul 2>nul && set PY=python
if not defined PY (
  echo 파이썬이 설치되어 있지 않습니다.
  echo https://www.python.org 에서 설치할 때 "Add python.exe to PATH"를 체크하세요.
  pause
  exit /b 1
)
echo exe 하나를 만듭니다. 몇 분 걸릴 수 있습니다.
%PY% build_exe.py
if errorlevel 1 (
  echo exe 만들기에 실패했습니다. 위 메시지를 확인하세요.
  pause
  exit /b 1
)
echo.
echo 완료: dist\영상다운로드로더.exe
echo 이 exe 하나만 복사하면 됩니다. ffmpeg는 처음 실행 때 한 번 받습니다(약 100MB).
pause
