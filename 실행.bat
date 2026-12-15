@echo off
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo 파이썬이 설치되어 있지 않습니다.
  echo https://www.python.org 에서 설치할 때 "Add python.exe to PATH"를 체크하세요.
  pause
  exit /b 1
)
python -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul
if errorlevel 1 (
  echo 파이썬 3.10 이상이 필요합니다. https://www.python.org 에서 최신 버전을 설치하세요.
  pause
  exit /b 1
)
python -c "import yt_dlp" >nul 2>nul
if errorlevel 1 (
  echo 처음 실행이라 필요한 부품을 설치합니다. 잠시만 기다려주세요...
  python -m pip install -q "yt-dlp>=2025.01.01"
  if errorlevel 1 (
    echo 설치에 실패했습니다. 인터넷 연결을 확인하세요.
    pause
    exit /b 1
  )
)
python downloader.py %*
pause
