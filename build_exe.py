"""윈도우 exe 빌드 파이프라인 (onefile + 설치 프로그램).

윈도우에서 `python build_exe.py` 한 번이면:
1. yt-dlp/Pillow/PyInstaller 설치
2. PyInstaller onefile로 exe 생성 (약 30MB, 설치 없이 바로 쓰는 휴대용)
3. 업데이트 매니페스트(update-manifest.json) 생성 (sha256 포함)

`--installer`를 붙이면 추가로 (v2.5):
4. PyInstaller onedir(폴더형)로 한 번 더 빌드 - 실행할 때 풀 필요가 없어 바로 뜬다
5. Inno Setup(ISCC)으로 설치 프로그램 video-downloader-setup.exe 생성 (installer.iss)
6. 매니페스트에 "installer" 항목(주소·sha256·크기) 추가 - 설치형 앱은 이걸로 업데이트한다

ffmpeg(약 280MB)는 기본으로 넣지 않는다(v2.3.2): onefile은 실행할 때마다 안에 든 파일을 전부
임시 폴더에 풀기 때문에 ffmpeg를 넣으면 창이 수십 초 늦게 뜬다. 대신 프로그램이 처음 실행 때
같은 BtbN LGPL 빌드를 한 번 받아 둔다(ffmpeg_fetch.py, sha256 검증). 인터넷이 없는 PC에 줄 exe가
필요하면 `python build_exe.py --with-ffmpeg`로 예전처럼 넣는다: BtbN LGPL ffmpeg 빌드를 공식
GitHub 릴리스에서 내려받아 checksums.sha256로 검증한 뒤 ffmpeg.exe/ffprobe.exe/라이선스를 포함.

리눅스에서는 윈도우 exe를 만들 수 없다(PyInstaller는 크로스 컴파일 불가,
Wine 우회는 불안정해 채택하지 않음). GitHub Actions 워크플로
(.github/workflows/build-exe.yml)가 windows 러너에서 같은 스크립트를 돌린다.

ffmpeg 라이선스: BtbN lgpl 변형은 LGPLv3(--enable-version3), GPL 전용
라이브러리(libx264 등) 제외. 번들 시 LICENSE.txt를 함께 넣고 출처를 고지한다.
코드 서명이 없어 SmartScreen 경고가 뜰 수 있다(문서 참고).
"""
import hashlib, json, os, shutil, subprocess, sys, urllib.request, zipfile
from pathlib import Path

ROOT = Path(__file__).parent
FFMPEG_ZIP = "ffmpeg-master-latest-win64-lgpl.zip"
FFMPEG_BASE = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest"
VENDOR = ROOT / "vendor" / "ffmpeg"
EXE_NAME = "영상다운로드로더"


def _download(url, dest: Path):
    print(f"내려받는 중: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "video-downloader-build"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f, 1024 * 256)


def _valid_pe(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return path.stat().st_size > 10 * 1024 * 1024 and f.read(2) == b"MZ"
    except OSError:
        return False


def _bundle_complete(vendor: Path) -> bool:
    return (_valid_pe(vendor / "ffmpeg.exe") and _valid_pe(vendor / "ffprobe.exe")
            and (vendor / "LICENSE.txt").is_file()
            and (vendor / "FFMPEG-NOTICE.txt").is_file())


def _write_notice(vendor: Path):
    (vendor / "FFMPEG-NOTICE.txt").write_text(
        "이 프로그램에는 FFmpeg(LGPLv3, BtbN 빌드)가 포함돼 있습니다.\n"
        f"출처: {FFMPEG_BASE}/{FFMPEG_ZIP}\n"
        "소스: https://ffmpeg.org/download.html / https://github.com/BtbN/FFmpeg-Builds\n"
        "라이선스 전문은 LICENSE.txt를 보세요.\n", encoding="utf-8")


def extract_ffmpeg_zip(zip_path: Path, vendor: Path):
    """zip에서 bin/ffmpeg.exe·bin/ffprobe.exe·LICENSE.txt만 꺼낸다."""
    vendor.mkdir(parents=True, exist_ok=True)
    wanted = {"ffmpeg.exe": None, "ffprobe.exe": None, "LICENSE.txt": None}
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            norm = name.replace("\\", "/")
            base = Path(norm).name
            if base in ("ffmpeg.exe", "ffprobe.exe") and "/bin/" in norm:
                wanted[base] = name
            elif base == "LICENSE.txt" and wanted[base] is None:
                wanted[base] = name
        missing = [k for k, v in wanted.items() if v is None]
        if missing:
            raise SystemExit(f"ffmpeg zip에서 {', '.join(missing)}를 찾지 못했습니다.")
        for base, name in wanted.items():
            with z.open(name) as src, open(vendor / base, "wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 256)
    _write_notice(vendor)
    if not _bundle_complete(vendor):
        raise SystemExit("ffmpeg 번들 검증 실패: 실행 파일 형식이 올바르지 않습니다.")


def fetch_ffmpeg() -> Path:
    """ffmpeg/ffprobe/LICENSE를 vendor/ffmpeg에 준비. 체크섬 검증 필수."""
    if _bundle_complete(VENDOR):
        print("ffmpeg 번들 재사용:", VENDOR)
        return VENDOR
    VENDOR.mkdir(parents=True, exist_ok=True)
    zip_path = VENDOR / FFMPEG_ZIP
    sums_path = VENDOR / "checksums.sha256"
    _download(f"{FFMPEG_BASE}/{FFMPEG_ZIP}", zip_path)
    _download(f"{FFMPEG_BASE}/checksums.sha256", sums_path)
    expected = None
    for line in sums_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == FFMPEG_ZIP:
            expected = parts[0].lower()
    if not expected:
        raise SystemExit("checksums.sha256에서 ffmpeg 항목을 찾지 못했습니다. 중단합니다.")
    actual = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    if actual != expected:
        zip_path.unlink(missing_ok=True)
        raise SystemExit(f"ffmpeg 체크섬 불일치! 기대 {expected} / 실제 {actual}. 중단합니다.")
    print("ffmpeg 체크섬 검증 통과")
    extract_ffmpeg_zip(zip_path, VENDOR)
    zip_path.unlink(missing_ok=True)
    return VENDOR


RELEASE_ASSET = "video-downloader.exe"
SETUP_ASSET = "video-downloader-setup.exe"


def find_iscc():
    """Inno Setup 컴파일러 위치. 없으면 None."""
    found = shutil.which("iscc") or shutil.which("ISCC")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if base:
            c = Path(base) / "Inno Setup 6" / "ISCC.exe"
            if c.is_file():
                return str(c)
    return None


def pyinstaller_args(mode, vendor=None):
    """PyInstaller 명령. mode: onefile(휴대용 exe 하나) / onedir(설치 프로그램용 폴더)."""
    sep = ";"  # 윈도우 add-data 구분자
    out = ["--distpath", str(ROOT / "dist" / "onedir"), "--workpath", str(ROOT / "build" / "onedir")] \
        if mode == "onedir" else []
    return [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", f"--{mode}", *out,
            "--windowed", "--name", EXE_NAME, "--icon", str(ROOT / "icon.ico"),
            "--add-data", f"{ROOT / 'icon.png'}{sep}.",
            *(["--add-binary", f"{vendor / 'ffmpeg.exe'}{sep}.",
               "--add-binary", f"{vendor / 'ffprobe.exe'}{sep}.",
               "--add-data", f"{vendor / 'LICENSE.txt'}{sep}ffmpeg-license",
               "--add-data", f"{vendor / 'FFMPEG-NOTICE.txt'}{sep}ffmpeg-license"] if vendor else []),
            "--add-data", f"{ROOT / 'LICENSES.md'}{sep}.",
            "--add-data", f"{ROOT / 'fonts'}{sep}fonts",  # Pretendard (OFL) - 프로그램 안에서만 등록
            "--add-data", f"{ROOT / 'browser-extension'}{sep}browser-extension",  # 크롬·엣지 확장 (설치 안내 창에서 복사)
            "--collect-submodules", "yt_dlp", "--collect-submodules", "PIL",
            "--hidden-import", "updater", "--hidden-import", "diagnostics",
            "--hidden-import", "fastdl", "--hidden-import", "sniff", "--hidden-import", "mserec",
            "--hidden-import", "ffmpeg_fetch", "--hidden-import", "widgets", "--hidden-import", "bridge",
            "--hidden-import", "ytdlp_update", "--hidden-import", "_build_info",
            "--version-file", str(ROOT / "version_info.txt"),
            str(ROOT / "gui.py")]


def build_installer(version, vendor=None):
    """onedir 빌드 + Inno Setup → dist/video-downloader-setup.exe. 반환: 설치 파일 경로."""
    subprocess.check_call(pyinstaller_args("onedir", vendor), cwd=ROOT)
    src = ROOT / "dist" / "onedir" / EXE_NAME
    if not (src / f"{EXE_NAME}.exe").is_file():
        raise SystemExit("폴더형 빌드 실패: dist/onedir를 확인하세요.")
    iscc = find_iscc()
    if not iscc:
        raise SystemExit("Inno Setup(ISCC.exe)을 찾지 못했습니다. https://jrsoftware.org/isdl.php 에서 설치하세요.")
    subprocess.check_call([iscc, f"/DAppVersion={version}", f"/DSourceDir={src}", str(ROOT / "installer.iss")],
                          cwd=ROOT)
    setup = ROOT / "dist" / SETUP_ASSET
    if not setup.is_file() or setup.stat().st_size < 5 * 1024 * 1024:
        raise SystemExit("설치 프로그램 생성 실패: dist/video-downloader-setup.exe가 없습니다.")
    return setup


def write_build_info():
    """exe에 넣을 빌드 정보: 묶은 yt-dlp 버전(자동 업데이트 비교용), 앱 업데이트 기본 주소.
    GitHub Actions에서 빌드하면 그 저장소의 최신 릴리스 매니페스트를 기본 주소로 쓴다."""
    try:
        from importlib.metadata import version
        ytv = version("yt-dlp")
    except Exception:
        ytv = ""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    url = f"https://github.com/{repo}/releases/latest/download/update-manifest.json" if repo else ""
    (ROOT / "_build_info.py").write_text(
        "# build_exe.py가 만든 파일 (직접 고치지 마세요)\n"
        f"YTDLP_VERSION = {ytv!r}\nUPDATE_MANIFEST_URL = {url!r}\n", encoding="utf-8")
    print(f"빌드 정보: yt-dlp {ytv or '미상'}, 업데이트 주소 {url or '없음(고급 설정에서 지정)'}")


def main():
    for _s in (sys.stdout, sys.stderr):  # 한글을 못 쓰는 콘솔(영문 윈도우·CI)에서 멈추지 않게
        try:
            _s.reconfigure(errors="replace")
        except Exception:
            pass
    if sys.platform != "win32":
        print("이 스크립트는 윈도우에서 실행해야 합니다. PyInstaller는 크로스 컴파일을 지원하지 않습니다.")
        print("GitHub Actions 워크플로(.github/workflows/build-exe.yml)로 windows 러너에서 빌드하세요.")
        if "--fetch-ffmpeg-only" in sys.argv:
            fetch_ffmpeg(); print("ffmpeg 번들 준비 완료:", VENDOR); return 0
        return 1
    with_ff = "--with-ffmpeg" in sys.argv
    vendor = fetch_ffmpeg() if with_ff else None
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--upgrade",
                           "yt-dlp>=2025.01.01", "pyinstaller>=6,<7", "pillow>=10", "mutagen>=1.47"])
    write_build_info()
    subprocess.check_call(pyinstaller_args("onefile", vendor), cwd=ROOT)
    exe = ROOT / "dist" / f"{EXE_NAME}.exe"
    if not exe.is_file():
        raise SystemExit("exe 생성 실패: dist 폴더를 확인하세요.")
    sys.path.insert(0, str(ROOT))
    import core
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    # 릴리스 첨부 파일 이름은 영문으로 (GitHub가 한글 파일명을 바꿔 버린다)
    shutil.copyfile(exe, ROOT / "dist" / RELEASE_ASSET)
    manifest = {"version": core.VERSION,
                "url": (f"https://github.com/{repo}/releases/download/v{core.VERSION}/{RELEASE_ASSET}"
                        if repo else f"https://example.com/releases/{RELEASE_ASSET}"),
                "sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
                "size": exe.stat().st_size,
                "notes": f"v{core.VERSION} 릴리스"}
    if "--installer" in sys.argv:
        setup = build_installer(core.VERSION, vendor)
        manifest["installer"] = {
            "url": (f"https://github.com/{repo}/releases/download/v{core.VERSION}/{SETUP_ASSET}"
                    if repo else f"https://example.com/releases/{SETUP_ASSET}"),
            "sha256": hashlib.sha256(setup.read_bytes()).hexdigest(),
            "size": setup.stat().st_size}
        print(f"설치 프로그램: {setup} ({setup.stat().st_size:,} bytes)")
    (ROOT / "dist" / "update-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n완료: {exe} ({exe.stat().st_size:,} bytes)")
    if with_ff:
        print("이 exe 하나만 복사하면 됩니다. ffmpeg/yt-dlp/Pillow가 안에 들어 있습니다(실행이 느림).")
    else:
        print("이 exe 하나만 복사하면 됩니다. ffmpeg는 처음 실행 때 한 번 받습니다(약 100MB).")
    print("dist/update-manifest.json의 url을 실제 배포 주소로 바꿔 올리면 자동 업데이트가 동작합니다.")
    print("주의: 코드 서명이 없어 처음 실행 시 SmartScreen 경고가 뜰 수 있습니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
