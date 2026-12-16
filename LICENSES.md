# 사용한 오픈소스와 라이선스

이 프로그램은 아래 오픈소스를 사용합니다. 각 라이선스 전문은 해당 프로젝트에서 확인할 수 있습니다.

- yt-dlp — Unlicense (퍼블릭 도메인). https://github.com/yt-dlp/yt-dlp
  영상 정보 추출 엔진입니다. exe 빌드본에는 포함되고, 스크립트 실행 시에는 pip으로 설치됩니다.
- Pillow — HPND License. https://python-pillow.org
  썸네일 미리보기 이미지 변환에 쓰입니다. exe 빌드본에는 포함됩니다.
- Pretendard — SIL Open Font License 1.1. https://github.com/orioncactus/pretendard
  화면 글꼴입니다. fonts 폴더에 글꼴 파일과 라이선스 전문(fonts/OFL.txt)이 있으며,
  윈도우에서는 설치하지 않고 이 프로그램 안에서만 불러 씁니다.
- mutagen — GPL v2 이상. https://github.com/quodlibet/mutagen
  음악 탭에서 Opus·FLAC·M4A 파일에 앨범 커버를 넣을 때 yt-dlp가 사용합니다.
- Python / tkinter — Python Software Foundation License. https://www.python.org
- ffmpeg — LGPLv3 (BtbN lgpl 빌드, GPL 전용 라이브러리 제외). https://ffmpeg.org
  최고화질 합치기와 음원 변환에 쓰입니다. exe는 처음 실행 때 공식 빌드를 한 번 받아
  프로그램 폴더(사용자 폴더\\.video-downloader\\ffmpeg)에 둡니다(--with-ffmpeg로 빌드하면 exe에 포함).
  출처: https://github.com/BtbN/FFmpeg-Builds (ffmpeg-master-latest-win64-lgpl.zip)
  소스 코드는 ffmpeg.org와 BtbN 저장소에서 받을 수 있습니다.
  스크립트 실행 시에는 별도 설치가 필요합니다.
- PyInstaller — GPL v2 (예외 조항으로 생성된 exe의 배포 허용). https://pyinstaller.org
  exe를 만들 때만 사용합니다.

이 프로그램 자체의 코드는 개인 사용 목적으로 제공됩니다. 본인이 권리를 가진 영상이나 개인 소장용으로만 사용하세요.
