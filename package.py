"""최종 zip 재생성: 한글 파일명 UTF-8 플래그 보장 + 검증."""
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent
OUT = ROOT.parent.parent / "your_files" / "video-downloader-final.zip"
FILES = ["core.py","gui.py","downloader.py","updater.py","diagnostics.py","fastdl.py","sniff.py","mserec.py","ffmpeg_fetch.py","widgets.py","bridge.py","installer.iss","ytdlp_update.py","build_exe.py","tests.py","README.md","PRODUCT_SPEC.md","WINDOWS_CHECKLIST.md","SUMMARY.md","PROGRESS.md",
         "DECISIONS.md","KNOWN_ISSUES.md","CHANGELOG.md","LICENSES.md","screenshot.png",
         "icon.ico","icon.png","version_info.txt","package.py",
         "로더실행.bat","실행.bat","ffmpeg설치.bat","exe빌드.bat",
         ".github/workflows/build-exe.yml","update-manifest.example.json",
         "fonts/Pretendard-Regular.ttf","fonts/Pretendard-SemiBold.ttf","fonts/Pretendard-Bold.ttf","fonts/OFL.txt",
         "browser-extension/manifest.json","browser-extension/background.js","browser-extension/popup.html",
         "browser-extension/popup.css","browser-extension/popup.js","browser-extension/icons/icon16.png",
         "browser-extension/icons/icon32.png","browser-extension/icons/icon48.png","browser-extension/icons/icon128.png"]

def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for name in FILES:
            z.write(ROOT / name, f"video-downloader/{name}")
    with zipfile.ZipFile(OUT) as z:
        bad = [i.filename for i in z.infolist()
               if any(ord(c) > 127 for c in i.filename) and not (i.flag_bits & 0x800)]
        assert not bad, f"UTF-8 플래그 누락: {bad}"
        print(f"{OUT} ({OUT.stat().st_size:,} bytes, {len(z.infolist())} files, UTF-8 플래그 OK)")

if __name__ == "__main__":
    main()
