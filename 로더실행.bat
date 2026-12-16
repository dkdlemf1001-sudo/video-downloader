@echo off
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 goto nopython
rem 확인은 파이썬 한 번에 모아서 (yt-dlp를 불러오지 않고 설치 여부만 봐서 빠름)
set NEED=
for /f "usebackq delims=" %%A in (`python -c "import sys,time,pathlib,importlib.util as u;p=pathlib.Path.home()/'.video-downloader'/'.ytdlp-checked';n=[];n+=[] if sys.version_info>=(3,10) else ['old'];n+=['install'] if not u.find_spec('yt_dlp') else ([] if p.exists() and time.time()-p.stat().st_mtime<7*86400 else ['upgrade']);n+=[] if u.find_spec('PIL') and u.find_spec('mutagen') else ['pillow'];print('+'.join(n) or 'ok')"`) do set NEED=%%A
if not defined NEED set NEED=ok
echo %NEED%| find "old" >nul
if not errorlevel 1 goto oldpython
echo %NEED%| find "install" >nul
if not errorlevel 1 goto install
echo %NEED%| find "upgrade" >nul
if not errorlevel 1 goto upgrade
goto pillow

:install
echo 처음 실행이라 필요한 부품을 설치합니다. 잠시만 기다려주세요...
python -m pip install -q "yt-dlp>=2025.01.01"
if errorlevel 1 goto installfail
goto pillow

:upgrade
rem 주 1회만 yt-dlp 업데이트 확인 (매번 느려지지 않게)
python -m pip install -q --upgrade "yt-dlp>=2025.01.01"
if errorlevel 1 (
  echo yt-dlp 업데이트에 실패해 기존 버전으로 실행합니다.
  goto pillow
)
python -c "import yt_dlp" >nul 2>nul
if errorlevel 1 (
  echo 업데이트 후 yt-dlp가 깨져 재설치를 시도합니다.
  python -m pip install -q --force-reinstall "yt-dlp>=2025.01.01"
  goto pillow
)
python -c "import pathlib; p=pathlib.Path.home()/'.video-downloader'/'.ytdlp-checked'; p.parent.mkdir(parents=True,exist_ok=True); p.touch()"
goto pillow

:pillow
rem 썸네일 미리보기용 Pillow (없어도 프로그램은 동작, 실패해도 계속)
echo %NEED%| find "pillow" >nul
if not errorlevel 1 python -m pip install -q pillow mutagen >nul 2>nul
start "" pythonw gui.py
exit /b 0

:nopython
echo 파이썬이 설치되어 있지 않습니다.
echo https://www.python.org 에서 설치할 때 "Add python.exe to PATH"를 체크하세요.
pause
exit /b 1

:oldpython
echo 파이썬 3.10 이상이 필요합니다. https://www.python.org 에서 최신 버전을 설치하세요.
pause
exit /b 1

:installfail
echo 설치에 실패했습니다. 인터넷 연결을 확인하세요.
pause
exit /b 1
