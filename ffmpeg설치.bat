@echo off
where ffmpeg >nul 2>nul
if not errorlevel 1 where ffprobe >nul 2>nul
if not errorlevel 1 (
  echo ffmpeg와 ffprobe가 이미 설치되어 있습니다. 앱이 구버전이라고 하면 4.0 이상으로 업데이트하세요.
  ffmpeg -version | findstr /b "ffmpeg version"
  pause
  exit /b 0
)
echo ffmpeg를 설치합니다. 최고화질 합치기와 mp3 변환에 필요합니다.
where winget >nul 2>nul
if errorlevel 1 (
  echo winget이 없습니다. https://ffmpeg.org/download.html 에서 수동 설치하세요.
  pause
  exit /b 1
)
winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
if errorlevel 1 (
  echo 설치에 실패했습니다. 위 오류를 확인하거나 https://ffmpeg.org/download.html 에서 수동 설치하세요.
  pause
  exit /b 1
)
echo.
echo 설치가 끝났습니다. 로더를 다시 실행하세요. 안 되면 컴퓨터를 재시작한 뒤 다시 실행하세요.
pause
