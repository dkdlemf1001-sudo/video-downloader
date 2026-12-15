"""ffmpeg를 처음 한 번만 내려받아 프로그램 폴더(~/.video-downloader/ffmpeg)에 둔다 (v2.3.2).

exe 하나(onefile)에 ffmpeg·ffprobe(약 280MB)를 넣으면, 실행할 때마다 그 전부를 임시 폴더에
풀고 백신이 검사해서 창이 수십 초 늦게 뜬다. 그래서 exe에는 넣지 않고, 윈도우에서 ffmpeg가
없으면 처음 실행 때 한 번만 받는다.
- 출처: BtbN FFmpeg-Builds 공식 GitHub 릴리스(LGPL 빌드, build_exe.py와 같은 것)
- 검증: 같은 릴리스의 checksums.sha256과 sha256이 맞아야 쓴다. 실행 파일 형식(MZ)도 확인
- 설치: 임시 폴더에 풀고 검증한 뒤 한 번에 바꿔 넣는다(중간에 꺼져도 반쯤 깨진 ffmpeg가 남지 않음)
- 네트워크는 core._urlopen(프록시·차단 규칙)만 쓴다
"""
import hashlib
import os
import re
import shutil
import sys
import threading
import time
import zipfile
from pathlib import Path

import core

BASE = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
ZIP = "ffmpeg-master-latest-win64-lgpl.zip"
MAX_ZIP = 500 * 1024 * 1024
_lock = threading.Lock()
_busy = threading.Event()
_last = {"pct": None, "error": ""}


def target_dir() -> Path:
    return core.APP_DIR / "ffmpeg"


def _valid_pe(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return p.stat().st_size > 10 * 1024 * 1024 and f.read(2) == b"MZ"
    except OSError:
        return False


def installed(d: Path = None) -> bool:
    d = d or target_dir()
    return _valid_pe(d / "ffmpeg.exe") and _valid_pe(d / "ffprobe.exe")


def needed() -> bool:
    """윈도우인데 쓸 수 있는 ffmpeg가 하나도 없을 때만 받는다."""
    return sys.platform == "win32" and not core.ffmpeg_path()


def busy() -> bool:
    return _busy.is_set()


def wait(cancel_flag=None, timeout=900, on_status=None) -> bool:
    """백그라운드로 받는 중이면 끝날 때까지 기다린다(다운로드 시작 전에). 취소되면 False."""
    if not _busy.is_set():
        return True
    if on_status:
        on_status("ffmpeg를 준비하는 중이라 끝나면 바로 시작합니다(처음 한 번만)...")
    end = time.monotonic() + timeout
    while _busy.is_set() and time.monotonic() < end:
        if cancel_flag and cancel_flag():
            return False
        time.sleep(0.3)
    return True


def _sha_for(sums_text):
    for line in sums_text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == ZIP and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    return None


def _open(url, proxy, cancel_flag):
    import urllib.request
    req = urllib.request.Request(url, headers={**core.UA, "Accept-Encoding": "identity"})
    return core._urlopen(req, timeout=60, proxy=proxy, cancel_flag=cancel_flag)


def ensure(settings=None, on_progress=None, cancel_flag=None, force=False):
    """ffmpeg가 없으면 받아서 설치한다(윈도우용 빌드). 반환 (성공 여부, 사람용 문장)."""
    if not force and (installed() or core.ffmpeg_path()):
        return True, "ffmpeg가 이미 있습니다."
    settings = core.validate_settings(settings or {})
    proxy = settings.get("proxy", "")
    with _lock:
        if installed() and not force:
            return True, "ffmpeg가 이미 있습니다."
        _busy.set()
        d = target_dir()
        d.parent.mkdir(parents=True, exist_ok=True)
        part = d.parent / f"ffmpeg-download-{os.getpid()}.part"
        stage = d.parent / f"ffmpeg-new-{os.getpid()}"
        try:
            with _open(BASE + "checksums.sha256", proxy, cancel_flag) as r:
                want = _sha_for(r.read(256 * 1024).decode("utf-8", "replace"))
            if not want:
                raise RuntimeError("ffmpeg 공식 해시 목록에서 항목을 찾지 못해 받지 않았습니다.")
            ok_disk, msg = core.check_disk(str(d.parent), need_bytes=600 * 1024 * 1024)
            if not ok_disk:
                raise RuntimeError(msg)
            h = hashlib.sha256()
            got, last = 0, 0.0
            with _open(BASE + ZIP, proxy, cancel_flag) as r, open(part, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0) or None
                while True:
                    if cancel_flag and cancel_flag():
                        raise core.Cancelled()
                    chunk = r.read(512 * 1024)
                    if not chunk:
                        break
                    got += len(chunk)
                    if got > MAX_ZIP:
                        raise RuntimeError("ffmpeg 파일이 예상보다 커서 중단했습니다.")
                    h.update(chunk)
                    f.write(chunk)
                    now = time.monotonic()
                    if on_progress and now - last > 0.5:
                        last = now
                        _last["pct"] = (got / total * 100) if total else None
                        on_progress(got, total)
            if h.hexdigest() != want:
                raise RuntimeError("받은 ffmpeg의 해시가 공식 목록과 달라 버렸습니다.")
            shutil.rmtree(stage, ignore_errors=True)
            stage.mkdir(parents=True)
            wanted = {"ffmpeg.exe": None, "ffprobe.exe": None, "LICENSE.txt": None}
            with zipfile.ZipFile(part) as z:
                for name in z.namelist():
                    norm = name.replace("\\", "/")
                    base = norm.rsplit("/", 1)[-1]
                    if base in ("ffmpeg.exe", "ffprobe.exe") and "/bin/" in norm:
                        wanted[base] = name
                    elif base == "LICENSE.txt" and wanted[base] is None:
                        wanted[base] = name
                if wanted["ffmpeg.exe"] is None or wanted["ffprobe.exe"] is None:
                    raise RuntimeError("받은 ffmpeg 압축 파일에 ffmpeg.exe/ffprobe.exe가 없습니다.")
                for base, name in wanted.items():
                    if name is None:
                        continue
                    with z.open(name) as src, open(stage / base, "wb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 512)
            if not installed(stage):
                raise RuntimeError("받은 ffmpeg 실행 파일 형식이 올바르지 않습니다.")
            (stage / "FFMPEG-NOTICE.txt").write_text(
                "이 폴더의 FFmpeg(LGPLv3, BtbN 빌드)는 영상 다운로드 로더가 처음 실행 때 받은 것입니다.\n"
                f"출처: {BASE}{ZIP}\n소스: https://ffmpeg.org/download.html / "
                "https://github.com/BtbN/FFmpeg-Builds\n라이선스 전문은 LICENSE.txt를 보세요.\n", encoding="utf-8")
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
            os.replace(stage, d)
            _last["error"] = ""
            core.log(f"ffmpeg 준비 완료: {d}")
            return True, "ffmpeg를 준비했습니다."
        except core.Cancelled:
            return False, "취소됨"
        except Exception as e:
            msg = str(e) if isinstance(e, RuntimeError) else core.translate_error(e)
            _last["error"] = msg
            core.log(f"ffmpeg 받기 실패: {msg}", level="WARN")
            return False, f"ffmpeg를 받지 못했습니다: {msg}"
        finally:
            try:
                part.unlink()
            except OSError:
                pass
            shutil.rmtree(stage, ignore_errors=True)
            _busy.clear()


def start_background(settings=None, on_progress=None, on_done=None):
    """필요하면 백그라운드로 받기 시작한다. 시작했으면 True."""
    if not needed() or _busy.is_set():
        return False
    _busy.set()  # 스레드가 뜨기 전에 다운로드가 시작돼도 기다리게

    def work():
        try:
            ok, msg = ensure(settings, on_progress)
        except Exception as e:  # 마지막 안전망
            ok, msg = False, f"ffmpeg를 받지 못했습니다: {e}"
        finally:
            _busy.clear()
        if on_done:
            on_done(ok, msg)
    threading.Thread(target=work, daemon=True, name="ffmpeg-fetch").start()
    return True
