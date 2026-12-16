"""영상 다운로더 핵심 로직 (GUI/CLI 공용, 단위 테스트 가능)"""
import contextlib, json, math, re, shutil, socket, threading, time, unicodedata, urllib.error, urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlparse
import base64, ipaddress, os, sys

VERSION = "2.5.0"

def ffmpeg_hint() -> str:
    """exe(frozen)만 복사한 사용자에게 없는 bat 파일을 안내하지 않는다.
    exe에는 ffmpeg가 번들되므로, frozen에서 못 찾으면 설치가 깨진 것이다."""
    import sys
    if getattr(sys, "frozen", False):
        return "프로그램에 포함된 ffmpeg를 찾지 못했습니다. exe를 다시 내려받아 실행해 보세요."
    return "'ffmpeg설치.bat'을 실행한 뒤 다시 시도하세요."

def _bundled_tool_dirs():
    """번들 도구(ffmpeg/ffprobe)를 찾을 폴더들. PyInstaller onefile은
    sys._MEIPASS(임시 추출 폴더), onedir/수동 배치는 exe 옆 폴더를 본다."""
    import sys
    dirs = []
    env = os.environ.get("VIDEO_DOWNLOADER_FFMPEG_DIR")
    if env:
        dirs.append(Path(env))
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        dirs += [Path(meipass), Path(meipass) / "ffmpeg" / "bin"]
    if getattr(sys, "frozen", False):  # 스크립트 실행 시 python 폴더의 ffmpeg를 번들로 오인하지 않는다
        exe_dir = Path(sys.executable).resolve().parent
        dirs += [exe_dir, exe_dir / "ffmpeg" / "bin"]
    here = Path(__file__).resolve().parent
    dirs += [here, here / "ffmpeg" / "bin"]
    seen, out = set(), []
    for d in dirs:
        if str(d) not in seen:
            seen.add(str(d)); out.append(d)
    return out

def bundled_tool_path(name: str):
    """번들된 실행 파일 경로. 없으면 None. PATH보다 우선한다."""
    names = [name + ".exe", name] if os.name == "nt" else [name, name + ".exe"]
    for d in _bundled_tool_dirs():
        for n in names:
            cand = d / n
            try:
                if cand.is_file():
                    return str(cand)
            except OSError:
                continue
    return None

def fetched_tool_path(name: str):
    """처음 실행 때 받아 둔 ffmpeg/ffprobe(~/.video-downloader/ffmpeg, 윈도우). 없으면 None."""
    if os.name != "nt":
        return None
    p = APP_DIR / "ffmpeg" / f"{name}.exe"
    try:
        return str(p) if p.is_file() and p.stat().st_size > 10 * 1024 * 1024 else None
    except OSError:
        return None

def ffmpeg_path():
    """사용할 ffmpeg 경로: 번들 → 처음 실행 때 받아 둔 것 → PATH."""
    return bundled_tool_path("ffmpeg") or fetched_tool_path("ffmpeg") or shutil.which("ffmpeg")

def ffprobe_path():
    bundled = bundled_tool_path("ffprobe") or fetched_tool_path("ffprobe")
    if bundled:
        return bundled
    ff = ffmpeg_path()  # ffmpeg 옆의 ffprobe를 PATH보다 먼저 본다
    if ff:
        sibling = Path(ff).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if sibling.is_file():
            return str(sibling)
    return shutil.which("ffprobe")

def is_bundled_ffmpeg() -> bool:
    return bundled_tool_path("ffmpeg") is not None

SETTINGS_SCHEMA_VERSION = 1
APP_DIR = Path.home() / ".video-downloader"
SETTINGS_FILE = APP_DIR / "settings.json"
LOG_FILE = APP_DIR / "downloader.log"
DEFAULT_OUT = Path.home() / "Downloads" / "video-downloader"
DEFAULT_MUSIC_OUT = Path.home() / "Music" / "video-downloader"   # 음악 탭 기본 저장 폴더 (v2.4)

def _probe_beside(ffmpeg) -> bool:
    """yt-dlp는 ffmpeg_location 폴더에서 ffprobe를 찾는다: PATH의 다른 ffprobe는 쓰지 않는다."""
    try:
        ff = ffmpeg if isinstance(ffmpeg, str) else ffmpeg_path()  # build_opts는 있음/없음(bool)만 넘긴다
        if not ff:
            return False
        p = Path(ff)
        d = p if p.is_dir() else p.parent
        return (d / ("ffprobe.exe" if os.name == "nt" else "ffprobe")).is_file()
    except Exception:
        return False

def _has_mutagen() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("mutagen") is not None
    except Exception:
        return False

def music_out_dir(settings) -> str:
    md = str((settings or {}).get("music_dir") or "").strip()
    return md or str(DEFAULT_MUSIC_OUT)

def job_settings_for_mode(settings) -> dict:
    """화면 탭(영상/음악)에 맞춰 작업 설정을 만든다. 음악: 음원만, 음악 폴더, 커버·곡 정보."""
    st = dict(settings)
    if st.get("mode") == "music":
        st.update({"audio_only": True, "format": st.get("music_format") or "mp3",
                   "out_dir": music_out_dir(st), "embed_cover": bool(st.get("music_cover", True)),
                   "add_metadata": bool(st.get("music_tags", True)), "subtitles": False})
    else:
        st.update({"audio_only": False, "embed_cover": False, "add_metadata": False})
        if st.get("format") not in VIDEO_FORMATS:
            st["format"] = "mp4"
    return st
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}

DEFAULT_SETTINGS = {
    "out_dir": str(DEFAULT_OUT), "quality": "최고화질", "audio_only": False,
    "cookies": "chrome", "playlist": False, "subtitles": False,
    "clipboard_watch": True, "topmost": True, "format": "mp4", "playlist_limit": 0, "thumbnail": False, "open_when_done": False,
    "large_font": False, "speed_limit_kbps": 0, "proxy": "", "cookie_file": "", "embed_chapters": False,
    "window_width": 0, "window_height": 0, "window_x": None, "window_y": None,
    "window_maximized": False, "update_manifest_url": "", "connections": 0,
    "referer": "",  # 항목별(영상 찾기 결과): 영상을 실은 페이지 주소. 기본 설정에는 쓰지 않는다
    "title_hint": "",  # 항목별: 직접 찾은 영상(index.m3u8 등)의 파일 이름으로 쓸 페이지 제목
    "filename_style": "title",  # title=제목만, title_date=제목 (날짜), title_id=제목 [영상ID]
    "ytdlp_auto_update": True,  # 하루 한 번 yt-dlp 새 버전 확인·내려받기
    "auto_preview": True,  # 주소를 넣으면 자동으로 영상 정보 확인 (받는 중이 아닐 때만)
    "record_fallback": True,  # 주소를 못 찾거나 받을 수 없으면 재생하면서 받기(재생 녹화, DRM 제외)
    # 아래는 항목별(브라우저로 찾은 영상): 기본 설정에는 쓰지 않는다
    "req_headers": {},  # 브라우저가 그 영상을 받을 때 실제로 보낸 헤더(토큰·Origin·User-Agent 등)
    "page_url": "",  # 영상을 찾은 페이지. 받은 주소가 만료되면 이 페이지를 다시 열어 찾는다
    "capture": "",  # "record" = 주소 대신 재생 녹화로 받는 항목
    "app_profile": False,  # 브라우저 창 찾기(로그인·사람 확인 통과)에서 쓴 프로그램 전용 프로필을 쓴다
    # 음악 탭 (v2.4): 영상에서 음원만 뽑기
    "mode": "video",  # 화면 탭: video / music
    "music_format": "mp3", "audio_quality": "320", "music_dir": "",  # 빈 값 = 기본 음악 폴더
    "music_cover": True, "music_tags": True,  # 앨범 커버(썸네일) 넣기, 곡 정보(제목·가수) 넣기
    "add_metadata": False, "embed_cover": False,  # 항목별: 위 두 설정이 실제 작업에 적용된 값
    "auto_find": True,  # 받기에 실패하면 자동으로 사이트에서 영상 찾아 받기
    "theme": "light", "accent": "blue",  # 화면: 밝게/어둡게 × 포인트 색 (2.4.2)
    "schema_version": SETTINGS_SCHEMA_VERSION,
}
VIDEO_FORMATS = ("mp4", "webm", "mkv")
AUDIO_FORMATS = ("mp3", "m4a", "opus", "flac", "wav")   # 음악 탭 (v2.4)
FORMATS = list(VIDEO_FORMATS + AUDIO_FORMATS)
AUDIO_QUALITIES = ("320", "256", "192", "128", "best")    # kbps, best=원본 그대로(가능하면 다시 인코딩 안 함)
MAX_CONNECTIONS = 16
AUTO_FRAGMENT_CONNECTIONS = 8   # HLS/DASH 조각 동시 다운로드 (자동)
AUTO_HTTP_CONNECTIONS = 4       # 직접 파일(mp4, 유튜브 DASH 등) 나눠 받기 연결 수 (자동)
COOKIE_SOURCES = ["chrome", "edge", "firefox", "none"]
_BOOL_KEYS = ("audio_only", "playlist", "subtitles", "clipboard_watch", "topmost", "thumbnail", "open_when_done", "large_font", "embed_chapters", "window_maximized", "ytdlp_auto_update", "auto_preview", "record_fallback", "app_profile", "music_cover", "music_tags", "add_metadata", "embed_cover", "auto_find")
FILENAME_STYLES = {"title": "제목만", "title_date": "제목 (올린 날짜)", "title_id": "제목 [영상 ID]"}
SESSION_DIR = APP_DIR / "sessions"          # 브라우저로 찾은 영상용 쿠키 파일(3일 뒤 정리)
BROWSER_PROFILE = APP_DIR / "browser-profile"  # 브라우저 창 찾기 전용 프로필(평소 브라우저와 분리)

_REQ_DROP = {"host", "connection", "content-length", "accept-encoding", "range", "cookie", "if-range",
             "if-none-match", "if-modified-since", "upgrade-insecure-requests", "priority", "pragma",
             "cache-control", "te", "transfer-encoding", "keep-alive", "proxy-authorization",
             "proxy-connection", "upgrade", "expect", "dnt", "content-type"}
_REQ_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$%&'*+.^_`|~-]{0,63}$")
def _clean_req_headers(h) -> dict:
    """항목별 요청 헤더 검증. 연결·압축·Range·쿠키·브라우저 내부 헤더는 받지 않는다
    (쿠키는 쿠키 파일로). 이름은 토큰 문자만, 값은 줄바꿈 없이 4096자까지, 최대 24개."""
    out = {}
    if not isinstance(h, dict):
        return out
    for k, v in h.items():
        if not isinstance(k, str) or not isinstance(v, (str, int, float)) or isinstance(v, bool):
            continue
        v = str(v)
        lk = k.lower()
        if lk.startswith((":", "sec-")) or lk in _REQ_DROP or not _REQ_NAME.match(k):
            continue
        if len(v) > 4096 or re.search(r"[\r\n\x00]", v):
            continue
        out["-".join(p[:1].upper() + p[1:] for p in lk.split("-"))] = v
        if len(out) >= 24:
            break
    return out

def write_session_cookies(cookies) -> str:
    """브라우저 찾기에서 받은 쿠키(DevTools 형식)를 Netscape 쿠키 파일로 저장. 없으면 ""."""
    lines = []
    for c in (cookies or [])[:300]:
        if not isinstance(c, dict):
            continue
        name, value, dom = str(c.get("name") or ""), str(c.get("value") or ""), str(c.get("domain") or "")
        if not name or not dom or re.search(r"[\t\r\n\x00]", name + value + dom + str(c.get("path") or "")):
            continue
        exp = c.get("expires")
        exp = int(exp) if isinstance(exp, (int, float)) and not c.get("session") and exp > 0 else 0
        sub = "TRUE" if dom.startswith(".") else "FALSE"
        pre = "#HttpOnly_" if c.get("httpOnly") else ""
        lines.append(f"{pre}{dom}\t{sub}\t{c.get('path') or '/'}\t{'TRUE' if c.get('secure') else 'FALSE'}"
                     f"\t{exp}\t{name}\t{value}")
    if not lines:
        return ""
    try:
        SESSION_DIR.mkdir(parents=True, exist_ok=True)
        now = time.time()
        for old in SESSION_DIR.glob("ck-*.txt"):  # 오래된 세션 쿠키 정리
            try:
                if now - old.stat().st_mtime > 3 * 86400:
                    old.unlink()
            except OSError:
                pass
        import secrets as _sec
        fp = SESSION_DIR / f"ck-{_sec.token_hex(8)}.txt"
        fd = os.open(str(fp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("# Netscape HTTP Cookie File\n" + "\n".join(lines) + "\n")
        return str(fp)
    except OSError as e:
        log(f"세션 쿠키 저장 실패: {e}", level="WARN")
        return ""

def sniff_item_settings(it, res, page_url, app_profile=False, cookie_file=None) -> dict:
    """브라우저로 찾은 영상 하나를 받을 때 쓸 항목별 설정."""
    hdr = _clean_req_headers(it.get("headers") or {})
    extra = {"referer": hdr.pop("Referer", "") or it.get("referer") or res.get("final_url") or page_url,
             "req_headers": hdr, "page_url": page_url, "app_profile": bool(app_profile)}
    ck = write_session_cookies(res.get("cookies")) if cookie_file is None else cookie_file
    if ck:
        extra["cookie_file"] = ck
    return extra

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
def sanitize_text(v) -> str:
    """화면/터미널 출력용: 제어문자·이스케이프 제거 (기록 파일 수동 편집 등)"""
    return _CONTROL_RE.sub(" ", str(v).encode("utf-8","ignore").decode("utf-8","ignore")).replace("\r", " ").replace("\n", " ").replace("\t", " ")
def _clean_str(v):
    """서로게이트·제어문자 제거 (손상 설정/클립보드 입력 크래시·터미널 이스케이프 방지).
    널바이트가 경로에 남으면 Path.mkdir이 영문 ValueError로 죽는다 (37회차 재현)."""
    return _CONTROL_RE.sub("", str(v).encode("utf-8", "ignore").decode("utf-8", "ignore"))

def _valid_choice(raw, key, choices, default):
    v = raw.get(key)
    if isinstance(v, str):
        norm = v.strip().casefold()
        for ch in choices:
            if ch.casefold() == norm:
                return ch
    return default

def _valid_int(raw, key, cap):
    v = raw.get(key, 0)
    if type(v) is int:
        return max(0, min(v, cap))
    if isinstance(v, float) and math.isfinite(v) and v == int(v):
        return max(0, min(int(v), cap))
    if isinstance(v, str) and len(v.strip()) <= 12 and v.strip().lstrip("-").isdigit():
        return max(0, min(int(v.strip()), cap))
    return 0

def validate_settings(raw) -> dict:
    """손상/구버전 설정을 안전한 값으로 교정 (크래시 방지, 마이그레이션)"""
    s = dict(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return s
    if isinstance(raw.get("out_dir"), str) and _clean_str(raw["out_dir"]).strip():
        cleaned = _clean_str(raw["out_dir"].strip())
        if len(cleaned) > 1024:
            cleaned = ""  # 잘라서 엉뚱한 폴더가 되는 것보다 기본값으로 (45회차)
        if cleaned.strip():
            s["out_dir"] = os.path.abspath(Path(os.path.expandvars(cleaned)).expanduser())
    if isinstance(raw.get("music_dir"), str) and _clean_str(raw["music_dir"]).strip():
        _md = _clean_str(raw["music_dir"].strip())
        if len(_md) <= 1024:
            s["music_dir"] = os.path.abspath(Path(os.path.expandvars(_md)).expanduser())
    s["mode"] = "music" if raw.get("mode") == "music" else "video"
    s["theme"] = raw.get("theme") if raw.get("theme") in ("light", "dark") else "light"
    s["accent"] = raw.get("accent") if raw.get("accent") in ("blue", "purple", "teal", "orange", "pink") else "blue"
    s["music_format"] = _valid_choice(raw, "music_format", list(AUDIO_FORMATS), s["music_format"])
    if "mode" not in raw and (raw.get("audio_only") in (True, "true", "1") or raw.get("format") in AUDIO_FORMATS):
        # 2.3 이전 '소리만' 설정 → 음악 탭으로 옮긴다
        s["mode"] = "music"
        if raw.get("format") in AUDIO_FORMATS and "music_format" not in raw:
            s["music_format"] = raw["format"]
    s["audio_quality"] = _valid_choice(raw, "audio_quality", list(AUDIO_QUALITIES), s["audio_quality"])
    s["quality"] = _valid_choice(raw, "quality", QUALITIES, s["quality"])
    s["format"] = _valid_choice(raw, "format", FORMATS, s["format"])
    s["cookies"] = _valid_choice(raw, "cookies", COOKIE_SOURCES, "none" if "cookies" in raw else s["cookies"])  # 모르는 값은 쿠키 켜짐으로 뒤집지 않음
    for k in _BOOL_KEYS:
        v = raw.get(k)
        if isinstance(v, bool):
            s[k] = v
        elif isinstance(v, str) and v.strip().casefold() in ("true", "false", "1", "0"):
            s[k] = v.strip().casefold() in ("true", "1")
        elif type(v) is int and v in (0, 1):
            s[k] = bool(v)
    s["playlist_limit"] = _valid_int(raw, "playlist_limit", 1000)
    s["window_width"] = _valid_int(raw, "window_width", 10000)
    s["window_height"] = _valid_int(raw, "window_height", 10000)
    for _k in ("window_x", "window_y"):  # 보조 모니터는 음수 좌표일 수 있어 부호 허용, 없으면 None
        _v = raw.get(_k)
        if type(_v) is int and -20000 <= _v <= 20000:
            s[_k] = _v
        elif isinstance(_v, float) and math.isfinite(_v) and _v == int(_v) and -20000 <= _v <= 20000:
            s[_k] = int(_v)
        elif isinstance(_v, str) and len(_v.strip()) <= 7 and _v.strip().lstrip("-").isdigit() \
                and -20000 <= int(_v.strip()) <= 20000:
            s[_k] = int(_v.strip())
    s["speed_limit_kbps"] = _valid_int(raw, "speed_limit_kbps", 10**7)
    s["connections"] = _valid_int(raw, "connections", MAX_CONNECTIONS)  # 0 = 자동
    s["req_headers"] = _clean_req_headers(raw.get("req_headers"))
    _pu = raw.get("page_url")
    s["page_url"] = _pu.strip() if isinstance(_pu, str) and len(_pu) <= 4000 \
        and re.match(r"(?i)https?://[^\s/]+", _pu.strip()) and not re.search(r"[\r\n\x00]", _pu) else ""
    s["capture"] = "record" if raw.get("capture") == "record" else ""
    _fs = raw.get("filename_style")
    s["filename_style"] = _fs if isinstance(_fs, str) and _fs in FILENAME_STYLES else s["filename_style"]
    _th = raw.get("title_hint")
    if isinstance(_th, str):
        s["title_hint"] = re.sub(r"[\x00-\x1f\x7f]+", " ", _clean_str(_th)).strip()[:200]
    _ref = raw.get("referer")
    if isinstance(_ref, str):
        _ref = _clean_str(_ref.strip())
        s["referer"] = _ref if len(_ref) <= 2048 and re.match(r"(?i)https?://[^\s/]+", _ref) \
            and not re.search(r"[\r\n]", _ref) else ""
    for k in ("proxy", "cookie_file"):
        if k in raw and raw.get(k) is not None and not isinstance(raw.get(k), str):
            s[k] = "invalid://proxy-type" if k == "proxy" else ""
        elif isinstance(raw.get(k), str):
            v = _clean_str(raw[k].strip()).strip('"') if k == "cookie_file" else _clean_str(raw[k].strip())  # 윈도우 "경로로 복사" 따옴표 제거
            if len(v) > 2048:
                # 자르면 엉뚱한 파일/프록시가 된다. 쿠키는 비우고, 프록시는
                # 검증에서 명시 오류가 나는 값으로 바꿔 조용히 직접 접속하지 않게 한다.
                v = "" if k == "cookie_file" else "invalid://proxy-too-long"
            s[k] = os.path.abspath(Path(os.path.expandvars(v)).expanduser()) if k == "cookie_file" and v else v
    if isinstance(raw.get("update_manifest_url"), str):
        v = _clean_str(raw["update_manifest_url"].strip())
        s["update_manifest_url"] = v if len(v) <= 2048 else ""
    # 스키마 버전: 구버전 파일은 현재 버전으로 마이그레이션 표시.
    # 미래 버전 파일이어도 아는 키만 읽고 나머지는 save_settings가 보존한다.
    s["schema_version"] = SETTINGS_SCHEMA_VERSION
    return s  # 잘못된 프록시는 조용히 지우지 않는다 (직접 접속으로 새는 것 방지). build_opts에서 명시 오류
QUALITIES = ["최고화질", "1080p", "720p", "480p", "360p"]

_lock_local = threading.local()

@contextlib.contextmanager
def _file_lock(name, timeout=5.0):
    """프로세스 간 파일 락. 반환값(yield)이 False면 락을 못 잡은 것.

    42회차까지는 락 실패 시 락 없이 진행해, GUI+CLI 동시 실행에서
    기록/설정이 조용히 유실·덮어써질 수 있었다. 이제 호출 쪽이
    락 실패를 알고 쓰기를 포기/재시도할 수 있게 bool을 넘긴다.
    msvcrt LK_LOCK은 10초 뒤 예외를 던지므로 LK_NBLCK로 직접 재시도한다."""
    held = getattr(_lock_local, "held", None)
    if held is None:
        held = _lock_local.held = {}
    if held.get(name):
        # 같은 스레드 재진입(예: download_one 락 안에서 m3u8 폴백이 같은 락 재요청)은
        # 자기 락에 걸려 항상 실패하던 버그. 이미 잡은 락으로 간주한다.
        held[name] += 1
        try:
            yield True
        finally:
            held[name] -= 1
        return
    fh = None
    acquired = False
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        fh = open(APP_DIR / name, "a+")  # noqa: SIM115 락 유지 위해 핸들을 열어 둠
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                try:
                    import fcntl; fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except ImportError:
                    import msvcrt; fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
    except Exception:
        acquired = False
    if acquired:
        held[name] = 1
    try:
        yield acquired
    finally:
        held.pop(name, None)
        if fh is not None:
            if acquired:
                try:
                    try:
                        import fcntl; fcntl.flock(fh, fcntl.LOCK_UN)
                    except ImportError:
                        import msvcrt; fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except Exception:
                    pass
            fh.close()

def _atomic_write_json(path, data, compact=False):
    # 예측 가능한 tmp 이름이면 심볼릭 링크를 미리 심어 밖 파일을 덮을 수 있다.
    # 무작위 이름 + O_EXCL로 만들고 권한 0600 (프록시 비밀번호 등 보호).
    import secrets as _secrets
    if path.is_symlink():  # 링크를 끊지 않고 실제 대상에 쓴다 (62회차)
        with contextlib.suppress(Exception):
            path = path.resolve()
    tmp = None
    try:
        for _ in range(10):
            cand = path.with_name(f"{path.name}.{_secrets.token_hex(8)}.tmp")
            try:
                fd = os.open(cand, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                tmp = cand
                break
            except FileExistsError:
                continue
        if tmp is None:
            raise OSError("임시 파일을 만들 수 없습니다")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            text = json.dumps(data, ensure_ascii=False, separators=(",", ":") if compact else None, indent=None if compact else 2)
            f.write(text.encode("utf-8", "ignore").decode("utf-8"))  # 서로게이트로 전체 저장 동결 방지
            f.flush(); os.fsync(f.fileno())  # 정전 시 빈 파일로 교체되는 것 방지
        for attempt in range(10):  # 윈도우에서는 대상이 열려 있으면 교체가 실패한다
            try:
                tmp.replace(path); break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.1)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    try:  # 디렉터리 항목까지 동기화 (지원 플랫폼만)
        dfd = os.open(path.parent, os.O_RDONLY)
        try: os.fsync(dfd)
        finally: os.close(dfd)
    except Exception:
        pass

def _quarantine(path, stem):
    """손상 파일을 고유 이름으로 격리 (같은 초에 두 번 손상돼도 덮지 않음)"""
    try:
        base = f"{stem}.corrupt-{datetime.now():%Y%m%d-%H%M%S-%f}"
        dest = path.with_name(base + path.suffix)
        for i in range(2, 100):
            if not dest.exists() and not dest.is_symlink():
                break
            dest = path.with_name(f"{base}-{i}{path.suffix}")
        path.replace(dest)
        with contextlib.suppress(Exception):
            _prune_app_files(protect=[dest])
        return dest
    except Exception:
        return None

def _loads_loose(raw: bytes):
    """utf-8-sig 우선, 메모장 ANSI(cp949)·Unicode(utf-16/32) 저장본도 읽는다."""
    if raw[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"):
        return json.loads(raw.decode("utf-32"))
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return json.loads(raw.decode("utf-16"))
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return json.loads(raw.decode("cp949"))

def load_settings_with_status():
    """(설정, 상태 ok/missing/transient/corrupt).

    일시 읽기 실패(백신 잠금 등)에 기본값을 돌려주면 프록시가 조용히
    꺼진 채 작업이 실행된다. 호출 쪽이 상태를 알고 중단/유지하게 한다.
    격리는 락 안에서 해, 그 사이 다른 인스턴스가 쓴 정상 파일을
    격리하는 경합을 막는다."""
    recovered = None
    with _file_lock("settings.lock", timeout=2.0) as locked:
        if not locked:
            # 락을 못 잡은 채 읽고 격리하면 다른 인스턴스의 정상 파일을 격리한다
            return dict(DEFAULT_SETTINGS), "transient"
        try:
            _st = SETTINGS_FILE.stat()
            if not __import__("stat").S_ISREG(_st.st_mode):
                return dict(DEFAULT_SETTINGS), "transient"  # FIFO 등에서 무한 대기 방지
            if _st.st_size > 1024 * 1024:
                raise ValueError("설정 파일이 비정상적으로 큼")
            _raw = SETTINGS_FILE.read_bytes()
            _parsed = _loads_loose(_raw)  # cp949·utf-16/32 메모장 저장본 포함 (62회차)
            if not isinstance(_parsed, dict) or not (set(_parsed) & set(DEFAULT_SETTINGS)):
                # []/숫자/미지 키만 있는 파일은 설정이 아니다. 기본값+ok로
                # 조용히 리셋하면 프록시·쿠키가 꺼진 채 실행된다 (57회차 A).
                raise ValueError("설정 형식이 아님")
            return validate_settings(_parsed), "ok"
        except FileNotFoundError:
            return dict(DEFAULT_SETTINGS), "missing"
        except OSError:
            return dict(DEFAULT_SETTINGS), "transient"
        except Exception:
            _quarantine(SETTINGS_FILE, "settings")
            try:
                for bak in sorted(APP_DIR.glob("settings-backup-*.json"), reverse=True):
                    try:
                        _raw_bak = _loads_loose(bak.read_bytes())
                        if not isinstance(_raw_bak, dict) or not (set(_raw_bak) & set(DEFAULT_SETTINGS)):
                            continue  # 설정이 아닌 백업은 건너뛰고 정상 구백업을 찾는다
                        recovered = validate_settings(_raw_bak)
                        break
                    except Exception:
                        continue
            except Exception:
                pass
    if recovered is not None:
        save_settings(recovered)
        log("설정 파일 손상: 백업에서 복구했습니다.")
        return recovered, "corrupt"
    return dict(DEFAULT_SETTINGS), "corrupt"

def load_settings() -> dict:
    return load_settings_with_status()[0]

def save_settings(s: dict, base: dict = None, replace_unknown: bool = False, timeout: float = 5.0, expected_current: dict = None, reason: list = None) -> bool:
    def _fail(msg):
        if reason is not None:
            reason.append(msg)
        return False
    """설정 저장. 성공하면 True.

    base(불러온 시점 설정)를 주면 base 대비 바뀐 키만 현재 파일에 병합한다.
    GUI가 켜져 있는 동안 CLI/다른 창이 바꾼 설정을, 종료 시 stale한
    전체 설정으로 되돌리는 문제(42회차 재현) 방지. base가 없으면 전체 저장
    (초기화/복원처럼 의도적인 덮어쓰기).
    락을 못 잡으면 쓰지 않고 False (무락 덮어쓰기 방지)."""
    try:
        with _file_lock("settings.lock", timeout=timeout) as locked:
            if not locked:
                log("설정 저장 실패: 다른 프로그램이 설정을 쓰고 있습니다.", level="WARN")
                return _fail("다른 프로그램이 설정을 쓰고 있습니다. 잠시 뒤 다시 시도하세요.")
            _ensure_app_dir()
            old = {}
            _old_corrupt = False
            try:
                if SETTINGS_FILE.stat().st_size > 1024 * 1024:
                    raise ValueError("설정 파일이 비정상적으로 큼")
                raw = _loads_loose(SETTINGS_FILE.read_bytes())
                if isinstance(raw, dict):
                    old = raw
                else:
                    _old_corrupt = True
            except FileNotFoundError:
                pass
            except OSError:
                return _fail("설정 파일을 지금 읽을 수 없습니다. 잠시 뒤 다시 시도하세요.")  # 일시 잠금
            except Exception:
                _old_corrupt = True
            if expected_current is not None:
                # CAS: 락 안에서 현재 설정을 다시 확인한다. 아는 키뿐 아니라
                # 미지 키(미래 설정)까지 비교해야 replace_unknown 복원이
                # 미리보기 뒤 추가된 미지 키를 조용히 지우지 않는다 (57회차 A).
                # expected_current에 미지 키가 없으면 현재 파일에 미지 키가
                # 있는 것 자체를 경합으로 본다.
                _exp = dict(expected_current) if isinstance(expected_current, dict) else {}
                _cur_known = validate_settings(old) if old else dict(DEFAULT_SETTINGS)
                _exp_known = validate_settings(_exp)
                _cur_unknown = {k: v for k, v in old.items() if k not in DEFAULT_SETTINGS}
                _exp_unknown = {k: v for k, v in _exp.items() if k not in DEFAULT_SETTINGS}
                if _old_corrupt or _cur_known != _exp_known or _cur_unknown != _exp_unknown:
                    log("설정 저장 건너뜀: 미리보기 뒤 다른 프로그램이 설정을 바꿨습니다.", level="WARN")
                    return _fail("미리보기 뒤 다른 프로그램이 설정을 바꿨습니다.")
            if _old_corrupt:
                _quarantine(SETTINGS_FILE, "settings")  # 손상본을 흔적 없이 덮지 않음
            if type(old.get("schema_version")) is int and old["schema_version"] > SETTINGS_SCHEMA_VERSION:
                log("설정 파일이 더 새 버전이라 저장하지 않았습니다.", level="WARN")
                return _fail("설정 파일이 더 새 버전이라 저장하지 않았습니다. 프로그램을 업데이트하세요.")
            merged = {} if replace_unknown else {k: v for k, v in old.items() if k not in DEFAULT_SETTINGS}
            # 알 수 없는 키가 쌓여 파일이 로드 상한(1MB)을 넘으면 큰 것부터 버린다
            if merged:
                sizes = {k: len(json.dumps(v, ensure_ascii=False, default=str)) + len(str(k)) + 8
                         for k, v in merged.items()}
                total = sum(sizes.values())
                for k in sorted(sizes, key=sizes.get, reverse=True):
                    if total <= 512 * 1024:
                        break
                    total -= sizes[k]; del merged[k]
            new = validate_settings(s)
            if base is not None:
                base_v = validate_settings(base)
                current = validate_settings(old) if old else dict(DEFAULT_SETTINGS)
                for k in DEFAULT_SETTINGS:
                    if new.get(k) != base_v.get(k):
                        current[k] = new[k]
                merged.update(current)
            else:
                merged.update(new)
            _atomic_write_json(SETTINGS_FILE, merged)
            return True
    except Exception:
        return False

_LOG_LEVELS = {"DEBUG", "INFO", "WARN", "ERROR"}
def _ensure_app_dir():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(Exception):
        os.chmod(APP_DIR, 0o700)  # 설정/기록에 프록시 비밀번호 등이 있을 수 있음

_TRACE = threading.local()  # 다운로드 하나의 진행 기록 (실패 기록 파일용)

def _trace_add(line):
    tr = getattr(_TRACE, "lines", None)
    if tr is not None and len(tr) < 4000:
        with contextlib.suppress(Exception):
            tr.append(f"{datetime.now():%H:%M:%S} " + _CONTROL_RE.sub(" ", mask_secrets(str(line)[:3000]))
                      .replace("\n", " / ").replace("\r", " ")[:1500])

def _trace_note(title, data):
    """실패 기록에 넣을 단계별 요약(브라우저 찾기·재생 녹화 결과 등)."""
    notes = getattr(_TRACE, "notes", None)
    if notes is not None and len(notes) < 40:
        notes.append((str(title), data))

def log(msg, level="INFO"):
    """구조화 로그: [시각][레벨] 메시지. 토큰 마스킹, 1MB 회전, 실패해도 무시."""
    _trace_add(f"[{level}] {msg}")
    try:
        _ensure_app_dir()
        if LOG_FILE.is_symlink():
            LOG_FILE.unlink()  # 링크를 따라 밖 파일에 쓰지 않음
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1024 * 1024:
            rotated = False
            for cand in (LOG_FILE.with_suffix(".log.1"),
                         LOG_FILE.with_name(f"downloader.log.{datetime.now():%Y%m%d-%H%M%S-%f}")):
                try:
                    LOG_FILE.replace(cand); rotated = True; break
                except Exception:
                    continue
            if not rotated and LOG_FILE.stat().st_size > 4 * 1024 * 1024:
                # .log.1이 디렉터리/잠금이라 회전이 계속 실패해도 상한 없이
                # 자라지 않게 마지막 수단으로 비운다 (64회차).
                with contextlib.suppress(Exception):
                    os.truncate(LOG_FILE, 0)
            # 날짜 이름 회전본도 최근 3개만 유지
            with contextlib.suppress(Exception):
                olds = sorted(APP_DIR.glob("downloader.log.2*"), key=lambda f: f.name, reverse=True)
                for f in olds[3:]:
                    if f.is_file() and not f.is_symlink():
                        f.unlink(missing_ok=True)
        level = level if level in _LOG_LEVELS else "INFO"
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(LOG_FILE, flags, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            clean = _CONTROL_RE.sub(" ", mask_secrets(str(msg)[:2000])).replace("\n", " / ").replace("\r", " ")
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}][{level}] {clean[:500]}\n")
    except Exception:
        pass

_QUALITY_CAP = {"1080p": 1080, "720p": 720, "480p": 480, "360p": 360}
def format_selector(quality: str, audio_only: bool = False, ffmpeg: bool = True, fmt: str = "mp4") -> str:
    """화질 상한은 build_opts의 format_sort res:<상한>이 담당한다.
    height 필터로 자르면 세로 영상(1080x1920)이 과도하게 강등되고
    높이 미상 포맷(generic 직접 mp4)이 전멸한다 (46회차 재현).
    선택한 컨테이너에 못 들어가는 코덱 폴백은 넣지 않는다:
    mp4만 있는 사이트에서 webm을 고르면 변환 실패+깨진 잔재가 남았다."""
    if audio_only:
        if fmt == "m4a":
            return "bestaudio[ext=m4a][acodec^=mp4a]/bestaudio[acodec^=mp4a]/bestaudio[ext=m4a]/bestaudio/best"
        if fmt == "opus":  # 다시 인코딩 없이 그대로 담기게 opus 원본을 먼저
            return "bestaudio[acodec^=opus]/bestaudio/best"
        return "bestaudio/best"
    if not ffmpeg:  # 합치기 불가 -> 선택한 컨테이너 단일 파일만 (확장자 불일치 방지)
        ext = fmt if fmt in ("mp4", "webm", "mkv") else "mp4"
        return f"best[ext={ext}][vcodec!=?none]"  # 음원 전용이 영상 컨테이너로 저장되지 않게, 코덱 미상은 통과 (70회차 A)
    if fmt == "webm":
        return ("bestvideo[ext=webm][vcodec^=vp9]+bestaudio[ext=webm][acodec^=opus]/"
                "bestvideo[vcodec^=vp9]+bestaudio[acodec^=opus]/"
                "bestvideo[vcodec^=av01]+bestaudio[acodec^=opus]/"
                "best[ext=webm][vcodec!=?none]")  # 코덱 미상 직접 파일용, 음원 전용 제외 (70회차 A)
    if fmt == "mkv":  # mkv는 코덱 제한이 없어 최고 화질을 그대로
        return "bestvideo+bestaudio/best[vcodec!=?none]"
    # mp4: h264/av1+AAC만. vp9+opus를 mp4로 합치면 윈도우 기본 플레이어 재생이 보장되지 않는다
    return ("bestvideo[ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a][acodec^=mp4a]/"
            "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            "bestvideo[vcodec^=av01]+bestaudio[acodec^=mp4a]/"
            "best[ext=mp4][vcodec!=?none]")  # 코덱 미상 직접 mp4용, 음원 전용 제외 (60/70회차)

_FFMPEG_OK = None
_FFMPEG_CHECKED_AT = 0.0
def has_ffmpeg() -> bool:
    """존재만이 아니라 실제로 실행되는지 확인 (깨진/구버전 ffmpeg가 있으면
    다 받고 나서 합치기에서 실패한다, 45회차). 결과는 캐시한다."""
    global _FFMPEG_OK, _FFMPEG_CHECKED_AT
    _ttl = 300 if _FFMPEG_OK else 30  # 설치 직후 재시도에서 빨리 인식되게 False는 짧게
    if _FFMPEG_OK is not None and time.monotonic() - _FFMPEG_CHECKED_AT < _ttl:
        return bool(_FFMPEG_OK)
    _FFMPEG_CHECKED_AT = time.monotonic()  # 설치 직후 재시도에서 인식되게 False는 30초만 캐시
    exe = ffmpeg_path()
    if not exe:
        _FFMPEG_OK = False
        return False
    try:
        import subprocess
        # 거대 출력을 토하는 가짜/깨진 ffmpeg가 메모리를 채우지 않게 앞부분만 읽는다
        _proc = subprocess.Popen([exe, "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            _raw_out = _proc.stdout.read(65536) if _proc.stdout else b""
            _proc.wait(timeout=5)
        except Exception:
            _proc.kill(); raise
        class _R:  # 아래 판정 코드 호환
            returncode = _proc.returncode
        r = _R()
        _out = _raw_out.decode("utf-8", "ignore").lower()
        _m = re.search(r"ffmpeg version n?(\d+)\.(\d+)", _out)
        # git 빌드(N-119000-..., 날짜-git)는 버전 숫자가 없어도 실행되면 최신으로 본다
        _git = bool(re.search(r"ffmpeg version (n-\d+|\d{4}-\d{2}-\d{2}.*git)", _out))
        _ver_ok = _git or (bool(_m) and (int(_m.group(1)), int(_m.group(2))) >= (4, 0))
        _probe = ffprobe_path()
        _probe_ok = False
        if _probe:
            with contextlib.suppress(Exception):
                _pp = subprocess.Popen([_probe, "-version"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                _probe_ok = _pp.wait(timeout=5) == 0
        _FFMPEG_OK = r.returncode == 0 and _ver_ok and _probe_ok
    except Exception:
        _FFMPEG_OK = False
    return _FFMPEG_OK

def is_url(text: str) -> bool:
    t = _CONTROL_RE.sub("", str(text)).strip().strip("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
    if not t or any(c.isspace() for c in t):
        return False
    if t.lower().startswith("www."):
        t = "https://" + t
    try:
        p = urlparse(t)
        host = (p.hostname or "").rstrip(".")  # example.com. 도 정상 FQDN
        if p.port == 0:
            return False
        _ = p.port  # 99999/문자 포트면 ValueError
        if p.scheme not in ("http", "https") or not host:
            return False
        if ":" in host:  # IPv6 리터럴
            ipaddress.ip_address(host)
            return True
        bare = host[4:] if host.startswith("www.") else host
        if bare == "localhost" or ("." not in bare and not host.startswith("www.")):
            return bool(re.fullmatch(r"[a-z0-9\-\u0080-\uffff]+", bare))  # NAS 등 단일 라벨
        if all(c.isdigit() or c == "." for c in bare):
            try:
                ipaddress.ip_address(bare)
                return True  # IPv4 리터럴 (192.168.0.10 등 NAS 주소)
            except ValueError:
                pass
        tld = bare.rsplit(".", 1)[-1].lower()
        return ("." in bare and len(tld) >= 2
                and (re.fullmatch(r"[a-z]{2,}", tld) is not None
                     or tld.startswith("xn--")
                     or all(ord(c) > 127 for c in tld)))  # IDN TLD (예시.한국)
    except Exception:
        return False

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
_GLUE_RE = re.compile(r"(?i)https?://")
def _unglue_token(tok: str) -> str:
    """띄어쓰기 없이 이어 붙은 주소를 나눈다(같은 주소를 두 번 붙여 넣은 경우 등).
    다른 주소를 값으로 품은 주소(?u=https://…, 웹 아카이브 /web/…/https://…)는 그대로 둔다."""
    starts = [m.start() for m in _GLUE_RE.finditer(tok)][:50]
    if len(starts) < 2:
        return tok
    cuts, last = [], starts[0]
    for p in starts[1:]:
        prev = tok[p - 1]
        if prev in "=&?:%#\"'(":
            continue
        ha = _host_of_quick(tok[last:p])
        hb = _host_of_quick(tok[p:])
        if (ha and ha == hb) or prev.isalnum():
            cuts.append(p)
            last = p
    if not cuts:
        return tok
    edges = [0] + cuts + [len(tok)]
    return " ".join(tok[a:b] for a, b in zip(edges, edges[1:]))

def _host_of_quick(u: str) -> str:
    m = re.match(r"(?i)https?://([^/?#\s:]+)", u)
    return m.group(1).lower() if m else ""

def split_urls(text: str) -> list:
    urls, seen = [], set()
    text = _clean_str(text or "")[:200_000]  # 서로게이트 제거+대량 붙여넣기 상한
    text = text.replace("&amp;", "&").replace("&#38;", "&")
    text = re.sub(r"[\u200b\u200c\u200d\ufeff\u2060]", "", text)  # 제로폭이 호스트에 끼면 DNS 실패 (67회차 A)
    text = re.sub(r",(?=https?://)", " ", text)  # 쉼표로 붙여 넣은 주소 분리
    text = re.sub(r"\S{12,}", lambda m: _unglue_token(m.group(0)) if m.group(0).lower().count("://") > 1
                  else m.group(0), text)  # 띄어쓰기 없이 붙은 주소 분리 (v2.3.2)
    # 입력 순서 보존: 스킴 주소와 www 주소를 위치 기준으로 병합 (55회차)
    found = [(m.start(), m.group(0)) for m in _URL_RE.finditer(text)]
    found += [(m.start(), "https://" + m.group(0))
              for m in re.finditer(r"(?<![\w/.-@])www\.[^\s<>\"']+", text, re.I)]
    found = [u for _, u in sorted(found, key=lambda t: t[0])]
    for m in found[:2000]:  # 중복/무효 후보 대량 스캔 상한 (58회차)
        u = _CONTROL_RE.sub("", m).strip("`").rstrip(".,;:!?`\u201d\u2019\u3002\uff0c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
        # 짝이 맞는 닫는 괄호는 URL 일부일 수 있어, 여는 괄호가 없을 때만 제거.
        # 개수를 한 번만 세고 초과분만 절단 (괄호 15만 개에서 30초 동결 방지, 58회차)
        for _open, _close in (("(", ")"), ("[", "]")):
            _excess = u.count(_close) - u.count(_open)
            while _excess > 0 and u.endswith(_close):
                u = u[:-1]; _excess -= 1
        u = u.rstrip("\u300d\u300f\u2026\u200b\u200c")
        # 문장 속 한국어 조사 절단: 확장자/쿼리 뒤 조사만 (한글 경로 보존)
        # 조사 절단은 미디어 확장자 뒤로만 한정: /경로 같은 한글 경로 끝 음절 보존 (67회차 A)
        u = re.sub(r"(\.(?:mp4|webm|mov|mkv|m4v|mp3|m4a|m3u8|mpd|ts|avi))(을|를|이|가|은|는|에서|으로|로|입니다|이에요|예요|해줘|주세요)$", r"\1", u, flags=re.I)
        u = re.sub(r"^https?", lambda m: m.group(0).lower(), u, flags=re.I)
        key = canonical_url_key(u)
        if key not in seen and is_url(u):
            seen.add(key); urls.append(u)
            if len(urls) >= 200:  # 실수로 대량 붙여넣기 방지
                break
    return urls

# 토큰 스캔 방식: 거대한 단어 하나에 정규식이 이차 시간으로 폭발하는 것 방지
# (기존 MEDIA_RE는 'a'*20000+'.mp4'에서 2초, 10만 자에서 50초 이상 걸렸음)
_TOKEN_RE = re.compile(r"""[^\s"'<>]+""")
_MEDIA_EXT_RE = re.compile(r"\.(?:mp4|webm|mov|m3u8|mpd|mkv|m4v|ts|avi|mp3|m4a)(?:[?#]|$)", re.I)  # v.mp4#t=10 도 미디어, _is_direct_media_url과 통일 (69회차)
_MAX_TOKEN = 4000  # 이보다 긴 토큰은 정상 미디어 URL일 수 없음
YT_RE = re.compile(r"""(?<![\w.-])(?:www\.|m\.)?youtube(?:-nocookie)?\.com/embed/([A-Za-z0-9_-]{6,})""")

_BLOCKED_HOSTS = {"metadata.google.internal", "metadata", "instance-data"}
_TRACKING_PARAMS = {"si", "feature", "igshid", "igsh", "fbclid", "gclid", "is_from_webapp"}  # t/start는 유튜브 외 사이트에선 의미 있을 수 있음
def _norm_host(host: str) -> str:
    """호스트 정규화: 끝점 제거 + IDNA(punycode) 통일. 중복/쿨다운 우회 방지 (63회차)."""
    host = (host or "").lower().rstrip(".")
    if host and ":" not in host and not (host.replace(".", "").isascii() and host.replace(".", "").isdigit()):
        try:
            host = host.encode("idna").decode("ascii")
        except Exception:
            pass
    return host

def _same_host(a, b) -> bool:
    return bool(a and b and _norm_host(str(a)) == _norm_host(str(b)))

def _origin_of(url):
    try:
        p = urlparse(url)
        port = p.port
    except Exception:
        return None
    if not p.hostname:
        return None
    return (p.scheme.lower(), _norm_host(p.hostname),
            port or (443 if p.scheme.lower() == "https" else 80))

def _trusted_origin(url, trusted) -> bool:
    """사용자가 직접 넣은 주소와 같은 origin(스킴+호스트+포트)만 신뢰.
    호스트만 같고 포트가 다르면 페이지가 심은 다른 내부 서비스로 갈 수 있다 (67회차 A).
    trusted가 호스트 문자열(구 호출)이면 호스트 비교로 폴백."""
    if not trusted:
        return False
    if isinstance(trusted, tuple):
        return _origin_of(url) == trusted
    return _same_host(urlparse(url).hostname or "", trusted)

def canonical_url_key(url: str) -> str:
    """중복 판정용 정규화 키. youtu.be/watch/shorts/추적 파라미터 차이를 같은 영상으로 본다."""
    # 손상된 queue.json의 \ud800 같은 서로게이트가 키 해시(.encode())에서 크래시를 내지 않게
    url = str(url).encode("utf-8", "replace").decode("utf-8", "replace")
    try:
        u = urlparse(url.strip())
    except Exception:
        return str(url).strip().lower()
    host = _norm_host(u.hostname or "")
    if host.startswith("www."):
        host = host[4:]
    elif host.startswith("m.") and host[2:] in ("youtube.com", "facebook.com", "twitter.com", "x.com"):
        host = host[2:]
    if host == "x.com":
        host = "twitter.com"  # 같은 영상 (60회차 B)
    path_norm = u.path
    if host in ("instagram.com",) and path_norm.startswith(("/reels/", "/p/", "/tv/")):
        # 같은 shortcode는 reel/p/tv 어느 주소로 열어도 같은 게시물이다 (69회차)
        path_norm = "/reel/" + path_norm.split("/", 2)[2]
    if host == "player.vimeo.com" and path_norm.startswith("/video/"):
        host = "vimeo.com"  # player.vimeo.com/video/123 == vimeo.com/123 (69회차)
        path_norm = path_norm[len("/video"):]
    if host in ("music.youtube.com", "tv.youtube.com"):
        host = "youtube.com"  # 같은 영상 ID·같은 출력 파일이라 중복/동시 락도 같아야 한다
    param_list = parse_qsl(u.query, keep_blank_values=True)
    params = dict(param_list)
    if host in ("youtube.com", "youtu.be", "youtube-nocookie.com"):
        vid = ""
        if host == "youtu.be":
            vid = u.path.strip("/").split("/")[0]
        elif u.path == "/watch":
            vid = params.get("v", "")
        else:
            parts = [x for x in u.path.split("/") if x]
            if len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
                vid = parts[1]
        if vid:
            key = f"youtube:{vid}"
            if params.get("list"):
                key += f":list={params['list']}"
            return key
    try:
        port = u.port
    except ValueError:
        port = None
    if port and not ((u.scheme == "http" and port == 80) or (u.scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    _host_tracking = {"s"} if host in ("twitter.com",) else set()  # s는 다른 사이트에선 의미 있을 수 있어 X에서만
    kept = sorted((k, v) for k, v in param_list
                  if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
                  and k.lower() not in _host_tracking)
    query = urlencode(kept)
    frag = u.fragment.strip()
    if re.fullmatch(r"t=(?:\d+|\d+[hms](?:\d+[ms])*)", frag):  # t=90s, t=1m30s 재생 위치는 같은 영상 (72회차 A9)
        frag = ""
    # dot-segment/이중 슬래시 통일: /a/../v.mp4 == /v.mp4, //v.mp4 == /v.mp4 (72회차 A9)
    _segs = []
    for _seg in path_norm.split("/"):
        if _seg in ("", "."):
            continue
        if _seg == "..":
            if _segs:
                _segs.pop()
            continue
        _segs.append(_seg)
    path_norm = "/" + "/".join(_segs)
    # unreserved percent 인코딩 통일 (/%76.mp4 == /v.mp4, 66회차 A)
    def _unres(m):
        c = chr(int(m.group(1), 16))
        return c if c.isalnum() or c in "-._~" else m.group(0).upper()
    path_norm = re.sub(r"%([0-9A-Fa-f]{2})", _unres, path_norm)
    auth = ""
    if u.username:
        auth = f"{u.username}@"
        if u.password:  # 비밀번호만 다른 주소가 같은 것으로 합쳐지지 않게 (해시로만)
            import hashlib as _hl
            auth = f"{u.username}:{_hl.sha256(u.password.encode()).hexdigest()[:8]}@"
    # 스킴은 구분한다 (http/https가 다른 내용일 수 있음, 48회차 결정).
    # 같은 페이지 안 미디어 중복(match_filter)에서만 스킴을 통일한다.
    return f"{u.scheme.lower()}://{auth}{host}{path_norm.rstrip('/')}" + (f"?{query}" if query else "") + (f"#{frag}" if frag else "")

def _parse_aton_part(part):
    """inet_aton식 숫자 한 조각: 0x16진 / 0으로 시작하면 8진 / 그 외 10진. 아니면 None."""
    if not part:
        return None
    try:
        if part.lower().startswith("0x"):
            return int(part, 16)
        if len(part) > 1 and part.startswith("0") and part.isdigit():
            return int(part, 8)
        if part.isdigit():
            return int(part, 10)
    except ValueError:
        return None
    return None

def _parse_inet_aton(host):
    """inet_aton식 대체 IPv4 표기 해석: 127.1 / 0x7f000001 / 0177.0.0.1 / 정수형.
    해당 없으면 None. (urllib이 실제로 이 표기들로 접속함을 로컬 서버로 확인)"""
    parts = host.split(".")
    if not (1 <= len(parts) <= 4):
        return None
    nums = [_parse_aton_part(part) for part in parts]
    if any(n is None or n < 0 for n in nums):
        return None
    if len(nums) == 1:
        return ipaddress.ip_address(nums[0]) if nums[0] <= 0xFFFFFFFF else None
    if any(n > 255 for n in nums[:-1]):
        return None
    if nums[-1] >= (1 << (8 * (5 - len(nums)))):
        return None
    value = nums[-1]
    for i, n in enumerate(nums[:-1]):
        value |= n << (8 * (3 - i))
    return ipaddress.ip_address(value)

def is_blocked_media_url(url: str) -> bool:
    """페이지가 심어둔 내부망/클라우드 메타데이터 주소로의 요청 차단 (SSRF 방지).
    사용자가 직접 입력한 주소에는 적용하지 않는다 (NAS 등 로컬 사용 허용)."""
    try:
        parsed = urlparse(url)
        host = _norm_host((parsed.hostname or "").replace("\u3002", ".").replace("\uff0e", ".").replace("\uff61", "."))
    except Exception:
        return True
    if parsed.scheme not in ("http", "https") or not host:
        return True
    if host in _BLOCKED_HOSTS or host == "localhost" or host.endswith(".localhost"):
        return True
    if ":" not in host and ("." not in host or host.endswith(
            (".internal", ".local", ".lan", ".home", ".corp", ".intranet"))):
        return True  # 프록시가 대신 해석하는 내부 이름은 로컬 DNS 검사로 못 잡는다 (64회차)
    host = host.split("%")[0]  # IPv6 zone id 제거
    ip = _parse_inet_aton(host)
    if ip is None:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return False  # 일반 호스트명 (DNS 재바인딩은 _download_direct에서 해석 검사)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip in ipaddress.ip_network("64:ff9b::/96") or ip in ipaddress.ip_network("64:ff9b:1::/48"):
            ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)  # NAT64 내장 IPv4 판정 (62회차)
        elif ip.sixtofour:
            ip = ip.sixtofour
        elif ip.teredo:
            ip = ip.teredo[1]
    return not ip.is_global  # CGNAT(100.64/10) 등 비전역 대역 전부 차단

def _host_resolves_private(url):
    """호스트명이 사설/루프백으로 해석되면 True (DNS 기반 SSRF 완화, TOCTOU는 남음).
    해석 실패 시 False (실제 요청이 자연히 실패하게 둠)."""
    try:
        host = _norm_host(urlparse(url).hostname or "")
        if _parse_inet_aton(host) is not None:
            return False  # 리터럴은 is_blocked_media_url이 이미 판정
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except Exception:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except Exception:
            continue
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.ipv4_mapped:
                ip = ip.ipv4_mapped
            elif ip in ipaddress.ip_network("64:ff9b::/96") or ip in ipaddress.ip_network("64:ff9b:1::/48"):
                ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
            elif ip.sixtofour:
                ip = ip.sixtofour
            elif ip.teredo:
                ip = ip.teredo[1]
        if not ip.is_global:
            return True
    return False

def _media_candidates(html):
    """HTML에서 미디어 URL 후보 추출 (선형 시간). src=/href=/url() 접두 제거."""
    html = (html or "").replace("\\/", "/").replace("\\u002f", "/").replace("\\u002F", "/") \
        .replace("\\u0026", "&").replace("\\u0026".upper(), "&") \
        .replace("&#38;", "&").replace("&#x26;", "&").replace("&#X26;", "&") \
        .replace("&#x2F;", "/").replace("&#x2f;", "/")
    for tok in _TOKEN_RE.findall(html):
        if len(tok) > _MAX_TOKEN or not _MEDIA_EXT_RE.search(tok):
            continue
        cand = tok.replace("&amp;", "&").strip("()[]{}")
        if re.match(r"(?i)https?:\\\\", cand):  # https:\\cdn\\v.mp4 식 백슬래시 주소 정규화
            cand = cand.replace("\\", "/")
        low = cand.lower()
        # 쿼리 속 redirect=http://... 를 시작점으로 잡으면 실제 주소가 깨진다 (67회차 A)
        _starts = [x for x in (low.find("http://"), low.find("https://")) if x >= 0]
        http_at = min(_starts) if _starts else -1
        if http_at > 0:
            cand = cand[http_at:]
        elif re.match(r"^[A-Za-z][\w\-]*=", cand):
            cand = cand.split("=", 1)[1].strip("()[]{}")  # src= 등. 쿼리의 =는 건드리지 않음
        cand = cand.rstrip(".,;").split("#", 1)[0]  # fragment는 서버로 보내지 않음
        if re.search(r"\.(?:mp4|webm|mov|m3u8|mpd|mkv|m4v|ts|avi|mp3|m4a)$", cand.split("?", 1)[0], re.I):
            yield cand  # 쿼리의 ?.mp4로 run.py가 통과하지 않게 경로 확장자만 인정

def _media_dedupe_key(u: str) -> str:
    """폴백 중복 판정용 정규화. 쿼리(서명일 수 있음)는 건드리지 않고
    호스트 대소문자·기본 포트·unreserved percent 인코딩만 통일한다 (65회차)."""
    try:
        p = urlparse(u)
        host = _norm_host(p.hostname or "")
        if host.startswith("www."):
            host = host[4:]
        port = p.port
    except Exception:
        return u
    if (p.scheme.lower(), port) in (("http", 80), ("https", 443)):
        port = None
    def _unres(m):
        c = chr(int(m.group(1), 16))
        return c if c.isalnum() or c in "-._~" else m.group(0).upper()
    path = re.sub(r"%([0-9A-Fa-f]{2})", _unres, p.path or "/")
    # 추적 파라미터만 빼고 서명 쿼리는 유지 (66회차 A: utm 변형이 중복 저장되던 것)
    kept = sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                  if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS)
    query = urlencode(kept)
    auth = ""
    if p.username:
        auth = f"{p.username}@"
        if p.password:
            import hashlib as _hl
            auth = f"{p.username}:{_hl.sha256(p.password.encode()).hexdigest()[:8]}@"
    netloc = auth + host + (f":{port}" if port else "")
    scheme = "https" if p.scheme.lower() in ("http", "https") else p.scheme.lower()
    return f"{scheme}://{netloc}{path}" + (f"?{query}" if query else "")

_OG_VIDEO_RE = re.compile(
    r"<meta[^>]+(?:property|name)=[\"'](?:og:video(?::url|:secure_url)?|twitter:player:stream)[\"'][^>]*content=[\"']([^\"']+)[\"']"
    r"|<meta[^>]+content=[\"']([^\"']+)[\"'][^>]*(?:property|name)=[\"'](?:og:video(?::url|:secure_url)?|twitter:player:stream)[\"']",
    re.I)
_B64_RE = re.compile(r"""(?:atob\(\s*)?["']([A-Za-z0-9+/_-]{12,800}={0,2})["']""")
def _b64_media_candidates(html):
    """스크립트가 base64로 숨긴 영상 주소(atob("L2hscy9...") 등)를 풀어 후보로 낸다.
    풀린 값이 http(s) 주소나 /경로이고 영상 확장자로 끝날 때만 쓴다."""
    out = []
    for m in _B64_RE.finditer((html or "")[:2_000_000]):
        tok = m.group(1)
        if len(out) >= 50:
            break
        try:
            raw = base64.b64decode(tok + "=" * (-len(tok) % 4), altchars=b"-_" if ("-" in tok or "_" in tok) else None,
                                   validate=False)
            txt = raw.decode("utf-8")
        except Exception:
            continue
        txt = txt.strip()
        if not txt or any(ord(c) < 32 for c in txt) or len(txt) > 2000:
            continue
        if not (txt.startswith(("http://", "https://", "/")) and not txt.startswith("//")
                or txt.startswith("//")):
            continue
        if re.search(r"\.(?:mp4|webm|mov|m3u8|mpd|mkv|m4v|mp3|m4a)$", txt.split("?", 1)[0].split("#", 1)[0], re.I):
            out.append(txt)
    return out

def parse_page_media(html: str, base_url: str, limit: int = 100, allow_host="") -> list:
    media, seen = [], set()
    # og:video는 확장자 없는 주소여도 페이지의 대표 영상이다. 먼저 넣어
    # 재생목록 OFF에서 첫 번째로 받게 한다 (69회차).
    _og = []
    for _m in _OG_VIDEO_RE.finditer((html or "")[:2_000_000]):
        _u = (_m.group(1) or _m.group(2) or "").replace("&amp;", "&").strip()
        if _u and _u not in _og:
            _og.append(_u)
    for cand in _og + list(_media_candidates(html)) + _b64_media_candidates(html):
        try:
            u = urljoin(base_url, cand)
        except ValueError:
            continue  # 깨진 IPv6 등 악성 페이지 입력으로 죽지 않게
        key = _media_dedupe_key(u)
        if key not in seen and (not is_blocked_media_url(u)
                              or (allow_host and _trusted_origin(u, allow_host))):
            seen.add(key); media.append(u)
            if len(media) >= limit:
                return media
    for vid in YT_RE.findall(html):
        u = f"https://www.youtube.com/watch?v={vid}"
        if _media_dedupe_key(u) not in seen:
            seen.add(_media_dedupe_key(u)); media.append(u)
            if len(media) >= limit:
                break
    return media

def verify_media_file(path, ext=None):
    """확장자별 컨테이너 서명 확인. (정상여부, 사유). 모르는 확장자는 통과.
    오류 페이지가 .mp4로 저장되는 사고와 재개 오염을 잡는다."""
    path = Path(path)
    for _try in range(4):  # 백신 일시 잠금은 짧게 재시도 (55회차)
        try:
            size = path.stat().st_size
            if size == 0:
                return False, "빈 파일"
            with open(path, "rb") as f:
                head = f.read(512)  # .ts 동기 바이트(188 간격) 확인용 (72회차 A5)
            break
        except PermissionError as e:
            if _try == 3:
                return False, f"파일을 읽을 수 없음: {e}"
            time.sleep(0.3)
        except Exception as e:
            return False, f"파일을 읽을 수 없음: {e}"
    ext = (ext or path.suffix).lower().lstrip(".")  # .part 파일은 최종 확장자로 검사
    if size < 20 and ext in ("mp4", "mov", "m4v", "m4a", "webm", "mkv", "avi", "mp3", "ts"):
        return False, "파일이 너무 작음"
    if ext in ("mp4", "mov", "m4v", "m4a"):
        # ftyp 외에 free/skip/wide/mdat/styp/moov 박스로 시작하는 유효 파일도 인정 (63회차)
        ok = len(head) >= 8 and head[4:8] in (b"ftyp", b"styp", b"free", b"skip", b"wide", b"mdat", b"moov")
    elif ext in ("webm", "mkv"):
        ok = head[:4] == b"\x1a\x45\xdf\xa3"  # EBML
    elif ext == "avi":
        ok = head[:4] == b"RIFF" and head[8:12] == b"AVI "
    elif ext == "mp3":
        ok = head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)
    elif ext == "ts":
        # 첫 바이트 'G'(0x47)만 보면 "Gateway Timeout" 오류 텍스트가 통과한다.
        # 188바이트 패킷 동기 바이트가 두 곳 이상 맞아야 한다 (72회차 A5).
        ok = head[:1] == b"\x47" and size >= 376 and head[188:189] == b"\x47"
    else:
        # 확장자 없거나 비미디어 확장자면 HTML/JSON 오류 페이지가
        # octet-stream으로 와도 성공으로 저장됐다 (66회차 A).
        # 알려진 컨테이너 서명이면 통과, 텍스트 본문이면 거부.
        if head[4:8] in (b"ftyp", b"styp", b"free", b"skip", b"wide", b"mdat", b"moov") \
                or head[:4] in (b"\x1a\x45\xdf\xa3", b"RIFF", b"OggS", b"FLV\x01") \
                or head[:3] == b"ID3" \
                or (head[:1] == b"\x47" and size >= 376 and head[188:189] == b"\x47"):
            return True, ""
        stripped = head.lstrip()
        if stripped[:1] in (b"<", b"{", b"["):
            return False, "미디어 형식이 아닌 내용 (오류 페이지일 수 있음)"
        return True, ""
    return (True, "") if ok else (False, f"{ext} 형식이 아닌 내용")

def _media_signature_ext(head: bytes):
    """본문 앞부분 서명으로 실제 컨테이너 확장자 판정. 모르면 None (69회차).
    Content-Type/파일명이 틀려도 받은 파일을 버리지 않고 맞는 확장자로 저장한다."""
    if not head or len(head) < 4:
        return None
    if head[4:8] in (b"ftyp", b"styp", b"free", b"skip", b"wide", b"mdat", b"moov"):
        brand = head[8:12]
        if brand[:3] in (b"M4A", b"M4B", b"M4P"):
            return ".m4a"
        if brand[:2] == b"qt":
            return ".mov"
        return ".mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":  # EBML: DocType으로 webm/mkv 구분
        return ".webm" if b"webm" in head[:64] else ".mkv"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return ".avi"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return ".wav"
    if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0
                              and head[1] & 0x06 != 0):
        return ".mp3"
    if head[:4] == b"OggS":
        return ".opus" if b"OpusHead" in head[:64] else ".ogg"
    if head[:4] == b"FLV\x01":
        return ".flv"
    if head[:1] == b"\x47" and len(head) > 188 and head[188:189] == b"\x47":
        return ".ts"  # 짧은 'G...' 오류 텍스트를 .ts로 오판하지 않게 (72회차 A5)
    return None

def _signature_dest(part, dest):
    """서명 기준 최종 이름. 이미 맞는 확장자면 dest 그대로, 아니면 교정한 이름."""
    try:
        with open(part, "rb") as _f:
            head = _f.read(4096)
    except OSError:
        return dest
    detected = _media_signature_ext(head)
    if not detected:
        return dest
    cur = dest.suffix.lower()
    # mp4/mov/m4v는 같은 계열이라 이름 유지, webm/mkv는 DocType이 다르면 교정
    if cur == detected or (cur in (".mp4", ".mov", ".m4v") and detected in (".mp4", ".mov")):
        return dest
    if cur in (".mp4", ".webm", ".mkv", ".mov", ".m4v", ".mp3", ".m4a", ".avi", ".ts",
               ".download", "") or cur not in (".srt", ".vtt"):
        cand = dest.with_suffix(detected) if cur else dest.with_name(dest.name + detected)
        return unique_path(cand)
    return dest

def _finalize_part(part, dest):
    """완성 파일을 최종 이름으로. 그 사이 같은 이름이 생겼으면 덮지 않고 새 이름으로.
    하드링크 생성은 원자적이라 동시 완성 경합에서도 기존 파일을 덮지 않는다."""
    for _ in range(100):
        if os.path.lexists(dest):
            dest = unique_path(dest)
            continue
        try:
            os.link(part, dest)
        except FileExistsError:
            dest = unique_path(dest)
            continue
        except OSError:  # 링크 미지원 파일시스템이면 기존 방식
            if os.path.lexists(dest):
                dest = unique_path(dest)
            part.replace(dest)
            break
        # 링크 성공 뒤 unlink가 백신 잠금으로 실패해도 완성 파일은 이미 있다.
        # 이를 링크 미지원으로 오인해 사본을 만들면 안 된다 (45회차).
        for _try in range(5):
            try:
                part.unlink(missing_ok=True); break
            except OSError:
                time.sleep(0.2)
        break
    _note_result_file(dest)
    if not os.path.lexists(part):
        with contextlib.suppress(Exception):
            part.with_name(part.name + ".meta").unlink(missing_ok=True)
    # unlink가 백신 잠금으로 실패해 .part가 남으면 메타를 지우지 않는다.
    # 메타가 있어야 다음 실행이 완성본과 같은 .part를 알아본다 (68회차 A)
    return dest

def unique_path(path):
    path = Path(path)
    if not os.path.lexists(path):
        return path
    for i in range(1, 10000):
        cand = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not os.path.lexists(cand):
            return cand
    # 번호가 소진돼도 기존 파일을 반환하면 덮어쓰기가 된다. 무작위 접미사로 분리.
    import secrets as _secrets
    for _ in range(100):
        cand = path.with_name(f"{path.stem} ({_secrets.token_hex(4)}){path.suffix}")
        if not os.path.lexists(cand):
            return cand
    raise OSError("같은 이름의 파일이 너무 많아 새 파일명을 만들 수 없습니다.")

def human_size(n) -> str:
    try:
        n = float(n or 0)
    except (TypeError, ValueError, OverflowError):
        return "아주 큼"
    if not math.isfinite(n):
        return "크기 모름"
    n = max(0, n)
    if n >= 1024 ** 5:
        return "아주 큼"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1023.95:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"

def human_eta(sec) -> str:
    if sec is None:
        return ""
    try:
        if not math.isfinite(float(sec)):
            return ""
    except (TypeError, ValueError, OverflowError):
        return "오래 걸림"
    sec = max(0, int(sec))
    if sec >= 3600 * 9999:
        return "오래 걸림"
    if sec < 60:
        return f"{sec}초 남음"
    if sec < 3600:
        return f"{sec//60}분 {sec%60}초 남음"
    return f"{sec//3600}시간 {(sec%3600)//60}분 남음"

# 오류 규칙표: 안내 문구(translate_error)와 카테고리(error_category)가 같은 기준을 공유한다.
# 예전에는 두 표가 따로 있어 "members only, password"에서 안내와 카테고리가 어긋났다 (31회차).
# 규칙 순서가 중요하다: 구체적인 것부터, URL 속 단어에 오진단되지 않게 경계 보호.
_LOGIN_HINT = "'로그인 정보'에서 로그인한 브라우저를 고르세요. (명령줄에서는 --cookies chrome)"
_ERROR_RULES = [
    ("unsupported", ("unsupported url", "no suitable extractor", "this website is not supported"),
     "이 사이트는 지원하지 않거나, 영상 재생 페이지 주소가 아닙니다. 주소를 다시 확인하세요."),
    ("cookie", ("failed to load cookies", "could not copy", "cookies database", "cookie database",
                "failed to decrypt", "could not find chrome cookies", "database is locked"),
     "브라우저 로그인 정보를 읽지 못했습니다. 사용 중인 브라우저를 완전히 종료한 뒤 다시 시도하거나, '로그인 정보'를 '사용 안 함'으로 바꿔 보세요."),
    ("bot", ("not a bot", "captcha", "confirm you are not"),
     "사이트가 자동 접속으로 의심해 막았습니다. 브라우저에서 직접 재생되는지 확인하고, 잠시 뒤 다시 시도하세요."),
    ("ffmpeg", ("ffmpeg not found", "ffmpeg could not be found", "ffprobe not found", "ffmpeg is not installed"),
     "ffmpeg가 없어 합치기/변환을 못 했습니다. " + ffmpeg_hint()),
    ("password", ("protected by a password", "password-protected", "password protected", "requires a password", "password is required", "enter the password", "password required"),
     "비밀번호가 걸린 영상이라 이 프로그램으로는 받을 수 없습니다."),
    ("paid", ("subscribers only", "members only", "members-only", "paid content", "premium only", "purchase this",
               "available to this channel's members", "join this channel", "membership",
               "premium members", "channel members only", "available to channel members",
               "members-only content", "only available for music premium"),
     f"구독·멤버십이 필요한 영상입니다. 해당 계정으로 브라우저에 로그인한 뒤 {_LOGIN_HINT}"),
    ("live", ("not currently live", "livestream has not yet started", "livestream has ended", "stream is offline", "not live",
              "live event will begin", "premieres in", "will begin in", "will premiere in", "premiere in",
              "premiere will begin", "will begin shortly", "this live event", "실시간 방송", "라이브 방송이라"),
     "실시간 방송(라이브)이거나 아직 시작하지 않은 방송이라 받지 않았습니다. 방송이 끝나 다시보기가 올라온 뒤 시도하세요."),
    ("geo", ("geo restriction", "geo-restricted", "geo restricted", "region-locked",
             "available in your country", "unavailable in your region", "not available from your location",
             "blocked it in your country", "on copyright grounds", "copyright grounds"),
     "이 지역에서는 볼 수 없는 영상입니다. 브라우저에서도 재생되지 않으면 받을 수 없습니다."),
    ("proxy", ("proxy authentication", "407 proxy", "http error 407", "proxyerror", "unable to connect to proxy", "proxy connection failed",
               "프록시 서버에 연결", "프록시 접속"),
     "프록시 서버에 연결하지 못했습니다. 고급 설정의 프록시 주소와 계정, 프록시 서버가 켜져 있는지 확인하세요."),
    ("login", ("sign in", "login required", "log in", "login details", "registered users",
               "authentication", "account is needed", "logged-in", "logged in",
               "age-restricted", "age restricted", "confirm your age", "older than 19",
               "age-gated", "age gated", "underage", "inappropriate for some users"),
     f"로그인 또는 연령 확인이 필요한 영상입니다. 브라우저에서 로그인한 뒤 {_LOGIN_HINT}"),
    ("format", ("no video formats found", "requested format is not available", "format is not available"),
     "받을 수 있는 형식이 없습니다. 파일 종류를 mp4나 mkv로 바꾸거나 화질 설정을 바꿔 다시 시도하세요."),
    ("gone", ("video unavailable", "no longer available", "video does not exist", "link is expired",
              "tweet is unavailable", "this video is unavailable", "this video is not available", "not available on this app",
              "content is not available", "playback on other websites has been disabled"),
     "영상이 삭제됐거나 더 이상 볼 수 없습니다. 브라우저에서 재생되는지 먼저 확인하세요."),
    ("not_found", ("no video found", "no video in this post", "no video could be found", "no media found"),
     "이 주소에서 영상을 찾지 못했습니다. 영상 재생 페이지 주소인지, 로그인이 필요한 글인지 확인하세요."),
    ("rate_limited", ("too many requests", "rate limit", "rate-limit"),
     "사이트가 요청이 너무 많다고 막았습니다(429). 보통 몇 분에서 한 시간 뒤 풀립니다. 연달아 다시 누르지 말고 잠시 기다렸다 한 번만 시도하세요. 대기열의 다음 항목은 자동으로 쉬었다 이어받지만, 막힌 이 항목은 잠시 뒤 직접 다시 시도해야 합니다."),
    ("blocked", ("ip address is blocked", "blocked from accessing", "ip is likely being blocked",
                 "all player responses are invalid"),
     f"사이트가 현재 접속 환경을 차단했습니다. 잠시 뒤 다시 시도하거나 {_LOGIN_HINT}"),
    ("extractor", ("extractor error", "please report this issue", "unable to extract",
                   "failed to extract", "no suitable extractor"),
     "사이트 구조가 바뀌어 추출에 실패했습니다. yt-dlp 업데이트가 필요할 수 있습니다(실행 방식에 따라 자동 업데이트가 안 될 수 있습니다). 그래도 안 되면 며칠 뒤 다시 시도해 보세요."),
    ("disk", ("디스크 공간이 부족", "no space", "disk full", "disk quota", "not enough space on the disk",
              "file too large", "파일 크기 제한"),
     "디스크 공간이 부족하거나 파일 크기 제한에 걸렸습니다. 저장 폴더의 여유 공간을 확인하세요."),
    ("permission", ("permission denied", "access is denied", "being used by another process",
                    "read-only file system", "is a directory", "not a directory",
                    "no such file or directory", "저장 폴더를 찾을 수 없"),
     "저장 폴더에 쓸 수 없거나 폴더를 찾을 수 없습니다. 폴더가 있는지 확인하고 다른 폴더를 고르거나, 열려 있는 파일을 닫으세요."),
    ("fragment", ("got error: http", "fragment not found", "unable to download fragment",
                  "write to closed file", "영상 조각 일부"),
     "영상 조각 일부를 받지 못해 중단했습니다. 완전한 파일이 아니므로 저장하지 않았습니다. 잠시 뒤 다시 시도하세요."),
    ("redirect", ("redirect error", "infinite loop", "too many redirects", "리다이렉트 반복"),
     "주소가 계속 다른 주소로 넘어가며 반복돼 중단했습니다(리다이렉트 반복). 브라우저에서 열리는 최종 영상 주소로 다시 시도하세요."),
    ("exists", ("이미 같은 영상이 있어",),
     "이미 같은 영상이 저장 폴더에 있어 건너뛰었습니다. 기존 파일은 그대로 있습니다."),
    ("ssl", ("certificate_verify_failed", "certificate verify failed", "ssl error", "sslerror", "ssl:", "certificate problem", "self signed certificate", "self-signed certificate", "unable to get local issuer certificate"),
     "보안 연결(인증서) 오류입니다. 컴퓨터 날짜·시간이 맞는지 확인하고 다시 시도하세요."),
    ("dns", ("getaddrinfo failed", "name or service not known", "nodename nor servname", "temporary failure in name resolution", "name resolution"),
     "사이트 주소를 찾지 못했습니다. 인터넷 연결과 주소 철자를 확인하세요."),
    ("conversion", ("conversion failed", "postprocessing:", "error opening output",
                    "ffmpeg exited with code", "ffmpeg exited"),
     "파일 변환/합치기에 실패했습니다. 영상 조각이나 암호화 키 접근이 막혔을 수도 있습니다. 다른 파일 종류로 바꿔 다시 시도하세요."),
]
# HTTP 코드: 코드 숫자만으로 오진단하지 않게 http 문맥이나 상태 문구를 요구
_HTTP_RULES = [
    ("401", "http", f"로그인이 필요한 영상입니다. 브라우저에서 로그인한 뒤 {_LOGIN_HINT}"),
    ("403", "http", f"사이트가 접근을 막았습니다. {_LOGIN_HINT}"),
    ("404", "http", "주소를 찾을 수 없습니다. URL이 정확한지, 영상이 삭제되지 않았는지 확인하세요."),
    ("410", "http", "영상이 삭제됐거나 더 이상 제공되지 않습니다. 브라우저에서 재생되는지 먼저 확인하세요."),
    ("416", "http", "이어받기 위치가 맞지 않아 서버가 거절했습니다. 다시 시도하면 처음부터 받습니다."),
    ("429", "rate_limited", "사이트가 요청이 너무 많다고 막았습니다(429). 보통 몇 분에서 한 시간 뒤 풀립니다. 연달아 다시 누르지 말고 잠시 기다렸다 한 번만 시도하세요. 대기열의 다음 항목은 자동으로 쉬었다 이어받지만, 막힌 이 항목은 잠시 뒤 직접 다시 시도해야 합니다."),
    ("451", "http", "법적 사유로 이 지역에서는 볼 수 없는 영상입니다."),
    ("503", "http", "사이트가 일시적으로 응답하지 않습니다. 잠시 뒤 다시 시도하세요."),
    ("500", "http", "사이트 서버 오류입니다. 잠시 뒤 다시 시도하세요."),
    ("502", "http", "사이트 서버 오류입니다. 잠시 뒤 다시 시도하세요."),
    ("504", "http", "사이트 응답이 늦어 시간 초과됐습니다. 잠시 뒤 다시 시도하세요."),
]
_HTTP_WORDS = r"(forbidden|not found|gone|unauthorized|too many|service unavailable|internal server error|bad gateway|gateway timeout|proxy authentication required|range not satisfiable)"

def _match_error(e):
    """오류를 (카테고리, 안내문구)로 분류. 해당 없으면 None."""
    # URL 자체에 든 단어(password-reset, ssl.example.com 등)를 원인으로 오진단하지 않게 제거
    low = _URL_RE.sub(" ", str(e)[:4000].lower())
    if re.search(r"http[^0-9]{0,16}429\b|^429\b|\b429\s+(too many|error|not a bot)|too many requests|rate.?limit", low):  # URL은 이미 제거됨
        # "429 + sign in"처럼 섞이면 로그인으로 오분류돼 백오프가 안 걸린다. 429를 먼저 본다.
        return "rate_limited", ("사이트가 요청이 너무 많다고 막았습니다(429). 보통 몇 분에서 한 시간 뒤 풀립니다. "
                                "연달아 다시 누르지 말고 잠시 기다렸다 한 번만 시도하세요. "
                                "대기열의 다음 항목은 자동으로 쉬었다 이어받지만, 막힌 이 항목은 잠시 뒤 직접 다시 시도해야 합니다.")
    if "[generic]" in low and "no video formats found" in low:
        # 일반 웹페이지에서 영상을 못 찾은 것: 파일 종류·화질을 바꿔도 소용없다 (v2.3)
        return "not_found", ("이 페이지에서 받을 수 있는 영상을 찾지 못했습니다. 영상이 재생되는 페이지 주소인지 확인하고, "
                             "사람 확인·로그인이 필요한 사이트면 [창으로 찾기]로 다시 시도하세요.")
    # errno/winerror는 부분문자열이면 errno 111(연결 거부)이 errno 1(권한)로 오진단된다 (55회차)
    _errno = re.search(r"\berrno\s*(\d+)\b|\bwinerror\s*(\d+)\b", low)
    if _errno:
        _code = int(_errno.group(1) or _errno.group(2))
        _win = _errno.group(2) is not None
        if _win and _code in (53, 59, 64, 10054, 10060, 10061):
            return "network", "연결이 끊겼습니다. 인터넷 연결을 확인하고 다시 시도하세요. 사이트가 차단한 경우일 수도 있습니다."
        if not _win and _code in (10054, 10060, 10061, 104, 110, 111, 101, 100, 10051, 10065):
            return "network", "연결이 끊겼습니다. 인터넷 연결을 확인하고 다시 시도하세요. 사이트가 차단한 경우일 수도 있습니다."
        if _code == 11001 or (not _win and _code in (-2,)):
            return "dns", "사이트 주소를 찾지 못했습니다. 인터넷 연결과 주소 철자를 확인하세요."
        if (not _win and _code in (27, 28)) or (_win and _code == 112):  # 27=파일 크기 제한/쿼터
            return "disk", "디스크 공간이 부족하거나 파일 크기 제한에 걸렸습니다. 저장 폴더의 여유 공간을 확인하세요."
        if (not _win and _code in (2, 20)) or (_win and _code in (2, 3)):  # 없음/폴더 아님: 폴더 소실 등
            return "permission", "저장 폴더를 찾을 수 없거나 폴더가 아닙니다. 폴더가 있는지 확인하고 다른 폴더를 고르세요."
        if (_win and _code == 206) or (not _win and _code == 36):
            return "path_too_long", "저장 경로가 너무 깁니다. 더 짧은 경로의 폴더(예: 다운로드 폴더)를 고르세요."
        if (not _win and _code in (1, 13, 21, 30)) or (_win and _code in (5, 32, 123)):  # 21=폴더, 30=읽기전용
            return "permission", "저장 폴더에 쓸 수 없습니다. 다른 폴더를 고르거나, 열려 있는 파일을 닫으세요."
    for cat, keys, msg in _ERROR_RULES:
        if any(k in low for k in keys):
            return cat, msg
    for code, cat, msg in _HTTP_RULES:
        if re.search(r"http[^0-9]{0,16}" + code + r"\b|\b" + code + r"\s+" + _HTTP_WORDS, low):
            return cat, msg
    if re.search(r"\bdrm\b", low):
        return "drm", "DRM 보호 영상은 다운로드할 수 없습니다."
    if re.search(r"\bprivate\b", low):
        return "private", f"비공개 영상입니다. 볼 권한이 있는 계정으로 브라우저에 로그인한 뒤 {_LOGIN_HINT}"
    if any(k in low for k in ("connection", "timed out", "timeout", "10054", "connection reset",
                              "incomplete read", "network error")):
        return "network", "연결이 끊겼습니다. 인터넷 연결을 확인하고 다시 시도하세요. 사이트가 차단한 경우일 수도 있습니다."
    return None

def translate_error(e) -> str:
    """영문 오류를 원인+해결법 한국어 안내로 변환."""
    matched = _match_error(e)
    if matched:
        return matched[1]
    msg = _CONTROL_RE.sub(" ", mask_secrets(str(e))).strip()
    if re.search(r"[가-힣]", msg) and not re.search(r"(?i)\b(error|exception|traceback)\b", msg):
        return msg[:300]  # 이미 한국어 안내인 오류를 "원본 오류"로 또 감싸지 않음
    return f"실패했습니다. 원본 오류: {msg[:300]}"

# 오류 카테고리: 안내 문구와 분리된 기계 판독용 분류 (재시도/로그 통계용)
ERROR_CATEGORIES = ("unsupported", "cookie", "bot", "conversion", "ffmpeg", "password", "paid", "live",
                    "geo", "login", "format", "gone", "not_found", "blocked", "extractor",
                    "disk", "permission", "ssl", "dns", "proxy", "http", "rate_limited", "drm", "private", "network",
                    "fragment", "redirect", "exists", "path_too_long", "unknown")
def error_category(e) -> str:
    """오류를 카테고리 코드로 분류. translate_error의 안내와 같은 기준을 따른다."""
    matched = _match_error(e)
    return matched[0] if matched else "unknown"

class _QuietLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass

class _CollectLogger(_QuietLogger):
    """재생목록 ignoreerrors로 삼켜지는 항목 오류(429 등)를 모은다."""
    def __init__(self):
        self.messages = []
        self.rate_messages = []  # 절단 전 엄격 패턴으로 분류한 429 원문(앞부분)
        self.auth_messages = []  # 재생목록 ignoreerrors에 삼켜진 쿠키/403/로그인 오류
        self.sidecar_files = []  # 이번 실행이 쓴 자막/썸네일 경로 (실패 시 고아 정리용, 66회차)
        self.media_files = []  # 이번 실행의 영상 Destination 경로 (temp/포맷 잔재 특정용)
        self.skipped_existing = 0
        self.live_rejected = 0  # match_filter가 라이브를 거부한 수 (69회차)
        self.limit_rejected = 0  # 중첩 재생목록 전역 상한으로 건너뛴 수 (70회차 A)
        self.existing_rejected = 0  # 기존 파일 보호로 거부한 수 (69회차)
        self.before_snapshot = {}
    def _add(self, msg):
        full = str(msg)
        if len(full) > 8192:
            # 거대 로그 한 줄이 정규식 검사를 선형으로 늦추지 않게 머리+꼬리만
            # 검사한다. 429 패턴은 뒤쪽에도 있을 수 있다 (68회차 A)
            full = full[:4096] + " " + full[-4096:]
        # 제목 문구("요청 과다(429) 강의")가 든 무관한 경고를 429로 오탐하지 않게
        # HTTP 문맥 패턴만 보고, 긴 경고 뒤쪽 429도 절단 전에 잡는다.
        if re.search(r"(?i)http[^0-9]{0,16}429\b|\b429\s+(too many|error)|too many requests|rate.?limit", full):
            if len(self.rate_messages) < 20:
                self.rate_messages.append(full[:500])
        if re.search(r"(?i)failed to load cookies|could not copy|cookies database|http[^0-9]{0,16}403\b|sign in|login required", full):
            if len(self.auth_messages) < 20:
                self.auth_messages.append(full[:500])
        if len(self.messages) < 200:  # 재생목록 대량 오류로 메모리 무상한 방지
            self.messages.append(full[:500])
    def warning(self, msg):
        _trace_add(f"[yt-dlp 경고] {msg}")
        self._add(msg)
    def error(self, msg):
        _trace_add(f"[yt-dlp 오류] {msg}")
        self._add(msg)
    def debug(self, msg):
        if str(msg).startswith("[") and not str(msg).startswith(("[download]  ", "[debug]")):
            _trace_add(f"[yt-dlp] {msg}")
        # 같은 이름 파일이 있어 yt-dlp가 조용히 건너뛴 경우를 잡는다 (65회차).
        # to_screen이 logger.debug로 보낸다. 다른 영상이면 자막만 새것으로
        # 바뀌는 불일치 세트가 된다.
        if "has already been downloaded" in str(msg):
            self.skipped_existing = getattr(self, "skipped_existing", 0) + 1
        if "실시간 방송(라이브)이라 받지 않습니다" in str(msg):
            self.live_rejected = getattr(self, "live_rejected", 0) + 1
        if "이미 같은 영상이 있어 건너뜁니다" in str(msg):
            self.existing_rejected = getattr(self, "existing_rejected", 0) + 1
        if "개수 제한을 넘어 건너뜁니다" in str(msg):
            self.limit_rejected = getattr(self, "limit_rejected", 0) + 1
        # 자막/썸네일은 영상보다 먼저 쓰인다. 영상이 실패하면 고아로 남으므로
        # 이번 실행이 쓴 경로만 정확히 기록해 둔다 (66회차 재현).
        _msg = str(msg)
        if len(_msg) > 8192:
            _msg = _msg[:8192]  # 거대 경로 문자열 무상한 보관 방지 (68회차 A)
        _m = re.search(r"Writing (?:video subtitles|video thumbnail.*?) to: (.+)$", _msg)
        if _m and len(self.sidecar_files) < 5000 and len(_m.group(1)) <= 4096:
            _p = _m.group(1).strip()
            if _p not in self.sidecar_files:  # 상한 500이면 큰 재생목록 후반 정리 누락 (70회차 A)
                self.sidecar_files.append(_p)
        _m = re.search(r"(?:Destination:|Merging formats into) \"?(.+?)\"?$", _msg)
        if _m and len(self.media_files) < 5000 and len(_m.group(1)) <= 4096:
            _p = _m.group(1).strip()
            if _p not in self.media_files:
                self.media_files.append(_p)

def _collector_error(collector):
    """ignoreerrors에 삼켜진 수집 메시지 중 실제 실패 원인을 고른다.

    자막 없음 같은 경고만 있으면 None. 429를 우선하고, 그다음 분류 가능한
    첫 오류를 쓴다. 전부 실패한 재생목록/정보 확인이 generic 안내로
    뭉개져 폴백까지 실행되던 것 방지 (64회차)."""
    if collector is None:
        return None
    if getattr(collector, "rate_messages", None):
        return collector.rate_messages[0]
    for m in getattr(collector, "messages", []) or []:
        if error_category(m) != "unknown":
            return m
    for m in getattr(collector, "auth_messages", []) or []:
        return m
    return None

class Cancelled(Exception):
    pass

class DownloadResult(tuple):
    """(성공여부, 메시지) 튜플 호환 + 구조화 필드.

    제목에 "HTTP 429 error" 같은 문구가 든 성공 영상을 문자열 분류로
    쿨다운 처리하던 오탐(49회차 재현)을 막는다. 호출 쪽은 ok,msg 언팩을
    그대로 쓰면서 result.rate_limited/category/partial을 본다."""
    def __new__(cls, ok, message, category=None, rate_limited=False,
                retry_after=None, partial=False, cancelled=False):
        self = super().__new__(cls, (bool(ok), str(message)))
        self.ok, self.message = bool(ok), str(message)
        self.category = category or ("cancelled" if cancelled else "ok" if ok else "unknown")
        self.rate_limited = bool(rate_limited)
        self.retry_after = retry_after
        self.partial = bool(partial)
        self.cancelled = bool(cancelled)
        self.files = []  # 실제 저장된 파일 (download_one이 채운다)
        self.log_file = ""  # 실패하면 원인 분석용 기록 파일 (download_one이 채운다)
        return self

def is_rate_limited(err) -> bool:
    """429/요청 과다 여부. 구조화 결과가 있으면 그 필드가 우선이다.

    문자열(예외/안내 문구)은 기존 분류를 따른다. 성공 제목 문자열을
    직접 넘기면 여전히 오탐할 수 있어, 다운로드 결과는 DownloadResult로
    전달하는 것이 원칙이다."""
    if err is None:
        return False
    if isinstance(err, DownloadResult):
        return err.rate_limited
    if "요청이 너무 많" in str(err) or "요청 과다(429)" in str(err):
        return True  # 부분 성공 note도 쿨다운 대상
    return error_category(err) == "rate_limited"

def next_backoff(prev_seconds) -> int:
    """429 연속 발생 시 대기 시간(초): 60→120→240→480→600 상한."""
    try:
        prev = int(prev_seconds or 0) if math.isfinite(float(prev_seconds or 0)) else 600
    except (TypeError, ValueError, OverflowError):
        prev = 0
    return 60 if prev <= 0 else min(600, prev * 2)

class DownloadQueue:
    """순서 변경 가능한 스레드 안전 대기열.

    queue.Queue(FIFO)는 순서 변경/개별 삭제가 안 돼 일반인이 급한 영상을
    먼저 받을 수 없었다. 작업마다 id를 부여해 이동/삭제/맨앞 이동을 지원한다.
    항목: {"id", "url", "settings", "cancel"} dict.
    """
    def __init__(self):
        self._cond = threading.Condition()
        self._items = []
        self._next_id = 1
        self._paused = False
        self._inflight = {}  # 꺼냈지만 완료 ack 전인 항목 (persist 누락 방지)

    def put(self, url, settings, cancel, front=False):
        with self._cond:
            # 호출자가 같은 dict를 재사용/변경해도 대기 항목이 바뀌지 않게 복사 (66회차 A)
            job = {"id": self._next_id, "url": url,
                   "settings": dict(settings) if isinstance(settings, dict) else settings,
                   "cancel": cancel}
            self._next_id += 1
            if front:
                self._items.insert(0, job)
            else:
                self._items.append(job)
            self._cond.notify_all()
            return job["id"]

    def put_front(self, job, index=None):
        """꺼낸 job을 원래 위치에 되돌린다 (멈춤 재확인에서 순서가 바뀌지 않게)."""
        with self._cond:
            self._inflight.pop(job["id"], None)
            at = 0 if index is None else max(0, min(int(index), len(self._items)))
            self._items.insert(at, job)
            self._cond.notify_all()

    def get(self, timeout=None):
        with self._cond:
            if not self._cond.wait_for(lambda: bool(self._items) and not self._paused, timeout=timeout):
                return None
            job = self._items.pop(0)
            job["_orig_index"] = 0
            self._inflight[job["id"]] = job
            return job

    def set_paused(self, paused: bool):
        """대기열 멈추기: 받는 중인 항목은 끝내고 다음 항목을 시작하지 않는다."""
        with self._cond:
            self._paused = bool(paused)
            self._cond.notify_all()

    def is_paused(self) -> bool:
        with self._cond:
            return self._paused

    def refresh_sensitive(self, proxy, cookie_file) -> int:
        """대기 중 항목의 프록시/쿠키 파일만 현재 설정으로 교체 (복원 시점
        설정 읽기 실패로 빈 값이 박힌 항목이 프록시를 우회하지 않게)."""
        with self._cond:
            for j in self._items:
                if isinstance(j.get("settings"), dict):
                    j["settings"] = {**j["settings"], "proxy": proxy, "cookie_file": cookie_file}
            return len(self._items)

    def clear(self) -> int:
        with self._cond:
            n = len(self._items)
            self._items.clear()
            return n

    def __len__(self):
        with self._cond:
            return len(self._items)

    def snapshot(self):
        """대기 중 항목 목록 복사본 (id/url+설정 요약, 취소 이벤트는 노출 안 함)."""
        with self._cond:
            out = []
            for j in self._items:
                st = j.get("settings") if isinstance(j.get("settings"), dict) else {}
                out.append({"id": j["id"], "url": j["url"],
                            "quality": st.get("quality"), "format": st.get("format"), "audio_quality": st.get("audio_quality"),
                            "audio_only": bool(st.get("audio_only")),
                            "out_dir": st.get("out_dir")})
            return out

    def urls(self):
        """대기+받는 중(in-flight) 주소. 중복 판정에서 받는 중 항목이 빠지면
        busy 이벤트 전에 같은 주소를 또 넣을 수 있다."""
        with self._cond:
            return [j["url"] for j in list(self._inflight.values()) + self._items]

    def items_full(self):
        """저장용 전체 항목 복사본 (in-flight 먼저, 그다음 대기 중)."""
        with self._cond:
            jobs = list(self._inflight.values()) + self._items
            return [{"url": j["url"], "settings": dict(j["settings"] or {})} for j in jobs]

    def pop_id(self, job_id):
        """특정 id 항목만 꺼낸다 (쿨다운 건너뛰기 토큰을 그 항목에 묶기 위함).
        이미 삭제/시작됐거나 멈춤 상태면 None."""
        with self._cond:
            if self._paused:
                return None
            i = self._index(job_id)
            if i < 0:
                return None
            job = self._items.pop(i)
            job["_orig_index"] = i
            self._inflight[job["id"]] = job
            return job

    def get_ready(self, is_ready, timeout=None):
        """is_ready(url)이 참인 첫 항목을 꺼낸다. 전부 쿨다운이면 None.

        429로 쉬는 호스트 항목 뒤에 다른 사이트 항목이 있어도
        그 항목부터 받을 수 있게 순서에서 건너뛴다."""
        with self._cond:
            if not self._cond.wait_for(
                    lambda: (not self._paused and any(is_ready(j["url"]) for j in self._items)),
                    timeout=timeout):
                return None
            for i, j in enumerate(self._items):
                if is_ready(j["url"]):
                    job = self._items.pop(i)
                    job["_orig_index"] = i
                    self._inflight[job["id"]] = job
                    return job
            return None

    def complete(self, job_id) -> None:
        """완료 ack: in-flight 레지스트리에서 제거 (그 전에는 persist에 포함)."""
        with self._cond:
            self._inflight.pop(job_id, None)

    def _index(self, job_id):
        for i, j in enumerate(self._items):
            if j["id"] == job_id:
                return i
        return -1

    def move(self, job_id, delta) -> bool:
        """delta만큼 이동 (-1 위로, +1 아래로). 이미 시작됐거나 경계면 False."""
        with self._cond:
            i = self._index(job_id)
            if i < 0:
                return False
            j = max(0, min(len(self._items) - 1, i + int(delta)))
            if j == i:
                return False
            self._items.insert(j, self._items.pop(i))
            return True

    def move_to_front(self, job_id) -> bool:
        with self._cond:
            i = self._index(job_id)
            if i <= 0:
                return False
            self._items.insert(0, self._items.pop(i))
            return True

    def remove(self, job_id) -> bool:
        with self._cond:
            i = self._index(job_id)
            if i < 0:
                return False
            del self._items[i]
            return True

# ---------- 대기열/실패 목록 저장·복원 ----------
QUEUE_FILE = APP_DIR / "queue.json"
_QUEUE_LOCK = threading.Lock()
_QUEUE_TTL_DAYS = 30
_SECRET_WORDS = ("token", "auth", "session", "secret", "signature", "password", "passwd", "hdnt", "credential")

def _url_has_secret(url) -> bool:
    """토큰/세션 든 주소인지. fragment·세미콜론·파라미터명 변형까지 본다."""
    try:
        p = urlparse(url)
    except Exception:
        return True
    if p.username or p.password:
        return True
    if re.search(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}", unquote(url)):
        return True  # 경로에 박힌 JWT 서명 주소 (64회차)
    if re.search(r"(?i)/(token|secret|session|auth|signature)/[^/]{4,}", p.path) or re.search(r"(?i)(hmac=|exp=\d+~|~hmac|hdntl=)", p.path):
        return True  # 경로에 박힌 토큰 (cdn.../token/SECRET/v.mp4)
    frag = p.fragment.lower()
    if any(w in frag for w in _SECRET_WORDS):
        return True
    for pair in re.split(r"[&;]", p.query):
        key, _, val = pair.partition("=")
        key = key.lower()
        if key in _SENSITIVE_PARAMS or any(w in key for w in _SECRET_WORDS):
            return True
        if val and ("%" in val or "?" in val) and _url_has_secret(unquote(val)):
            return True  # redirect=https%3A%2F%2F...%3Ftoken%3D... 중첩 주소
    redacted = redact_url(url)
    return redacted.rstrip("?&") != url.rstrip("?&")

_URL_CHECK_CACHE = {}
def _url_checks(url):
    """(is_url, has_secret, canonical) 반복 persist 캐시 (60회차).
    쿼리/프래그먼트/자격증명 든 주소는 비밀 잔존 방지를 위해 캐시하지 않는다."""
    if any(c in url for c in "?#@") or len(url) > 500:
        return is_url(url), _url_has_secret(url), canonical_url_key(url)
    hit = _URL_CHECK_CACHE.get(url)
    if hit is None:
        if len(_URL_CHECK_CACHE) >= 8192:
            _URL_CHECK_CACHE.clear()
        hit = (is_url(url), _url_has_secret(url), canonical_url_key(url))
        _URL_CHECK_CACHE[url] = hit
    return hit

def _settings_fp(settings):
    try:
        return tuple(sorted((str(k), type(v).__name__, v) for k, v in settings.items()
                            if v is None or isinstance(v, (str, int, float, bool))))
    except Exception:
        return None

def _clean_queue_items(items, cap):
    """저장/복원용 항목 정리. 토큰 주소 제외, 민감 설정(프록시/쿠키 파일) 제거.

    settings가 없으면 None으로 남겨 복원 쪽이 현재 설정을 쓰게 한다
    (기본값 쿠키 chrome이 사용자 선택을 덮지 않게)."""
    out, seen, _vcache = [], set(), {}
    for it in items or []:
        if len(out) >= cap:
            break
        reason = None
        if isinstance(it, dict):
            url, settings, reason = it.get("url"), it.get("settings"), it.get("reason")
        elif isinstance(it, (list, tuple)) and it:
            url, settings = it[0], it[1] if len(it) > 1 else None
            reason = it[2] if len(it) > 2 else None
        else:
            continue
        if not isinstance(url, str):
            continue
        url = _clean_str(url.strip())
        if len(url) > 4000:
            continue
        _ok_url, _secret, key = _url_checks(url)
        if not _ok_url or _secret:
            continue  # 긴 주소는 잘라서 깨뜨리지 말고 제외. 토큰 주소는 파일에 남기지 않음
        if key in seen:
            continue
        seen.add(key)
        if isinstance(settings, dict):
            fp = _settings_fp(settings)
            if fp is not None and len(fp) != len(settings):
                fp = None  # 비스칼라 값이 섞이면 캐시 키로 쓰지 않음
            if fp is not None and fp in _vcache:
                clean = dict(_vcache[fp])
            else:
                clean = validate_settings(settings)
                clean["proxy"] = ""       # 비밀번호 든 프록시를 항목마다 복제하지 않음
                clean["cookie_file"] = ""  # 복원 시 현재 설정으로 채움
                if clean.get("referer") and _url_has_secret(clean["referer"]):
                    clean["referer"] = ""  # 토큰 든 페이지 주소는 파일에 남기지 않음
                if clean.get("page_url") and _url_has_secret(clean["page_url"]):
                    clean["page_url"] = ""
                clean["req_headers"] = {k: v for k, v in (clean.get("req_headers") or {}).items()
                                        if k.lower() not in ("authorization",) and not re.search(r"(?i)token|auth|sig|key|session", k)}
                if fp is not None and len(_vcache) < 64:
                    _vcache[fp] = dict(clean)
        else:
            clean = None
        item = {"url": url, "settings": clean}
        if isinstance(reason, str) and reason:
            item["reason"] = mask_secrets(_clean_str(reason))[:200]
        out.append(item)
    return out

def _read_queue_raw():
    raw = _loads_loose(QUEUE_FILE.read_bytes())
    return raw if isinstance(raw, dict) else None


def _pack_queue_items(items, table, table_index):
    """동일 설정을 테이블에 한 번만 저장 (1000개 대기열 파일/쓰기 비용 절감)."""
    packed = []
    for it in items:
        settings = it.get("settings")
        entry = {"url": it["url"]}
        if isinstance(settings, dict):
            fp = _settings_fp(settings)
            if fp is None or len(fp) != len(settings):
                fp = json.dumps(settings, sort_keys=True, ensure_ascii=False, default=str)
            if fp not in table_index:
                table_index[fp] = len(table); table.append(settings)
            entry["settings_ref"] = table_index[fp]
        else:
            entry["settings"] = None
        if it.get("reason"):
            entry["reason"] = it["reason"]
        packed.append(entry)
    return packed

def _unpack_queue_items(items, table):
    out = []
    for it in items or []:
        if isinstance(it, dict) and "settings_ref" in it:
            ref = it.get("settings_ref")
            settings = table[ref] if type(ref) is int and 0 <= ref < len(table) else None
            entry = {"url": it.get("url"), "settings": settings}
            if it.get("reason"):
                entry["reason"] = it["reason"]
            out.append(entry)
        else:
            out.append(it)
    return out

def _cooldown_remaining(raw, saved_at):
    """저장된 쿨다운 {host: 초 또는 {remain,level}} -> 현재 남은 값으로 환산."""
    out = {}
    if not isinstance(raw, dict) or not saved_at:
        return out
    try:
        parsed = datetime.fromisoformat(saved_at)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
        elapsed = (datetime.now().astimezone() - parsed).total_seconds()
        if elapsed < -3600:  # 대기열 복원과 같은 허용 범위 (시계 역행 시 쿨다운만 사라지지 않게)
            return out  # 미래 시각: 쿨다운을 부풀리지 않음
        elapsed = max(0, elapsed)
    except Exception:
        return out
    for host, v in list(raw.items())[:500]:  # 호스트 수 상한 (거대 파일 방어)
        if isinstance(v, dict):
            remain, level = v.get("remain"), v.get("level")
            at, cleared_at = v.get("at"), v.get("cleared_at")
            until_ep = v.get("until")
            host_elapsed = elapsed
            if type(until_ep) in (int, float) and math.isfinite(until_ep):
                if until_ep > time.time() + 3600:
                    until_ep = None  # 비정상 until은 폐기: 로드마다 3600 재생산 방지
                    remain = 3600
                else:
                    remain = until_ep - time.time()
                    if elapsed == 0 and type(v.get("remain")) in (int, float) \
                            and math.isfinite(v["remain"]):
                        # saved_at이 미래(시계 역행)면 until 환산이 remain을
                        # 부풀릴 수 있다. 저장 당시 남은 값을 상한으로 (68회차 A)
                        remain = min(remain, float(v["remain"]))
                host_elapsed = 0
        else:
            remain, level, at, cleared_at, until_ep = v, None, None, None, None
            host_elapsed = elapsed
        # 해제 tombstone: 성공으로 지운 쿨다운이 stale 스냅샷으로 부활하지 않게
        # 1시간 동안 "지워짐" 기록을 유지한다 (50회차).
        if type(cleared_at) in (int, float) and math.isfinite(cleared_at) \
                and 0 <= time.time() - cleared_at <= 3600:
            out[str(host)[:200]] = {"remain": 0, "cleared_at": float(cleared_at)}
            continue
        if type(remain) in (int, float) and math.isfinite(remain) and remain - host_elapsed > 0:
            entry = {"remain": min(3600, math.ceil(remain - host_elapsed))}
            if type(level) in (int, float) and math.isfinite(level) and level > 0:
                entry["level"] = min(600, int(level))
            if type(at) in (int, float) and math.isfinite(at) and at > 0:
                entry["at"] = min(float(at), time.time())  # 미래 at 클램프
            if type(until_ep) in (int, float) and math.isfinite(until_ep):
                entry["until"] = float(until_ep)
            out[str(host)[:200]] = entry
    return out

class QueueSaveResult(tuple):
    """(성공, generation) 튜플 + truncated 속성. 기존 언패킹 호환 유지."""
    def __new__(cls, ok, generation, truncated=0):
        self = super().__new__(cls, (ok, generation))
        self.truncated = truncated
        return self

def save_queue_state(pending, failed, base_generation=None, cooldown=None, timeout=5.0,
                     cooldown_authoritative=False):
    """대기/실패 저장. 반환: (성공, 새 generation).

    base_generation이 파일의 현재 세대와 다르면 다른 인스턴스가 바꾼
    것이므로 stale 스냅샷으로 덮지 않고 (False, 현재세대)를 반환한다.
    호출 쪽은 현재 세대를 그대로 채택하면 안 된다(다음 저장이 상대
    대기열을 지운다). 재로드+병합 후 다시 저장해야 한다.
    쿨다운은 기존 파일 값과 호스트별 max로 병합한다.
    미래 스키마 파일은 건드리지 않는다."""
    with _QUEUE_LOCK, _file_lock("queue.lock", timeout=timeout) as locked:
        if not locked:
            return QueueSaveResult(False, base_generation)
        try:
            _ensure_app_dir()
            current_gen, existing_cooldown = 0, {}
            try:
                _st = QUEUE_FILE.stat()
                if not __import__("stat").S_ISREG(_st.st_mode):
                    return QueueSaveResult(False, base_generation)  # FIFO 등: 건드리지 않음
                if _st.st_size > 20 * 1024 * 1024:
                    raise ValueError("대기열 파일이 비정상적으로 큼")
                raw = _read_queue_raw()
                if raw is None:
                    _quarantine(QUEUE_FILE, "queue")  # 비-dict 손상 흔적 보존
                elif raw:
                    _schema = raw.get("schema_version", 1)
                    if type(_schema) is not int or _schema < 1:
                        _quarantine(QUEUE_FILE, "queue"); raw = None
                    elif _schema > 1:
                        log("대기열 파일이 더 새 버전이라 저장하지 않았습니다.", level="WARN")
                        return QueueSaveResult(False, base_generation)
                    else:
                        # 미래 saved_at 파일은 시계가 고쳐질 때까지 덮지 않는다
                        try:
                            _parsed = datetime.fromisoformat(raw.get("saved_at"))
                            if _parsed.tzinfo is None:
                                _parsed = _parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
                            if (datetime.now().astimezone() - _parsed).total_seconds() < -3600:
                                log("저장 시각이 미래인 대기열이라 저장하지 않았습니다.", level="WARN")
                                return QueueSaveResult(False, base_generation)
                        except Exception:
                            pass  # saved_at 손상은 load 쪽 격리 대상; 저장은 세대 검사로 진행
                    gen = raw.get("generation", 0) if raw else 0
                    if type(gen) is not int or gen < 0:
                        _quarantine(QUEUE_FILE, "queue")  # 세대 손상: 조용히 덮지 않음
                        raw = None
                    elif raw:
                        current_gen = gen
                        existing_cooldown = _cooldown_remaining(raw.get("cooldown"), raw.get("saved_at"))
            except FileNotFoundError:
                pass
            except ValueError:
                _quarantine(QUEUE_FILE, "queue")
            except OSError:
                # 일시 읽기 오류(백신/공유 위반)를 빈 대기열로 오인해
                # 기존 대기열·쿨다운을 덮어쓰면 안 된다 (50회차 재현).
                log("대기열 파일을 지금 읽을 수 없어 저장을 건너뜁니다.", level="WARN")
                return QueueSaveResult(False, base_generation)
            except Exception:
                pass
            if base_generation is not None and current_gen != base_generation:
                log("대기열 저장 건너뜀: 다른 프로그램이 먼저 바꿨습니다.", level="WARN")
                return QueueSaveResult(False, current_gen)
            # 쿨다운 병합은 기록/해제 시각이 최신인 쪽이 이긴다 (50회차).
            # authoritative 스냅샷도 다른 프로세스가 그 뒤에 기록/해제한
            # 호스트를 stale 값으로 되돌리지 않는다. 시각 없는 구형 항목은
            # 기존처럼 remain max로 병합한다.
            merged_cooldown = {} if cooldown_authoritative else dict(existing_cooldown)
            if cooldown_authoritative:
                # 스냅샷에 없는 호스트는 해제된 것으로 보되, 파일 쪽 기록이
                # 스냅샷보다 최신이면(at/cleared_at) 파일 값을 지킨다.
                snap_hosts = {str(h)[:200] for h in (cooldown or {})}
                for host, old in existing_cooldown.items():
                    if host not in snap_hosts and (old.get("at") or old.get("cleared_at")):
                        merged_cooldown[host] = old
            for host, v in (cooldown or {}).items():
                host = str(host)[:200]
                if isinstance(v, dict):
                    remain, level = v.get("remain"), v.get("level")
                    at, cleared_at = v.get("at"), v.get("cleared_at")
                    until_ep = v.get("until")
                    if type(until_ep) in (int, float) and math.isfinite(until_ep):
                        remain = until_ep - time.time()
                else:
                    remain, level, at, cleared_at, until_ep = v, None, None, None, None
                old = merged_cooldown.get(host)
                old_ts = (old or {}).get("cleared_at") or (old or {}).get("at") or 0
                if type(cleared_at) in (int, float) and math.isfinite(cleared_at) \
                        and 0 <= time.time() - cleared_at <= 3600:
                    if cleared_at >= old_ts:
                        merged_cooldown[host] = {"remain": 0, "cleared_at": float(cleared_at)}
                    continue
                if type(remain) in (int, float) and math.isfinite(remain) and remain > 0:
                    entry = {"remain": max(1, min(3600, int(remain)))}
                    if type(level) in (int, float) and math.isfinite(level) and level > 0:
                        entry["level"] = min(600, int(level))
                    if type(at) in (int, float) and math.isfinite(at) and at > 0:
                        entry["at"] = min(float(at), time.time())  # 미래 at 클램프
                    if type(until_ep) in (int, float) and math.isfinite(until_ep):
                        entry["until"] = float(until_ep)
                    if old is None:
                        merged_cooldown[host] = entry
                    elif old.get("cleared_at") and (entry.get("at") or 0) <= old["cleared_at"]:
                        pass  # 해제보다 오래된 기록은 부활시키지 않는다
                    elif entry.get("at") and old_ts and entry["at"] < old_ts:
                        pass  # 더 최신 기록이 이미 있다
                    elif entry["remain"] > old.get("remain", 0) or entry.get("at"):
                        merged_cooldown[host] = entry
            _pend_all = _clean_queue_items(pending, len(pending or []) or 1)
            _fail_all = _clean_queue_items(failed, len(failed or []) or 1)
            _truncated = max(0, len(_pend_all) - 5000) + max(0, len(_fail_all) - 100)
            if _truncated:
                log(f"대기열 저장 상한을 넘어 {_truncated}개는 저장되지 않습니다.", level="WARN")
            table, table_index = [], {}
            data = {"schema_version": 1, "generation": current_gen + 1,
                    "saved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "settings_table": table,
                    "pending": _pack_queue_items(_pend_all[:5000], table, table_index),
                    "failed": _pack_queue_items(_fail_all[:100], table, table_index),
                    "cooldown": merged_cooldown}
            _atomic_write_json(QUEUE_FILE, data, compact=True)
            return QueueSaveResult(True, current_gen + 1, truncated=_truncated)
        except Exception:
            return QueueSaveResult(False, base_generation)

def load_queue_state(readonly=False):
    """(대기, 실패, generation, 쿨다운{host:남은초}). 손상/없음/만료면 빈 값.

    락을 못 잡으면 -2(일시 오류)로 반환한다. 읽지도 못했는데 gen 0으로
    성공처럼 보이면 remove/sync가 거짓 True를 낸다 (57회차 A).
    미래 스키마만 -1(저장 금지), FIFO/미래 saved_at은 -2(재확인 가능).
    readonly면 토큰 스크럽 재작성도 하지 않는다 (병합 경로는 읽기 전용)."""
    with _file_lock("queue.lock", timeout=2.0) as locked:
        if not locked:
            return [], [], -2, {}
        try:
            _st = QUEUE_FILE.stat()
            if not __import__("stat").S_ISREG(_st.st_mode):
                return [], [], -2, {}  # FIFO 등: 교체되면 다시 읽을 수 있게 -2
            if _st.st_size > 20 * 1024 * 1024:
                raise ValueError("대기열 파일이 비정상적으로 큼")
            raw = _read_queue_raw()
            if raw is None:
                raise ValueError("형식 오류")
            schema = raw.get("schema_version", 1)
            if type(schema) is not int or schema < 1:
                raise ValueError("스키마 형식 오류")  # 격리 (조용히 덮지 않음)
            if schema > 1:
                log("대기열 파일이 더 새 버전이라 읽지 않았습니다.", level="WARN")
                return [], [], -1, {}  # -1: 저장 금지 sentinel (미래 파일 파괴 방지)
            gen_raw = raw.get("generation", 0)
            if type(gen_raw) is not int or gen_raw < 0:
                raise ValueError("세대 형식 오류")
            for _k in ("pending", "failed", "settings_table"):
                if _k in raw and not isinstance(raw[_k], list):
                    raise ValueError(f"{_k} 형식 오류")
            saved_at = raw.get("saved_at")
            try:
                parsed = datetime.fromisoformat(saved_at)
            except Exception:
                raise ValueError("저장 시각 형식 오류")  # 손상: 격리 후 gen 0 (영구 -1 방지)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
            age = datetime.now().astimezone() - parsed
            if age.total_seconds() < -3600:
                log("저장 시각이 미래인 대기열이라 불러오지 않았습니다 (덮어쓰기 방지).")
                return [], [], -2, {}  # 시계가 고쳐지면 다시 읽을 수 있게 -2
            if age.total_seconds() > _QUEUE_TTL_DAYS * 86400:
                log("오래된 대기열이라 불러오지 않았습니다.")
                return [], [], gen_raw, {}
            table = raw.get("settings_table") or []
            _pend_raw = _unpack_queue_items(raw.get("pending"), table)
            _fail_raw = _unpack_queue_items(raw.get("failed"), table)
            _pend_all = _clean_queue_items(_pend_raw, len(_pend_raw) or 1)
            _fail_all = _clean_queue_items(_fail_raw, len(_fail_raw) or 1)
            pending, failed = _pend_all[:5000], _fail_all[:100]
            generation = gen_raw
            cooldown = _cooldown_remaining(raw.get("cooldown"), saved_at)
            # 원본에 토큰/민감 설정이 섞여 있었으면 정리본으로 다시 써서 잔존을 없앤다.
            # 단, 상한 절단만으로는 재작성하지 않는다 (읽기만으로 5001개가
            # 파일에서 파괴적으로 잘리던 문제, 57회차 A2). 재작성 시 세대 증가.
            if not readonly:
                _t2, _i2 = [], {}
                _clean_packed = (_pack_queue_items(_pend_all, _t2, _i2),
                                 _pack_queue_items(_fail_all, _t2, _i2), _t2)
                if _clean_packed != (raw.get("pending") or [], raw.get("failed") or [],
                                     raw.get("settings_table") or []):
                    try:
                        _table, _idx = [], {}
                        _atomic_write_json(QUEUE_FILE, {**raw, "generation": gen_raw + 1,
                            "settings_table": _table,
                            "pending": _pack_queue_items(_pend_all, _table, _idx),
                            "failed": _pack_queue_items(_fail_all, _table, _idx)}, compact=True)
                        generation = gen_raw + 1
                    except Exception:
                        pass
            return pending, failed, generation, cooldown
        except FileNotFoundError:
            return [], [], 0, {}
        except OSError:
            # -2: 일시 잠금/읽기 오류. -1(미래 스키마 등 영구 저장 금지)과
            # 구분해야 GUI가 영원히 persist를 포기하지 않고 재시도한다 (57회차).
            return [], [], -2, {}
        except Exception:
            _quarantine(QUEUE_FILE, "queue")
            return [], [], 0, {}

def _load_queue_state_retry(attempts=3, delay=0.2, readonly=False):
    """일시 읽기 오류(-2)만 짧게 재시도한다. 미래 스키마(-1)는 재시도하지 않는다."""
    result = load_queue_state(readonly=readonly)
    for _ in range(max(0, attempts - 1)):
        if result[2] != -2:
            break
        time.sleep(delay)
        result = load_queue_state(readonly=readonly)
    return result

def clear_queue_state() -> bool:
    """대기열 파일 삭제. 미래 스키마/미래 saved_at/FIFO는 지우지 않는다."""
    with _QUEUE_LOCK, _file_lock("queue.lock", timeout=2.0) as locked:
        if not locked:
            return False
        try:
            _st = QUEUE_FILE.stat()
            if not __import__("stat").S_ISREG(_st.st_mode):
                return False
            raw = _read_queue_raw()
            if isinstance(raw, dict):
                if type(raw.get("schema_version", 1)) is int and raw.get("schema_version", 1) > 1:
                    return False
                try:
                    _parsed = datetime.fromisoformat(raw.get("saved_at"))
                    if _parsed.tzinfo is None:
                        _parsed = _parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
                    if (datetime.now().astimezone() - _parsed).total_seconds() < -3600:
                        return False
                except Exception:
                    pass
        except FileNotFoundError:
            return True
        except Exception:
            pass
        with contextlib.suppress(Exception):
            QUEUE_FILE.unlink(missing_ok=True)
        return not QUEUE_FILE.exists()

# ---------- 호스트별 429 쿨다운 ----------
def host_of(url) -> str:
    try:
        host = _norm_host(urlparse(str(url)).hostname or "").removeprefix("www.")
        # 같은 서비스의 별칭 호스트는 같은 쿨다운으로 (youtu.be로 우회 재시도 방지)
        return {"youtu.be": "youtube.com", "m.youtube.com": "youtube.com",
                "music.youtube.com": "youtube.com", "tv.youtube.com": "youtube.com",
                "youtube-nocookie.com": "youtube.com", "x.com": "twitter.com",
                "mobile.twitter.com": "twitter.com", "fb.watch": "facebook.com",
                "m.facebook.com": "facebook.com", "player.vimeo.com": "vimeo.com"}.get(host, host)
    except Exception:
        return ""

def _retry_after_value(err, depth=0):
    """오류 체인에서 Retry-After 원본 값 탐색.

    yt-dlp는 DownloadError.exc_info -> ExtractorError.cause ->
    HTTPError.response.headers 형태로 헤더를 들고 있는 경우가 많다.
    urllib HTTPError는 .headers를 직접 가진다."""
    if err is None or depth > 6:
        return None
    if isinstance(err, dict):
        for k in ("Retry-After", "retry-after"):
            if err.get(k) is not None:
                return err[k]
        return None
    for attr in ("headers", "hdrs"):
        headers = getattr(err, attr, None)
        if headers is not None:
            with contextlib.suppress(Exception):
                v = headers.get("Retry-After") or headers.get("retry-after")
                if v is not None:
                    return v
    response = getattr(err, "response", None)
    if response is not None and response is not err:
        v = _retry_after_value(response, depth + 1)
        if v is not None:
            return v
    exc_info = getattr(err, "exc_info", None)
    if exc_info and len(exc_info) > 1 and exc_info[1] is not err:
        v = _retry_after_value(exc_info[1], depth + 1)
        if v is not None:
            return v
    for attr in ("cause", "__cause__", "__context__"):
        nxt = getattr(err, attr, None)
        if nxt is not None and nxt is not err:
            v = _retry_after_value(nxt, depth + 1)
            if v is not None:
                return v
    return None

def parse_retry_after(err, now=None):
    """오류/헤더에서 Retry-After 초를 추출. 없으면 None. 상한 3600초."""
    value = _retry_after_value(err)
    if value is None:
        text = str(err or "")
        m = re.search(r"(?i)retry[- ]after\s*[:=]?\s*([A-Za-z]{3},[^\n]+?(?:GMT|[+-]\d{4}))", text)
        if m:
            value = m.group(1)
        else:
            m = (re.search(r"(?i)retry[- ]after\s*[:=]?\s*(\d{1,9}(?:\.\d{1,3})?)\s*(minutes?|mins?|seconds?|secs?)?", text)
                 or re.search(r"안내한 대기 시간은 약 (\d{1,6})초", text))
            if m:
                mult = 60 if (m.lastindex and m.lastindex >= 2 and m.group(2)
                              and m.group(2).lower().startswith("min")) else 1
                return max(0, min(3600, int(float(m.group(1)) * mult)))
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
        if value is None:
            return None
    if isinstance(value, bytes):
        value = value.decode("ascii", "ignore")
    value = str(value).strip()
    _m = re.fullmatch(r"(\d{1,9}(?:\.\d{1,3})?)\s*(minutes?|mins?|seconds?|secs?)?", value, re.I)
    if _m:
        mult = 60 if (_m.group(2) and _m.group(2).lower().startswith("min")) else 1
        return max(0, min(3600, int(float(_m.group(1)) * mult)))
    try:
        from email.utils import parsedate_to_datetime
        when = parsedate_to_datetime(value)
        if when is None:
            return None
        if when.tzinfo is None:
            from datetime import timezone as _tz
            when = when.replace(tzinfo=_tz.utc)  # HTTP-date 무시간대는 UTC로 간주
        base = now if now is not None else datetime.now(when.tzinfo)
        if base.tzinfo is None:
            from datetime import timezone as _tz
            base = base.replace(tzinfo=_tz.utc)
        return max(0, min(3600, int((when - base).total_seconds())))
    except Exception:
        return None

class HostCooldown:
    """호스트별 429 쿨다운. 다른 사이트 항목은 쉬지 않고 바로 받는다.

    기존에는 429 한 번에 전체 대기열이 쉬어, 유튜브가 막히면
    네이버 영상까지 기다렸다. Retry-After가 있으면 그 값을 우선한다."""
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._until = {}   # host -> 쿨다운 종료 시각
        self._level = {}   # host -> 연속 429 백오프 단계(초). Retry-After 값과는 분리
        self._last = {}    # host -> 마지막 429 시각 (오래 지나면 단계 감쇠)
        self._at = {}      # host -> 기록 벽시계 epoch (다중 프로세스 병합용)
        self._cleared = {} # host -> 해제 벽시계 epoch (tombstone, 부활 방지)

    def record_rate_limited(self, url, err=None, retry_after=None) -> int:
        """429 기록. retry_after를 명시하면 메시지 문자열을 파싱하지 않는다
        (제목 속 Retry-After 문구가 쿨다운을 부풀리는 것 방지, 49회차)."""
        host = host_of(url)
        retry = parse_retry_after(retry_after) if isinstance(retry_after, (str, bytes)) else (retry_after if retry_after is not None else parse_retry_after(err))
        with self._lock:
            now = self._clock()
            if now - self._last.get(host, now) > 3600:
                self._level.pop(host, None)  # 한 시간 넘게 조용했으면 단계 초기화
            self._last[host] = now
            level = next_backoff(self._level.get(host, 0))
            self._level[host] = level
            # Retry-After가 짧아도 최소 백오프는 지키고, 길면 그만큼 쉰다
            wait = max(level, retry) if retry is not None else level
            wait = max(1, min(3600, int(wait)))
            # 더 긴 기존 쿨다운(Retry-After 3600 등)을 짧은 새 기록으로 단축하지 않는다
            self._until[host] = max(self._until.get(host, 0), now + wait)
            wait = max(wait, int(self._until[host] - now))
            self._at[host] = time.time()
            self._cleared.pop(host, None)
            return wait

    def wait_seconds(self, url) -> int:
        host = host_of(url)
        with self._lock:
            remain = self._until.get(host, 0) - self._clock()
            return max(0, math.ceil(remain)) if remain > 0 else 0

    def snapshot(self) -> dict:
        """저장용 {host: {remain, level}}. 재시작이 백오프 우회가 되지 않게.
        remain(Retry-After 포함)과 level(연속 단계)을 분리해, 긴
        Retry-After 뒤 재시작에서 단계가 600으로 부풀지 않게 한다."""
        now = self._clock()
        with self._lock:
            for h in [h for h, u in self._until.items() if u <= now]:
                self._until.pop(h, None)  # 만료 항목 누적 방지 (level/last는 감쇠용 유지)
            wall = time.time()
            out = {h: {"remain": math.ceil(until - now),
                        **({"level": self._level[h]} if self._level.get(h) else {}),
                        **({"at": self._at[h]} if self._at.get(h) else {}),
                        "until": round(wall + (until - now))}
                    for h, until in self._until.items() if until > now}
            for h, ts in list(self._cleared.items()):
                if time.time() - ts > 3600:
                    self._cleared.pop(h, None)
                elif h not in out:
                    out[h] = {"remain": 0, "cleared_at": ts}
            return out

    def restore(self, cooldown) -> None:
        now = self._clock()
        with self._lock:
            for host, v in (cooldown or {}).items():
                if isinstance(v, dict):
                    remain, level = v.get("remain"), v.get("level")
                    at, cleared_at = v.get("at"), v.get("cleared_at")
                    until_ep = v.get("until")
                    if type(until_ep) in (int, float) and math.isfinite(until_ep):
                        remain = until_ep - time.time()
                else:
                    remain, level, at, cleared_at, until_ep = v, None, None, None, None
                host = host_of(f"https://{host}/") or str(host)
                if isinstance(cleared_at, (int, float)) and cleared_at > 0:
                    # 해제 tombstone이 내 기록보다 최신이면 쿨다운을 지운다
                    if cleared_at >= self._at.get(host, 0) and cleared_at >= self._cleared.get(host, 0):
                        self._until.pop(host, None); self._level.pop(host, None)
                        self._last.pop(host, None); self._at.pop(host, None)
                        self._cleared[host] = float(cleared_at)
                    continue
                if isinstance(remain, (int, float)) and remain > 0:
                    if isinstance(at, (int, float)) and at <= self._cleared.get(host, 0):
                        continue  # 해제보다 오래된 기록은 부활시키지 않는다
                    if isinstance(at, (int, float)) and at == self._at.get(host) \
                            and host in self._until:
                        continue  # 같은 기록 재병합으로 만료가 연장되지 않게
                    until = now + min(3600, remain)
                    if until > self._until.get(host, 0):
                        self._until[host] = until
                    if isinstance(level, (int, float)) and level > 0:
                        self._level[host] = max(self._level.get(host, 0), min(600, int(level)))
                    if isinstance(at, (int, float)) and at > 0:
                        self._at[host] = max(self._at.get(host, 0), float(at))
                        self._cleared.pop(host, None)
                    self._last[host] = now

    def record_success(self, url) -> None:
        host = host_of(url)
        with self._lock:
            self._until.pop(host, None)
            self._level.pop(host, None)
            self._last.pop(host, None)
            self._at.pop(host, None)
            self._cleared[host] = time.time()  # tombstone 항상 (파일에만 있던 쿨다운 부활 방지)

def _valid_proxy(proxy: str) -> bool:
    """프록시 주소 형식 검증. 잘못된 프록시를 조용히 지우면 직접 접속으로 새므로 명시 오류용."""
    p = urlparse(proxy)
    if p.scheme != "http" or not p.hostname:  # socks/https 프록시는 폴백 경로가 지원 못 해 명시 거부 (62회차)
        return False
    if any(c.isspace() for c in proxy):
        return False
    if p.path not in ("", "/") or p.query or p.fragment:
        return False  # fragment 등이 붙으면 urllib 프록시 파싱이 깨진다 (72회차 A13)
    try:
        port = p.port  # 잘못된 포트면 ValueError
    except ValueError:
        return False
    return port is None or 1 <= port <= 65535

def _final_ext(settings):
    """후처리 뒤 최종 파일 확장자 (점 없음)."""
    fmt = settings.get("format", "mp4")
    if settings.get("audio_only") or fmt in AUDIO_FORMATS:
        return fmt if fmt in AUDIO_FORMATS else "mp3"
    return fmt if fmt in ("mp4", "webm", "mkv") else "mp4"

def _prune_subtitle_variants(info):
    """요청 자막을 언어당 하나로 정리: 정확(ko) > 원본(ko-orig) > 지역(ko-KR).
    subtitleslangs 패턴만으로는 변형이 전부 선택돼 언어당 여러 파일이 된다 (69회차)."""
    if not isinstance(info, dict):
        return
    subs = info.get("requested_subtitles")
    if not isinstance(subs, dict) or len(subs) <= 1:
        return
    def _rank(lang):
        low = str(lang).lower()
        base = low.split("-", 1)[0]
        if low == base:
            return (base, 0, "")
        if low == base + "-orig":
            return (base, 1, "")
        prefer = {"ko-kr": 0, "en-us": 0}.get(low, 1)
        return (base, 2, f"{prefer}:{low}")
    _manual = info.get("subtitles") if isinstance(info.get("subtitles"), dict) else {}
    best = {}
    for lang in subs:
        base, rank, tie = _rank(lang)
        if base not in ("ko", "en"):
            continue  # 우리가 요청한 언어만 정리, 그 외는 건드리지 않음
        # 수동 자막이 자동 자막보다 정확하다: 정확도 순위보다 수동 여부를 먼저 (70회차 A)
        key = (0 if lang in _manual else 1, rank, tie)
        if base not in best or key < best[base][0]:
            best[base] = (key, lang)
    keep = {lang for _key, lang in best.values()}
    info["requested_subtitles"] = {k: v for k, v in subs.items()
                                   if str(k).lower().split("-", 1)[0] not in ("ko", "en") or k in keep}

def _apply_format_opts(opts, settings, ffmpeg):
    """파일 종류/음원/재생목록/썸네일/자막 등 후처리 옵션."""
    fmt = settings.get("format", "mp4")
    audio = bool(settings.get("audio_only")) or fmt in AUDIO_FORMATS
    if audio:
        codec = fmt if fmt in AUDIO_FORMATS else "mp3"
        pp = {"key": "FFmpegExtractAudio", "preferredcodec": "vorbis" if codec == "ogg" else codec}
        aq = str(settings.get("audio_quality") or "320")
        if codec in ("mp3", "m4a", "opus"):
            # 원본(best): mp3는 최고 VBR(V0), m4a/opus는 같은 코덱이면 다시 인코딩 없이 그대로 담는다
            pp["preferredquality"] = "0" if aq == "best" else aq
        opts["postprocessors"] = [pp]
        if settings.get("add_metadata") and ffmpeg:
            opts["postprocessors"].append({"key": "FFmpegMetadata", "add_metadata": True,
                                           "add_chapters": False, "add_infojson": False})
        if settings.get("embed_cover") and ffmpeg and codec != "wav":
            # yt-dlp 커버 넣기: mp3=ffmpeg, m4a=mutagen 또는 ffprobe+ffmpeg, opus/flac=mutagen만.
            # 도구가 없으면 커버 단계에서 받은 음원까지 실패 처리되므로 미리 빼고 커버 없이 저장한다.
            if codec in ("opus", "flac") and not _has_mutagen():
                log("앨범 커버: Opus/FLAC에 커버를 넣으려면 mutagen이 필요해 커버 없이 저장합니다.", level="WARN")
            elif codec == "m4a" and not _has_mutagen() and not _probe_beside(ffmpeg):
                log("앨범 커버: M4A에 커버를 넣을 도구(mutagen/ffprobe)가 없어 커버 없이 저장합니다.", level="WARN")
            else:
                opts["writethumbnail"] = True  # 앨범 커버로 넣은 뒤 그림 파일은 지운다
                opts["postprocessors"].append({"key": "EmbedThumbnail", "already_have_thumbnail": False})
    elif fmt in ("mp4", "webm", "mkv"):
        opts["merge_output_format"] = fmt
        if ffmpeg:  # 단일 파일로 받아도 선택한 컨테이너로 맞춤 (조용한 확장자 불일치 방지)
            opts["postprocessors"] = [{"key": "FFmpegVideoRemuxer", "preferedformat": fmt}]  # 재인코딩이 아닌 컨테이너 교체만
    if settings.get("playlist"):
        opts["playlistend"] = int(settings.get("playlist_limit") or 100)  # 무한 재생목록 방지 상한
    if settings.get("thumbnail") and not (audio and settings.get("embed_cover")):
        opts["writethumbnail"] = True
        if ffmpeg and (audio or fmt in ("mp4", "mkv", "m4a", "mp3")):  # webm은 썸네일 임베드 미지원
            opts.setdefault("postprocessors", []).append(
                {"key": "EmbedThumbnail", "already_have_thumbnail": True})  # 별도 파일도 남김
    if settings.get("embed_chapters") and ffmpeg:
        opts["postprocessors"] = opts.get("postprocessors", []) + [
            {"key": "FFmpegMetadata", "add_chapters": True, "add_metadata": False,
             "add_infojson": False}]  # 챕터만: 제목/설명까지 몰래 임베드 방지 (70회차 A)
    opts["final_ext"] = _final_ext(settings)  # 기존 최종 파일(mkv 등)을 yt-dlp가 먼저 알아보게 (69회차)
    if settings.get("subtitles"):
        # ko-KR/en-US/ko-orig만 있는 영상도 잡히게 패턴 확장. 변형 중복은
        # match_filter의 _prune_subtitle_variants가 언어당 하나로 정리한다.
        opts.update({"writesubtitles": True, "writeautomaticsub": True,
                     "subtitleslangs": ["ko", "ko-orig", "ko-.+", "en", "en-orig", "en-.+"],
                     "subtitlesformat": "srt/vtt/ttml/ass/best"})  # json3만 골라 변환 실패 방지 (70회차 A)
        if ffmpeg:
            opts.setdefault("postprocessors", []).append(
                {"key": "FFmpegSubtitlesConvertor", "format": "srt"})
    return audio


def validate_cookie_file(path) -> str:
    """쿠키 파일 내용 검증. 문제 있으면 한국어 안내, 정상이면 빈 문자열.
    존재만 확인하면 기록 파일 등 엉뚱한 파일을 골라도 조용히 무시됐다."""
    try:
        fp = Path(str(path)).expanduser()
        if not fp.is_file():
            return f"쿠키 파일을 찾을 수 없습니다: {path}"
        if fp.stat().st_size > 5 * 1024 * 1024:
            return "쿠키 파일이 너무 큽니다. Netscape 형식 쿠키 파일을 고르세요."
        _raw = fp.read_bytes()  # 5MB 상한 안에서 전체 스캔 (유효 쿠키가 뒤쪽에 있어도)
        if _raw[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"):
            lines = _raw.decode("utf-32", "ignore").splitlines()
        elif _raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            lines = _raw.decode("utf-16", "ignore").splitlines()
        else:
            lines = _raw.decode("utf-8", "surrogateescape").splitlines()  # 헤더 경로와 동일 판정
    except OSError as e:
        return f"쿠키 파일을 읽을 수 없습니다: {e.strerror or e}"
    import time as _time
    saw_cookie = False
    for line in lines:
        line = line.strip()
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        _dom = parts[0].lstrip(".").lower().rstrip(".") if parts else ""
        if len(parts) >= 7 and ("." in parts[0] or _dom == "localhost") and parts[5].strip() \
                and not re.search(r"[\s:;\x00-\x1f\x7f]", parts[5]) and _dom not in _PUBLIC_SUFFIXES:
            try:
                f"{parts[5]}={parts[6]}".encode("latin-1")
            except UnicodeEncodeError:
                saw_cookie = True
                continue
            saw_cookie = True  # 빈 이름/공개접미사 쿠키는 헤더로 안 나가므로 유효로 세지 않음
            try:
                expiry = float(parts[4])
                while math.isfinite(expiry) and expiry > 1e12:  # 밀리초/마이크로초 형식은 헤더 경로와 같은 기준으로
                    expiry /= 1000
            except ValueError:
                continue
            if not math.isfinite(expiry):
                continue  # inf 만료는 헤더 경로도 제외하므로 유효로 세지 않음 (67회차 A)
            if expiry == 0 or expiry > _time.time():
                return ""  # 먼 미래 만료(9999년 등)도 유효. 헤더 경로와 같은 기준 (63회차)
    if saw_cookie:
        return "쿠키가 전부 만료됐습니다. 브라우저에서 다시 로그인한 뒤 쿠키 파일을 새로 내보내세요."
    return "쿠키 파일 형식이 아닙니다. 브라우저 확장으로 내보낸 Netscape 형식 쿠키 파일을 고르세요."

def _apply_access_opts(opts, settings, cookies):
    """쿠키/프록시/속도 제한. 잘못된 값은 조용히 지우지 않고 명시 오류."""
    if cookies and cookies not in ("none", "file"):
        opts["cookiesfrombrowser"] = (cookies,)
    if settings.get("speed_limit_kbps"):
        opts["ratelimit"] = int(settings["speed_limit_kbps"]) * 1024
        opts["concurrent_fragment_downloads"] = 1  # ratelimit은 연결별이라 동시 조각만큼 새는 것 방지
    opts["proxy"] = ""  # 환경변수 프록시가 몰래 적용되지 않게 명시
    if settings.get("proxy"):
        if not _valid_proxy(settings["proxy"]):
            raise ValueError("프록시 주소 형식이 잘못됐습니다 (예: http://127.0.0.1:8080). 고급 설정에서 확인하세요.")
        opts["proxy"] = settings["proxy"]
    if settings.get("cookie_file") and cookies is not None:
        # 쿠키 파일은 브라우저 선택과 독립. override=None(쿠키 없이 재시도)일 때만 제외
        problem = validate_cookie_file(settings["cookie_file"])
        if problem:
            raise ValueError(problem)
        opts["cookiefile"] = settings["cookie_file"]
        opts.pop("cookiesfrombrowser", None)

def _is_direct_media_url(u) -> bool:
    return isinstance(u, str) and bool(re.search(
        r"\.(?:mp4|webm|mkv|mov|m4v|mp3|m4a|avi|ts|m3u8|mpd)$", urlparse(u).path, re.I))

_ID_MARKER_MAP = {":": "：", "/": "⧸", "\\": "⧹", "?": "？", "*": "＊",
                  "<": "＜", ">": "＞", '"': "＂", "|": "｜"}
def _sanitize_id_marker(vid) -> str:
    """yt-dlp windowsfilenames가 파일명에 쓰는 id 표기. 원본 id로 마커를
    찾으면 a:b 같은 id의 기존 파일을 못 알아보고 삭제/덮어쓴다 (70회차 A)."""
    return "".join(_ID_MARKER_MAP.get(c, c) for c in str(vid) if ord(c) >= 32 and ord(c) != 127)


def connection_counts(settings) -> tuple:
    """(조각 동시 수, 직접 파일 연결 수). 속도 제한이 켜져 있으면 둘 다 1:
    yt-dlp의 ratelimit은 연결별이라 연결 수만큼 제한이 새어 나간다."""
    if settings.get("speed_limit_kbps"):
        return 1, 1
    n = int(settings.get("connections") or 0)
    if n <= 0:
        return AUTO_FRAGMENT_CONNECTIONS, AUTO_HTTP_CONNECTIONS
    n = max(1, min(MAX_CONNECTIONS, n))
    return n, n

_FASTDL_READY = [False]
def _install_fastdl():
    """직접 파일을 여러 연결로 받는 다운로더를 yt-dlp에 한 번 등록한다."""
    if not _FASTDL_READY[0]:
        try:
            import fastdl
            _FASTDL_READY[0] = bool(fastdl.install())
        except Exception as e:
            log(f"나눠 받기 다운로더를 쓰지 못해 한 연결로 받습니다: {e}")
            _FASTDL_READY[0] = True  # 매번 다시 시도하지 않는다
    return _FASTDL_READY[0]

# ---------- 브라우저 쿠키 캐시 (v2.1 속도 최적화) ----------
# yt-dlp는 YoutubeDL을 만들 때마다 브라우저 쿠키 DB를 복사·복호화한다(크롬은
# 항목마다 수백 ms~수 초). 대기열의 영상마다, 정보 확인·영상 찾기마다 반복되던
# 이 비용을 줄이려고 성공한 결과만 메모리에 잠깐(10분) 둔다. 실패는 담지 않아
# 기존 쿠키 폴백 흐름(쿠키 없이 재시도 등)이 그대로 동작한다. 디스크에는 쓰지 않는다.
_COOKIE_JAR_TTL = 600
_COOKIE_JAR_CACHE = {}
_COOKIE_JAR_LOCK = threading.Lock()

def _clear_cookie_cache():
    with _COOKIE_JAR_LOCK:
        _COOKIE_JAR_CACHE.clear()

def _new_ydl(yt_dlp, opts):
    """YoutubeDL 생성. 브라우저 쿠키를 쓰면 최근에 읽은 쿠키를 다시 쓴다."""
    ydl = yt_dlp.YoutubeDL(opts)
    spec = opts.get("cookiesfrombrowser")
    if not spec or opts.get("cookiefile") or not isinstance(spec, (tuple, list)):
        return ydl  # 쿠키 파일과 섞이는 경우는 yt-dlp에 맡긴다 (파일 읽기는 빠르다)
    try:
        from yt_dlp.cookies import YoutubeDLCookieJar, load_cookies
        _real = getattr(sys.modules.get("yt_dlp.YoutubeDL"), "YoutubeDL", None)
        if _real is None or not isinstance(ydl, _real) or "cookiejar" in getattr(ydl, "__dict__", {"cookiejar": 1}):
            return ydl  # 테스트 대역이거나 이미 쿠키를 읽은 객체
    except Exception:
        return ydl
    key = tuple(spec)
    now = time.monotonic()
    with _COOKIE_JAR_LOCK:
        hit = _COOKIE_JAR_CACHE.get(key)
        if hit and now - hit[1] > _COOKIE_JAR_TTL:
            _COOKIE_JAR_CACHE.pop(key, None); hit = None
    if hit is None:
        try:
            jar = load_cookies(None, spec, ydl)
        except Exception as error:
            # yt-dlp의 cookiejar 속성과 같은 방식으로 알리고 올린다 (오류 분류 동일)
            cause = error.__context__ or error
            import traceback as _tb
            try:
                ydl.report_error(str(cause), tb="".join(_tb.format_exception(cause)))
            finally:
                with contextlib.suppress(Exception):
                    ydl.close()
            raise
        with _COOKIE_JAR_LOCK:
            _COOKIE_JAR_CACHE[key] = (jar, now)
    else:
        jar = hit[0]
    copy = YoutubeDLCookieJar()  # 실행끼리 Set-Cookie가 섞이지 않게 복사본을 준다
    for c in list(jar):
        copy.set_cookie(c)
    ydl.__dict__["cookiejar"] = copy  # functools.cached_property 자리에 미리 넣는다
    return ydl


def build_opts(settings: dict, progress_hook=None, cookies_override="__keep__", create_dir=True, _outtmpl_suffix="") -> dict:
    settings = validate_settings(settings)
    _install_fastdl()
    out = Path(settings["out_dir"])
    if out.exists() and not out.is_dir():
        raise ValueError(f"저장 위치가 폴더가 아닙니다: {out} (파일입니다). 다른 폴더를 선택하세요.")
    try:
        if create_dir:
            out.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ValueError(f"저장 폴더를 만들 수 없습니다: {out} ({e.strerror or e}). 다른 폴더를 선택하세요.") from None
    ffmpeg = has_ffmpeg()
    fmt = settings.get("format", "mp4")
    audio = bool(settings.get("audio_only")) or fmt in AUDIO_FORMATS
    opts = {
        "paths": {"home": str(out)}, "outtmpl": (("%(playlist_index&{:03d} - |)s%(title,display_id,id|영상).40s [%(id,display_id|unknown)s]" if settings.get("playlist") else "%(title,display_id,id|영상).40s [%(id,display_id|unknown)s]") + _outtmpl_suffix + ".%(ext)s"),
        "noplaylist": not settings.get("playlist"),
        "format": format_selector(settings.get("quality", "최고화질"), audio, ffmpeg, fmt),
        **({"format_sort": [f"res:{_QUALITY_CAP[settings.get('quality')]}"]}
           if not audio and settings.get("quality") in _QUALITY_CAP else {}),
        "retries": 5, "fragment_retries": 5, "extractor_retries": 3, "continuedl": True,
        "socket_timeout": 30, "retry_sleep_functions": {"http": lambda n: min(30, 2 ** n)},
        "ignoreerrors": bool(settings.get("playlist")),
        "merge_output_format": "mp4",
        "quiet": True, "no_warnings": True, "logger": _QuietLogger(),
        # 동시 연결 (v2.1 속도 최적화): HLS/DASH 조각과 직접 파일 나눠 받기
        "concurrent_fragment_downloads": connection_counts(settings)[0],
        "vd_http_connections": connection_counts(settings)[1],
        # 조각 하나라도 못 받으면 조용히 건너뛰고 완전 성공으로 보고하지 않는다.
        # ffmpeg 다운로더는 이 옵션을 전파하지 못해 HLS는 native로 강제한다
        # (라이브는 match_filter에서 거부하므로 ffmpeg 고아도 생기지 않는다, 69회차).
        "skip_unavailable_fragments": False,
        "hls_prefer_native": True,
        "external_downloader": {"m3u8": "native"},
        "overwrites": False,
        "windowsfilenames": True,
        "trim_file_name": 100,
    }
    # generic 페이지에 같은 미디어가 두 번 실리면 yt-dlp가 항목 2개로
    # 같은 파일을 두 번 저장한다 (65회차 재현). 같은 미디어 URL의 두 번째
    # 항목을 건너뛴다. 재생목록 모드에서는 직접 미디어 파일 주소일 때만
    # 중복으로 본다. 실제 재생목록에 같은 영상 페이지가 두 번 있는 건
    # 사용자가 의도한 중복일 수 있어 건드리지 않는다 (66회차).
    # incomplete 단계는 url이 비어 있어 판정하지 않는다.
    _seen_media = set()
    _playlist_mode = bool(settings.get("playlist"))
    _accepted = [0]  # 중첩 재생목록 전역 상한 카운터 (70회차 A)
    _limit = int(settings.get("playlist_limit") or 100) if _playlist_mode else 0
    _existing_cache = [None]
    def _existing_names():
        # 재생목록은 항목마다 폴더를 다시 읽지 않게 한 번만, 단일은 매번 새로 본다
        if _playlist_mode and _existing_cache[0] is not None:
            return _existing_cache[0]
        names = []
        with contextlib.suppress(Exception):
            names = [f.name for f in out.iterdir() if f.is_file()]
        if _playlist_mode:
            _existing_cache[0] = names
        return names
    def _match_filter(info, *, incomplete=False):
        if incomplete or not isinstance(info, dict):
            return None
        # 라이브는 시작 전에 거부한다. 받기 시작하면 끝이 없고 취소 훅도
        # 불리지 않으며 ffmpeg가 고아로 남는다 (69회차 재현). generic m3u8도
        # is_live/live_status로 잡힌다.
        if info.get("is_live") is True or info.get("live_status") in ("is_live", "is_upcoming"):
            info["_vd_rejected"] = "live"  # 검증에서 실패로 세지 않게 표시 (70회차 A)
            return "실시간 방송(라이브)이라 받지 않습니다. 방송이 끝나 다시보기가 올라온 뒤 시도하세요"
        _prune_subtitle_variants(info)
        u = info.get("url")
        if isinstance(u, str) and u and not (_playlist_mode and not _is_direct_media_url(u)):
            key = canonical_url_key(u)
            if key.startswith("http://"):
                key = "https://" + key[7:]  # 같은 페이지의 http/https 변형은 같은 미디어
            if key in _seen_media:
                return "같은 영상이 페이지에 중복으로 있어 건너뜁니다"
            _seen_media.add(key)
        if _playlist_mode and not info.get("entries"):
            # playlistend는 하위 목록마다 적용돼 중첩이면 상한이 곱셈으로 는다 (70회차 A)
            if _accepted[0] >= _limit:
                info["_vd_rejected"] = "limit"
                return "개수 제한을 넘어 건너뜁니다"
            _accepted[0] += 1
        # 기존 파일 보호 (69회차): 같은 [id] 파일이 이미 있으면 yt-dlp가
        # 건너뛴 뒤에도 리먹스 후처리가 기존 mp4를 mkv로 바꾸며 지우거나,
        # 최종 mkv를 조용히 덮어쓴다. 시작 전에 거부하고 호출 쪽이 새 이름으로
        # 다시 받아 기존 파일을 그대로 둔다. 재생목록은 기존 항목 건너뛰기가
        # 정상 흐름이라(final_ext로 최종 파일부터 확인) 거부하지 않는다.
        if not _playlist_mode:
            vid = info.get("id") or info.get("display_id")
            if vid and str(vid) != "unknown":
                marker = f"[{_sanitize_id_marker(vid)}]{_outtmpl_suffix}"  # yt-dlp windowsfilenames 변환과 맞춤 (70회차 A)
                for name in _existing_names():
                    stem, dot, ext = name.rpartition(".")
                    if dot and stem.endswith(marker) and ("." + ext.lower()) in _MEDIA_FILE_EXTS:
                        return "이미 같은 영상이 있어 건너뜁니다"
        return None
    opts["match_filter"] = _match_filter
    _ff = ffmpeg_path()
    if _ff:  # 번들 ffmpeg를 yt-dlp가 PATH보다 먼저 쓰게 위치를 명시한다
        opts["ffmpeg_location"] = str(Path(_ff).parent)
    cookies = settings.get("cookies") if cookies_override == "__keep__" else cookies_override
    _apply_format_opts(opts, settings, ffmpeg)
    _apply_access_opts(opts, settings, cookies)
    if settings.get("referer") or settings.get("req_headers"):
        # 영상을 실은 페이지에서 왔다고 알려야 주는 서버(핫링크 방지)가 많다. 브라우저로 찾은
        # 영상은 브라우저가 실제로 보낸 헤더(토큰·Origin·User-Agent)를 그대로 다시 보낸다
        hh = dict(settings.get("req_headers") or {})
        if settings.get("referer"):
            hh["Referer"] = settings["referer"]
        opts["http_headers"] = hh
    if settings.get("title_hint"):
        # 직접 찾은 영상은 제목이 index·playlist 같은 파일 이름이라 페이지 제목으로 바꾼다
        try:
            from yt_dlp.postprocessor import MetadataParserPP
            opts.setdefault("postprocessors", []).insert(0, {
                "key": "MetadataParser", "when": "pre_process",
                "actions": [(MetadataParserPP.Actions.REPLACE, "title", r"(?s)^.*$",
                             settings["title_hint"].replace("\\", "\\\\"))]})
        except Exception:
            pass
    if progress_hook:
        opts["progress_hooks"] = [progress_hook]
    return opts

_COOKIE_FAIL_KEYS = ("cookie", "could not copy", "403", "410", "sign in", "login")  # "locked"는 blocked 오탐이라 단어 경계로 따로
_AUTH_FAIL_KEYS = ("403", "410", "sign in", "login", "private", "age")
def _next_cookie_attempt(cookies, chosen, err):
    """실패 후 다음 시도 쿠키 값. 재시도 안 하면 "__stop__".
    쿠키 문제면 쿠키 없이, 인증/차단 문제면 쿠키 켜서 한 번만.
    사용자가 '사용 안 함'을 골랐으면 쿠키를 몰래 읽지 않는다."""
    if str(err).startswith(("쿠키 파일", "프록시")):
        return "__stop__"  # 설정 오류를 경로 속 login/403 문자열로 쿠키 실패 오인 금지
    if is_rate_limited(err):
        return "__stop__"  # 429에서 쿠키 바꿔 즉시 재시도하면 차단만 길어진다
    if error_category(err) == "bot":
        return "__stop__"  # "Sign in to confirm you're not a bot"의 sign in에 속아 재요청 금지
    low = _URL_RE.sub(" ", str(err).lower())
    if cookies and (any(k in low for k in _COOKIE_FAIL_KEYS) or re.search(r"\blocked\b", low)):
        return None  # 만료된 쿠키가 오히려 막는 경우 쿠키 없이 재시도
    if not cookies and chosen != "none" and any(k in low for k in _AUTH_FAIL_KEYS):
        return "chrome"
    return "__stop__"

def _verify_result_files(info):
    """성공 보고 전 실제 파일 실존 확인. 재생목록 부분 실패도 잡는다.
    반환: 부분 실패 안내 문자열 또는 "" (전부 실패면 예외)."""
    if not info or not isinstance(info, dict):
        raise RuntimeError("다운로드 결과가 없습니다. 주소와 로그인 상태를 확인하세요.")
    def _as_list(v):
        if isinstance(v, (list, tuple)):
            return list(v)
        if v is not None and not isinstance(v, (str, bytes, dict)):
            try:
                return list(v)
            except TypeError:
                return None
        return None
    _entries_cache = {}
    def _entries_of(node):
        # 제너레이터 entries는 한 번만 소비해 물질화 (중첩 포함, 66회차 A)
        if not isinstance(node, dict):
            return None
        if id(node) not in _entries_cache:
            _entries_cache[id(node)] = _as_list(node.get("entries"))
            if _entries_cache[id(node)] is not None \
                    and not isinstance(node.get("entries"), (list, tuple)):
                node["entries"] = _entries_cache[id(node)]  # 뒤쪽 수집이 빈 제너레이터를 보지 않게
        return _entries_cache[id(node)]
    def leaf_entries(node, _depth=0, _seen=None):
        if _depth > 10:  # 자기참조/깊은 중첩으로 RecursionError 방지 (65회차)
            return [node]
        _seen = _seen if _seen is not None else set()
        if id(node) in _seen:
            return []
        _seen.add(id(node))
        entries = _entries_of(node)
        if entries is not None:
            out = []
            for e in entries:
                out.extend(leaf_entries(e, _depth + 1, _seen)
                           if isinstance(e, dict) and _entries_of(e) is not None else [e])
            return out
        return [node]
    entries = _entries_of(info)
    if entries is not None:
        leaves = []
        for e in entries:
            leaves.extend(leaf_entries(e) if isinstance(e, dict)
                          and _entries_of(e) is not None else [e])
        total = len(leaves)
        if total == 0:
            raise RuntimeError("재생목록에 받을 영상이 없습니다. 주소와 로그인 상태를 확인하세요.")
        def _leaf_ok(e):
            if not isinstance(e, dict):
                return False
            files = [d.get("filepath") for d in (e.get("requested_downloads")
                     if isinstance(e.get("requested_downloads"), (list, tuple)) else [])
                     if isinstance(d, dict) and isinstance(d.get("filepath"), str) and d.get("filepath")]
            if not files and (e.get("_filename") or e.get("filepath")):
                files = [f for f in (e.get("_filename"), e.get("filepath")) if isinstance(f, str) and f][:1]
            # 합쳐지지 않은 포맷 조각(.f137.mp4)만 있으면 완성본이 아니다 (66회차 A)
            _final = [f for f in files if not re.search(r"\.f\d+\.[^.]+$", Path(f).name)]
            if _final:
                files = _final
            elif files:
                return False
            return bool(files) and all(Path(f).exists() and Path(f).stat().st_size > 0
                                       and verify_media_file(f)[0] for f in files)
        # match_filter로 건너뛴 직접 미디어 중복은 파일이 없지만 실패가 아니다.
        # 같은 미디어 URL을 성공한 항목이 있으면 중복분은 총수에서도 뺀다 (65회차).
        # 재생목록의 같은 영상 페이지 반복 실패까지 숨기지 않게 직접 미디어만 (66회차 A).
        def _media_key(u):
            k = canonical_url_key(u)
            return "https://" + k[7:] if k.startswith("http://") else k
        _ok_urls = {_media_key(e["url"]) for e in leaves
                    if isinstance(e, dict) and _is_direct_media_url(e.get("url")) and _leaf_ok(e)}
        failed = 0
        for e in leaves:
            if isinstance(e, dict) and e.get("_vd_rejected") in ("live", "limit"):
                total -= 1  # 정책상 건너뛴 항목은 실패가 아니다 (70회차 A)
                continue
            if _leaf_ok(e):
                continue
            if isinstance(e, dict) and _is_direct_media_url(e.get("url")) \
                    and _media_key(e["url"]) in _ok_urls:
                total -= 1
                continue
            failed += 1
        if total == 0 or failed == total:
            raise RuntimeError("재생목록 항목을 하나도 받지 못했습니다. 로그인/차단 여부를 확인하세요.")
        return f" (재생목록 {total}개 중 {failed}개 실패)" if failed else ""
    files = [d.get("filepath") for d in (info.get("requested_downloads")
             if isinstance(info.get("requested_downloads"), (list, tuple)) else [])
             if isinstance(d, dict) and isinstance(d.get("filepath"), str) and d.get("filepath")]
    if not files and (info.get("_filename") or info.get("filepath")):
        files = [f for f in (info.get("_filename"), info.get("filepath")) if isinstance(f, str) and f][:1]
    _final = [f for f in files if not re.search(r"\.f\d+\.[^.]+$", Path(f).name)]
    files = _final  # 포맷 조각만 있으면 완성본 없음으로 본다 (66회차 A)
    if not files:
        raise RuntimeError("다운로드는 끝났다고 나왔지만 저장된 파일이 없습니다. 저장 폴더를 확인하세요.")
    missing = [f for f in files if not Path(f).exists() or Path(f).stat().st_size == 0
               or not verify_media_file(f)[0]]
    if missing:
        raise RuntimeError("다운로드는 끝났다고 나왔지만 저장된 파일이 없습니다. 저장 폴더를 확인하세요.")
    return ""

_SIDECAR_SUB_EXTS = {".srt", ".vtt", ".ass", ".ssa", ".sbv", ".ttml"}
_MEDIA_FILE_EXTS = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".mp3", ".m4a",
                    ".avi", ".ts", ".flac", ".wav", ".opus", ".ogg"}
def _cleanup_orphan_sidecars(collector, out_dir, before=(), started=None):
    """이번 실행이 쓴 자막/썸네일 중 짝 영상 파일이 없는 것만 지운다.

    자막/썸네일은 영상보다 먼저 쓰여서, 영상이 실패하면 고아 파일만
    폴더에 남았다 (66회차 재현). 수집된 경로(이번 실행이 쓴 것만)만
    대상으로 하고, 같은 이름 영상 파일이 있으면(성공/기존 파일) 남긴다.
    재생목록 부분 실패에서 실패 항목의 sidecar도 여기서 정리된다."""
    written = getattr(collector, "sidecar_files", None) or []
    media_written = getattr(collector, "media_files", None) or []
    if not written and not media_written:
        return
    # 이번 실행이 다룬 제목 stem 집합 (남의 동시 다운로드 파일과 구분, 66회차 A)
    def _stem_of(name):
        if Path(name).suffix.lower() in _SIDECAR_SUB_EXTS:
            parts = name.rsplit(".", 2)  # "제목 [id].ko.srt" -> "제목 [id]"
            return parts[0] if len(parts) == 3 else Path(name).stem
        return Path(name).stem
    own_stems = {_stem_of(Path(r).name) for r in written}
    own_stems |= {_stem_of(Path(r).name) for r in media_written}
    entries = []
    with contextlib.suppress(Exception):
        entries = list(out_dir.iterdir())
    media_stems = {f.stem for f in entries
                   if f.is_file() and f.suffix.lower() in _MEDIA_FILE_EXTS
                   and ".temp." not in f.name
                   and not re.search(r"\.f\d+\.[^.]+$", f.name)}
    for raw in written:
        with contextlib.suppress(Exception):  # 파일 하나 실패로 전체 중단 금지
            p = Path(raw)
            if p.name in before or os.path.abspath(p.parent) != os.path.abspath(out_dir):
                continue  # 실행 전부터 있던 파일/엉뚱한 위치는 건드리지 않음
            if _stem_of(p.name) in media_stems:
                continue
            if p.is_file() and not p.is_symlink():
                p.unlink()
    # 후처리 temp/포맷 중간 파일: 내 제목 stem이고 새로 생긴 것만.
    # 완성본이 있으면 중간 파일은 잔재, 완성본이 없으면 temp만 지우고
    # 포맷 파일(.f137 등)은 사용자의 유일한 사본일 수 있어 남긴다.
    _recorded = {Path(r).name for r in media_written}
    for f in entries:
        with contextlib.suppress(Exception):
            if f.name in before or not f.is_file() or f.is_symlink():
                continue
            m = re.fullmatch(r"(.+)\.temp\.[^.]+", f.name) or \
                re.fullmatch(r"(.+)\.f\d+\.[^.]+", f.name)
            if not m or m.group(1) not in own_stems:
                continue
            # 같은 제목 stem의 남의 동시 실행 temp를 지우지 않게, 이번 실행이
            # 기록한 Destination 파일명의 temp/포맷 변형만 지운다 (68회차 A).
            _stem = m.group(1)
            if not any(Path(r).stem == _stem for r in _recorded):
                continue
            if started is not None:
                try:
                    if f.stat().st_mtime < started - 2:
                        continue  # 실행 전에 만들어진 남의 중간 파일
                except OSError:
                    continue
            if ".temp." in f.name or m.group(1) in media_stems:
                f.unlink()

_PROXY_ENV_LOCK = threading.RLock()
_PROXY_ENV_DEPTH = [0]
@contextlib.contextmanager
def _explicit_proxy_env(settings):
    """명시 프록시가 NO_PROXY 환경변수로 우회되지 않게 한다 (69회차).
    yt-dlp/urllib/ffmpeg 모두 NO_PROXY를 읽어 127.0.0.1 등이 프록시를
    건너뛰고 직접 접속했다. 실행 동안만 지우고 끝나면 되돌린다.
    환경변수는 프로세스 전역이라 프록시 실행끼리는 직렬화한다."""
    if not (settings or {}).get("proxy"):
        yield
        return
    with _PROXY_ENV_LOCK:
        saved = {}
        if _PROXY_ENV_DEPTH[0] == 0:
            for k in ("NO_PROXY", "no_proxy"):
                if k in os.environ:
                    saved[k] = os.environ.pop(k)
        _PROXY_ENV_DEPTH[0] += 1
        try:
            yield
        finally:
            _PROXY_ENV_DEPTH[0] -= 1
            if _PROXY_ENV_DEPTH[0] == 0:
                os.environ.update(saved)

def _is_proxy_connect_error(e) -> bool:
    """프록시를 거치는 중 연결 거부/DNS 실패면 프록시 자체 문제로 본다.
    원본 서버 거부는 프록시가 502 등으로 돌려주므로 직접 거부는 프록시 쪽이다."""
    low = str(e).lower()
    return ("connection refused" in low or "errno 111" in low or "winerror 10061" in low
            or "getaddrinfo failed" in low or "name or service not known" in low
            or "unable to connect to proxy" in low)

_PROXY_DEAD_MSG = "프록시 서버에 연결하지 못했습니다. 고급 설정의 프록시 주소와 계정, 프록시 서버가 켜져 있는지 확인하세요."

def _media_snapshot(out_dir):
    snap = {}
    with contextlib.suppress(Exception):
        for f in Path(out_dir).iterdir():
            if f.is_file() and f.suffix.lower() in _MEDIA_FILE_EXTS and ".temp." not in f.name \
                    and not re.search(r"\.f\d+\.[^.]+$", f.name):
                with contextlib.suppress(OSError):
                    st = f.stat()
                    snap[f.name] = (st.st_size, st.st_mtime_ns)
    return snap

# ---------- 저장 파일 기록·이름 정리 (v2.2) ----------
_RESULT_FILES = threading.local()

def _note_result_file(path):
    """이번 download_one이 실제로 저장한 파일을 기록한다 (완료 카드 재생·위치 보기용)."""
    if getattr(_RESULT_FILES, "active", False) and path:
        _RESULT_FILES.files.append(str(path))

def _final_media_files(info):
    """yt-dlp 결과에서 최종 저장 파일과 그 항목 정보. [(경로, 항목 dict)]"""
    out, seen = [], set()
    def walk(n, d=0):
        if not isinstance(n, dict) or d > 6:
            return
        ents = n.get("entries")
        if isinstance(ents, (list, tuple)):
            for e in ents:
                walk(e, d + 1)
            return
        fps = [rd.get("filepath") for rd in (n.get("requested_downloads") or [])
               if isinstance(rd, dict)] if isinstance(n.get("requested_downloads"), (list, tuple)) else []
        if not fps:
            fps = [n.get("filepath") or n.get("_filename")]
        for fp in fps:
            if isinstance(fp, str) and fp and fp not in seen and os.path.isfile(fp):
                seen.add(fp); out.append((fp, n))
    walk(info)
    return out

def _apply_filename_style(path, entry, style):
    """'제목 [ID].mp4'를 고른 이름 규칙으로 바꾼다. 같은 이름이 있으면 (2), (3)을 붙여
    절대 덮어쓰지 않는다. 같은 이름의 자막·썸네일도 함께 바꾼다. 반환: 최종 경로."""
    if style not in ("title", "title_date") or not isinstance(entry, dict):
        return path
    p = Path(path)
    vid = entry.get("id") or entry.get("display_id")
    if not vid or str(vid) == "unknown":
        return path
    m = re.fullmatch(r"(.*?) \[" + re.escape(_sanitize_id_marker(vid)) + r"\]( \(다시 받음 [0-9a-f]+\))?", p.stem)
    if not m:
        return path
    base = m.group(1).rstrip(" .") or "영상"
    if style == "title_date":
        d = str(entry.get("upload_date") or "")
        date = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if re.fullmatch(r"\d{8}", d) else datetime.now().strftime("%Y-%m-%d")
        base = f"{base} ({date})"
    target = p.with_name(base + p.suffix)
    n = 2
    while os.path.lexists(target) and target != p:
        target = p.with_name(f"{base} ({n}){p.suffix}"); n += 1
        if n > 999:
            return path
    try:
        os.link(p, target)  # 원자적: 그 사이 생긴 같은 이름 파일을 덮지 않는다
        p.unlink()
    except FileExistsError:
        return path
    except OSError:
        try:
            if os.path.lexists(target):
                return path
            p.rename(target)
        except OSError:
            return path
    # 같은 이름으로 시작하는 자막·썸네일(.ko.srt, .jpg 등)도 맞춰 바꾼다
    with contextlib.suppress(Exception):
        for side in p.parent.iterdir():
            if side.name.startswith(p.stem + ".") and side.is_file() and side.suffix.lower() not in (".part", ".ytdl"):
                new = p.parent / (target.stem + side.name[len(p.stem):])
                if not os.path.lexists(new):
                    side.rename(new)
    return str(target)

def _attempt_ytdlp(yt_dlp, url, settings, progress_hook, cookies):
    extra_note = ""
    def _run(run_settings, outtmpl_suffix="", overwrites=False, drop_pp=()):
        opts = build_opts(run_settings, progress_hook, cookies_override=cookies,
                          _outtmpl_suffix=outtmpl_suffix)
        if overwrites:
            opts["overwrites"] = True  # sidecar 재시도는 같은 이름 완성본을 교체해 중복 복사 방지
        if drop_pp and opts.get("postprocessors"):
            opts["postprocessors"] = [p for p in opts["postprocessors"]
                                      if p.get("key") not in drop_pp]
        collector = _CollectLogger()
        opts["logger"] = collector
        out_dir = Path(run_settings["out_dir"])
        before = {f.name for f in out_dir.iterdir()} if out_dir.is_dir() else set()
        collector.before_snapshot = _media_snapshot(out_dir)
        _run_started = time.time()
        try:
            with _explicit_proxy_env(run_settings):
                with _new_ydl(yt_dlp, opts) as ydl:
                    info = ydl.extract_info(url, download=True)
        except Exception as e:
            # sidecar/temp/포맷 잔재 정리. 이번 실행 제목 stem으로 특정한
            # 것만 지워 동시 실행 중인 다른 다운로드 파일을 건드리지 않는다.
            _cleanup_orphan_sidecars(collector, out_dir, before, _run_started)
            if run_settings.get("proxy") and _is_proxy_connect_error(e):
                raise RuntimeError(_PROXY_DEAD_MSG) from None  # 죽은 프록시를 네트워크 오류로 오진단 금지
            raise
        # 재생목록 부분 실패(ignoreerrors)에서도 실패 항목 sidecar는 고아다.
        _cleanup_orphan_sidecars(collector, out_dir, before, _run_started)
        return info, collector
    try:
        info, collector = _run(settings)
    except Exception as e:
        # 자막/썸네일/챕터/리먹스 후처리가 깨져 전체가 실패하면 폴백으로
        # 떨어져 제목·포맷을 잃는다 (65회차, 챕터/리먹스는 66회차 A).
        # 후처리만 끄고 yt-dlp로 한 번 더 시도한다.
        if re.search(r"(?i)subtitle|thumbnail|postprocess|chapter|remux", str(e)) and (
                settings.get("subtitles") or settings.get("thumbnail")
                or settings.get("embed_chapters")
                or settings.get("format") in ("mp4", "webm", "mkv")):
            retry_settings = dict(settings, subtitles=False, thumbnail=False,
                                  embed_chapters=False)
            import secrets as _secrets2
            info, collector = _run(retry_settings, f" (다시 받음 {_secrets2.token_hex(3)})",
                                   drop_pp=("FFmpegVideoRemuxer", "FFmpegMetadata",
                                            "EmbedThumbnail", "FFmpegSubtitlesConvertor"))
            extra_note = " (자막/썸네일/챕터 오류로 영상만 저장했습니다)"
            settings = retry_settings
        else:
            raise
    _skipped_again = False
    _collision_partial = False
    _before_snap = getattr(collector, "before_snapshot", {}) or {}
    _after_snap = _media_snapshot(Path(settings["out_dir"]))
    _deleted_existing = [n for n in _before_snap if n not in _after_snap]
    # 재생목록 건너뜀 항목은 썸네일/챕터 임베드가 기존 파일을 다시 쓸 수 있어
    # 교체로 보지 않는다. 삭제(형식 변환)는 재생목록에서도 알린다.
    _overwritten_existing = [] if settings.get("playlist") else [
        n for n in _before_snap if n in _after_snap and _after_snap[n] != _before_snap[n]]
    _new_final = [n for n in _after_snap if n not in _before_snap
                  and n.lower().endswith("." + _final_ext(settings))]
    _skipped_n = getattr(collector, "skipped_existing", 0) + getattr(collector, "existing_rejected", 0)
    if _skipped_n and not settings.get("playlist") and not _new_final:
        # 같은 이름 파일이 있어 건너뛰면 다른 영상이거나 깨진 옛 파일이
        # 성공으로 남고 자막만 교체될 수 있다 (65회차). 새 이름으로 다시 받는다.
        # 단, 최종 파일이 이미 새로 생겼으면(리먹스 변환 등) 다시 받으면
        # 중복만 생기므로 재시도하지 않는다 (69회차).
        # epoch 접미사는 같은 초에 겹칠 수 있어 무작위 접미사 사용 (66회차 A).
        import secrets as _secrets
        info, collector = _run(settings, f" (다시 받음 {_secrets.token_hex(3)})")
        if getattr(collector, "skipped_existing", 0) or getattr(collector, "existing_rejected", 0):
            _skipped_again = True
            extra_note += " (같은 이름 파일이 있어 건너뛰었습니다. 기존 파일이 그대로 있습니다)"
        else:
            extra_note += " (같은 이름 파일이 있어 새 이름으로 저장했습니다. 기존 파일은 그대로 있습니다)"
    elif _skipped_n and not settings.get("playlist"):
        extra_note += " (기존 파일을 새 형식으로 변환해 저장했습니다)"
    elif getattr(collector, "skipped_existing", 0):
        # 이미 있는 항목 건너뛰기는 안내만 한다. 검증 실패가 없으면 partial로
        # 만들지 않아 실패 목록에 영원히 남지 않는다 (69회차).
        extra_note += f" (이미 있는 항목 {collector.skipped_existing}개는 건너뛰었습니다)"
    if _deleted_existing or _overwritten_existing:
        # 사전 검사로 막지 못한 경합 등에서 기존 파일이 사라지거나 덮였으면 숨기지 않는다
        _collision_partial = True
        if _deleted_existing:
            extra_note += f" (기존 파일 {len(_deleted_existing)}개가 변환 과정에서 삭제됐습니다)"
        if _overwritten_existing:
            extra_note += f" (기존 파일 {len(_overwritten_existing)}개가 새 파일로 교체됐습니다)"
    if getattr(collector, "live_rejected", 0) and settings.get("playlist"):
        extra_note += f" (실시간 방송 {collector.live_rejected}개는 받지 않았습니다)"
    if getattr(collector, "limit_rejected", 0) and settings.get("playlist"):
        extra_note += (f" (개수 제한 {int(settings.get('playlist_limit') or 100)}개를 넘어"
                       f" {collector.limit_rejected}개는 받지 않았습니다)")
    rate_msgs = list(collector.rate_messages)
    try:
        note = _verify_result_files(info)
    except RuntimeError:
        if getattr(collector, "live_rejected", 0):
            raise RuntimeError("실시간 방송(라이브)이라 받지 않았습니다. 방송이 끝나 다시보기가 올라온 뒤 시도하세요.") from None
        if getattr(collector, "existing_rejected", 0):
            raise RuntimeError("이미 같은 영상이 있어 건너뛰었습니다. 기존 파일이 그대로 있습니다.") from None
        collected = _collector_error(collector)
        if collected and not rate_msgs:
            raise RuntimeError(collected) from None  # 분류/폴백차단/쿠키 재시도 판단에 넘김
        if rate_msgs:
            # 전부 실패 원인이 429면 unknown으로 뭉개지 않는다 (쿨다운/폴백 차단용)
            retry = parse_retry_after(rate_msgs[0])
            suffix = f" 사이트가 안내한 대기 시간은 약 {retry}초입니다." if retry else ""
            raise RuntimeError(f"사이트가 요청이 너무 많다고 막았습니다(429).{suffix}") from None
        raise
    note += extra_note
    # 상한 절단 안내 (69회차): 개수 제한에 걸려 나머지를 안 받았으면 알린다.
    # 사용자가 정한 제한이거나 기본 상한이라 partial로는 만들지 않는다
    # (실패 목록에 영원히 남는 것 방지, 4번 결정과 같은 기준).
    if settings.get("playlist") and isinstance(info, dict):
        _pc = info.get("playlist_count")
        _entries = info.get("entries")
        _fetched = len(_entries) if isinstance(_entries, (list, tuple)) else None
        _limit = int(settings.get("playlist_limit") or 100)
        if type(_pc) is int and _fetched is not None and _pc > _fetched and _fetched >= _limit:
            note += (f" (재생목록 전체 {_pc}개 중 {_fetched}개까지만 받았습니다."
                     " 개수 제한을 늘리면 나머지를 받을 수 있습니다)")
    retry = parse_retry_after(rate_msgs[0]) if rate_msgs else None
    # 검증 실패가 있을 때만 partial. 이미 있는 항목 건너뜀은 완전 성공으로 본다 (69회차)
    playlist_partial = "실패" in note
    if rate_msgs:
        suffix = f" 사이트가 안내한 대기 시간은 약 {retry}초입니다." if retry else ""
        note += f" (요청 과다(429)로 일부 항목 실패){suffix}"
    else:
        # 자막/썸네일/챕터를 켰는데 원본에 없어 조용히 빠진 경우를 알린다.
        # generic 페이지처럼 sidecar 자체가 없는 경로에서 무음으로 성공하던
        # 문제 (65회차). partial로는 만들지 않는다 (64회차 결정 유지).
        _leaves = []
        def _collect(node, _depth=0):
            if not isinstance(node, dict) or _depth > 10:
                return
            sub = node.get("entries")
            if isinstance(sub, (list, tuple)):
                for e in sub:
                    _collect(e, _depth + 1)
            elif sub is not None and not isinstance(sub, (str, bytes, dict)):
                try:
                    node["entries"] = list(sub)
                except TypeError:
                    _leaves.append(node)
                else:
                    for e in node["entries"]:
                        _collect(e, _depth + 1)
            else:
                _leaves.append(node)
        _collect(info if isinstance(info, dict) else {})
        def _sub_ok(e):
            rs = e.get("requested_subtitles")
            if not isinstance(rs, dict) or not rs:
                return False
            for v in rs.values():  # 0바이트 .srt가 남는 깨진 자막도 실패로 (65회차)
                fp = v.get("filepath") if isinstance(v, dict) else None
                if isinstance(fp, str) and fp:
                    with contextlib.suppress(OSError):
                        if Path(fp).is_file() and Path(fp).stat().st_size > 0:
                            return True
            return False
        def _thumb_ok(e):
            thumbs = e.get("thumbnails")
            if isinstance(thumbs, (list, tuple)):
                for t in thumbs:
                    fp = t.get("filepath") if isinstance(t, dict) else None
                    if isinstance(fp, str) and fp:
                        with contextlib.suppress(OSError):
                            if Path(fp).is_file() and Path(fp).stat().st_size > 0:
                                return True
                if thumbs:
                    return False  # 썸네일 정보는 있는데 파일이 없음 (404 등)
            # URL 존재만으로 저장 성공이라 하지 않는다. 영상 파일 옆에
            # 같은 이름 이미지 파일이 실제로 있는지 본다 (66회차 A).
            for d in (e.get("requested_downloads")
                      if isinstance(e.get("requested_downloads"), (list, tuple)) else []):
                fp = d.get("filepath") if isinstance(d, dict) else None
                if isinstance(fp, str) and fp:
                    for _ext in (".jpg", ".jpeg", ".png", ".webp"):
                        _cand = Path(fp).with_suffix(_ext)
                        with contextlib.suppress(OSError):
                            if _cand.is_file() and _cand.stat().st_size > 0:
                                return True
            return False
        _side = []
        if settings.get("subtitles") and _leaves and any(not _sub_ok(e) for e in _leaves):
            _side.append("자막")
        if settings.get("thumbnail") and _leaves and any(not _thumb_ok(e) for e in _leaves):
            _side.append("썸네일")
        if settings.get("embed_chapters") and _leaves and any(not e.get("chapters") for e in _leaves):
            _side.append("챕터")
        if _side:
            note += f" ({'·'.join(_side)} 정보가 없어 저장하지 못했습니다)"
        # ignoreerrors/경고로 삼켜진 후처리/자막 오류를 완전 성공으로 보고하지 않는다
        errs = [m for m in collector.messages if "error" in m.lower() or "failed" in m.lower()
                or "no subtitles" in m.lower() or "no thumbnail" in m.lower()
                or "unable to download" in m.lower()]
        if errs and "실패" not in note and not _side:
            note += " (일부 항목에서 변환/자막 오류가 있었습니다)"
    for _fp, _entry in _final_media_files(info):
        _note_result_file(_apply_filename_style(_fp, _entry, settings.get("filename_style", "title")))
    _title = info.get("title") if isinstance(info, dict) else None
    return (str(_title) if _title else url) + note, bool(rate_msgs), retry, bool(rate_msgs or playlist_partial or _skipped_again or _collision_partial)

def _ytdlp_attempts(yt_dlp, url, settings, progress_hook, cancel_flag, status):
    """쿠키 폴백 포함 yt-dlp 시도. 반환: (제목 또는 None, 마지막 오류, 취소여부, 429부분실패, Retry-After, 부분성공)"""
    chosen = settings.get("cookies", "chrome")
    first = chosen if chosen and chosen != "none" else ("file" if settings.get("cookie_file") else None)
    attempts = [first]
    last_err = None
    for i, cookies in enumerate(attempts):
        if cancel_flag and cancel_flag():
            return None, last_err, True, False, None, False
        try:
            title, rate, retry, partial = _attempt_ytdlp(yt_dlp, url, settings, progress_hook, cookies)
            return title, None, False, rate, retry, partial
        except Cancelled:
            return None, last_err, True, False, None, False
        except Exception as e:
            if cancel_flag and cancel_flag():
                return None, last_err, True, False, None, False  # 취소가 파일 검증 실패보다 우선
            last_err = e
            if len(attempts) < 2:  # 최대 2회까지만 (무한 재시도 방지)
                nxt = _next_cookie_attempt(cookies, chosen, e)
                if nxt != "__stop__":
                    attempts.append(nxt)
            if i + 1 < len(attempts):
                status("로그인 정보 없이 다시 시도합니다..." if attempts[i + 1] is None
                       else "로그인 정보를 사용해 다시 시도합니다...")
    return None, last_err, False, False, None, False

# 폴백(페이지 직접 탐색)을 하면 안 되는 확정 거부/차단 카테고리
_NO_FALLBACK_CATEGORIES = frozenset(
    {"rate_limited", "bot", "drm", "paid", "private", "password", "geo", "gone", "login", "disk", "permission",
     "live", "proxy", "fragment", "redirect", "exists"})  # 라이브/죽은 프록시/조각 실패는 폴백이 같은 실패를 반복한다 (69회차)

def download_one(url, settings, on_status=None, progress_hook=None, cancel_flag=None, _depth=0):
    # 같은 영상을 두 프로세스가 동시에 받으면 yt-dlp .part가 섞여 깨진 파일이 완료로 남는다.
    import hashlib as _hl
    _lock_name = "dl-" + _hl.sha256(canonical_url_key(url).encode()).hexdigest()[:8] + ".lock"
    top = not getattr(_RESULT_FILES, "active", False)
    if top:
        _RESULT_FILES.active, _RESULT_FILES.files = True, []
        _TRACE.lines, _TRACE.notes, _TRACE.started, _TRACE.sniff_err = [], [], datetime.now(), None
        _TRACE.sniff_ran = False
    try:
        with _file_lock(_lock_name, timeout=0) as locked:
            if not locked:
                result = DownloadResult(False, "같은 영상을 다른 프로그램이 받는 중입니다. 끝나면 다시 시도하세요.", category="busy")
            else:
                result = _download_one_inner(url, settings, on_status, progress_hook, cancel_flag, _depth)
    finally:
        if top:
            _RESULT_FILES.active = False
    if top and isinstance(result, DownloadResult):
        # 완료 카드의 [재생]·[파일 위치 보기]용: 이번에 실제로 저장된 파일들
        result.files = [f for f in dict.fromkeys(getattr(_RESULT_FILES, "files", [])) if os.path.isfile(f)]
        _se = getattr(_TRACE, "sniff_err", None)
        if not result.ok and not result.cancelled and _se and "브라우저" not in result.message:
            short = ("브라우저(Edge/Chrome)를 띄우지 못해 브라우저로 찾기를 못 했습니다."
                     if "시작하지 못했습니다" in _se or "디버깅 연결" in _se else _se.split(" (")[0][:160])
            result.message = f"{result.message} · 브라우저로 찾기: {short}"
        if not result.ok and not result.cancelled and result.category not in ("busy",):
            result.log_file = write_failure_report(url, settings, result)
    if top:
        _TRACE.lines = _TRACE.notes = _TRACE.sniff_err = None
    return result

_PAGE_RETRY_SKIP = frozenset({"disk", "permission", "proxy", "drm", "paid", "private", "password", "geo",
                              "live", "exists", "busy", "ffmpeg", "rate_limited"})
def _download_one_inner(url, settings, on_status=None, progress_hook=None, cancel_flag=None, _depth=0):
    settings = validate_settings(settings)
    if settings.get("capture") == "record":
        return _record_download(settings.get("page_url") or url, settings, on_status, progress_hook, cancel_flag)
    r = _download_one_core(url, settings, on_status, progress_hook, cancel_flag, _depth)
    pu = settings.get("page_url")
    if (isinstance(r, DownloadResult) and not r.ok and not getattr(r, "cancelled", False) and _depth == 0
            and pu and canonical_url_key(pu) != canonical_url_key(url) and r.category not in _PAGE_RETRY_SKIP):
        # 찾을 때 받은 주소·토큰이 만료됐을 수 있다: 페이지를 다시 열어 새로 찾는다(안 되면 재생 녹화)
        msg = "찾을 때 받은 주소로는 받지 못했습니다. 영상이 있던 페이지를 다시 열어 찾습니다..."
        log(msg)
        if on_status:
            with contextlib.suppress(Exception):
                on_status(msg)
        sub = {**settings, "page_url": "", "req_headers": {"User-Agent": settings["req_headers"]["User-Agent"]}
               if settings.get("app_profile") and (settings.get("req_headers") or {}).get("User-Agent") else {},
               "referer": "", "cookie_file": ""}
        def _st(m):
            log(m)
            if on_status:
                with contextlib.suppress(Exception):
                    on_status(m)
        sn = _sniff_download(pu, sub, on_status, progress_hook, cancel_flag, 0, _st)
        if sn is not None and (sn.ok or getattr(sn, "cancelled", False)):
            return sn
    if (isinstance(r, DownloadResult) and not r.ok and not getattr(r, "cancelled", False) and _depth == 0
            and settings.get("auto_find", True) and not pu and r.category not in _AUTO_FIND_SKIP
            and not re.search(r"\.(?:mp4|webm|mov|mkv|m4v|mp3|m4a|m3u8|mpd|ts|avi|flv)$", urlparse(url).path, re.I)):
        af = _auto_find_download(url, settings, on_status, progress_hook, cancel_flag)
        if af is not None:
            return af
    return r

_AUTO_FIND_SKIP = frozenset({"disk", "permission", "proxy", "drm", "paid", "private", "password", "geo", "live",
                             "exists", "busy", "ffmpeg", "rate_limited", "dns", "path_too_long", "login", "bot"})

def _auto_find_download(url, settings, on_status, progress_hook, cancel_flag):
    """받기에 실패하면 [사이트에서 영상 찾기]와 같은 방법으로 페이지의 영상을 찾아 대표 영상을 받는다 (v2.4).
    yt-dlp만 연결이 끊기는 사이트, 추출기가 없는 사이트 등. 못 찾거나 못 받으면 None(원래 안내를 쓴다)."""
    def _st(m):
        log(m)
        if on_status:
            with contextlib.suppress(Exception):
                on_status(m)
    _st("받지 못해서 사이트에서 영상을 자동으로 찾아봅니다...")
    try:
        items, note = scan_page(url, settings, cancel_flag=cancel_flag, limit=50,
                                deep=False if getattr(_TRACE, "sniff_ran", False) else "auto", on_status=_st)
    except Cancelled:
        return DownloadResult(False, "취소됨", cancelled=True)
    except Exception as e:
        log(f"자동 영상 찾기 실패: {type(e).__name__}: {e}", level="WARN")
        return None
    try:
        import sniff as _sn
        _ad = _sn._AD_URL
    except Exception:
        _ad = None
    key = canonical_url_key(url)
    cands = [it for it in items or [] if isinstance(it.get("url"), str) and not it.get("is_live") and not it.get("ad")
             and canonical_url_key(it["url"]) != key and not (_ad and _ad.search(it["url"]))]
    _trace_note("자동 영상 찾기", {"찾은 수": len(items or []), "후보": [redact_url(it["url"]) for it in cands[:10]],
                                "안내": note})
    if not cands:
        _st("자동으로 찾아봤지만 받을 수 있는 영상을 찾지 못했습니다.")
        return None
    cands.sort(key=lambda it: it.get("kind") == "record")  # 재생 녹화는 오래 걸려 맨 뒤
    n = len(cands)
    _st(f"사이트에서 영상 {n}개를 찾았습니다. " + ("대표 영상을 받습니다." if n > 1 else "받습니다."))
    for it in cands[:3]:
        if cancel_flag and cancel_flag():
            return DownloadResult(False, "취소됨", cancelled=True)
        sub = dict(settings)
        sub.update(it.get("extra") or {})
        if it.get("referer") and not sub.get("referer"):
            sub["referer"] = it["referer"]
        if it.get("save_title") and not settings.get("title_hint"):
            sub["title_hint"] = it["save_title"]
        rr = download_one(it["url"], sub, on_status, progress_hook=progress_hook, cancel_flag=cancel_flag, _depth=1)
        if getattr(rr, "cancelled", False):
            return rr
        if rr.ok:
            more = n - 1
            msg = rr.message + " (자동으로 사이트에서 찾아 받음" + (
                f" · 다른 영상 {more}개는 [사이트에서 영상 찾기]에서 고를 수 있음" if more else "") + ")"
            return DownloadResult(True, msg, partial=getattr(rr, "partial", False))
    return None

def _download_one_core(url, settings, on_status=None, progress_hook=None, cancel_flag=None, _depth=0):
    """yt-dlp 시도(쿠키 폴백 포함) -> 실패 시 페이지 직접 탐색. (성공여부, 제목/오류안내)"""
    try:
        import yt_dlp
    except ImportError:
        # 직접 미디어/페이지 폴백은 yt-dlp 없이도 된다. m3u8·유튜브 임베드처럼
        # yt-dlp가 필요한 경로는 폴백 안에서 실패해 아래 안내로 돌아온다 (70회차).
        def _status_no_ytdlp(m):
            log(m)
            if on_status:
                with contextlib.suppress(Exception):
                    on_status(m)
        _status_no_ytdlp("안내: yt-dlp가 없어 페이지에서 영상을 직접 찾는 방식으로 시도합니다.")
        _fb = _try_fallback(url, settings, on_status, progress_hook, cancel_flag,
                            _depth, _status_no_ytdlp,
                            "yt-dlp가 설치되어 있지 않습니다. 로더실행.bat으로 실행하면 자동 설치됩니다.")
        if _fb.ok or getattr(_fb, "cancelled", False) or _fb.category in ("disk", "permission", "proxy", "rate_limited"):
            return _fb
        return DownloadResult(False, _fb.message + " yt-dlp가 설치되어 있지 않습니다."
                              " 로더실행.bat으로 실행하면 자동 설치됩니다.", category="extractor")
    if (settings.get("audio_only") or settings.get("format") in AUDIO_FORMATS) and not has_ffmpeg():
        return DownloadResult(False, "소리만 변환에는 ffmpeg가 필요합니다. " + ffmpeg_hint(), category="ffmpeg")
    ok_disk, disk_msg = check_disk(settings["out_dir"])
    if not ok_disk:
        return DownloadResult(False, disk_msg, category=error_category(disk_msg))
    def status(m):
        log(m)
        if on_status:
            with contextlib.suppress(Exception):  # 콜백 예외가 성공을 실패로 바꾸면 안 됨
                on_status(m)
    _disk_state = {"last": 0.0}
    def _disk_hook(d):
        # 재생목록/합치기는 중간에 디스크를 채울 수 있다. 진행 이벤트에서
        # 주기적으로 여유를 확인해 0이 되기 전에 멈춘다 (45회차).
        now = time.monotonic()
        if now - _disk_state["last"] >= 5:
            _disk_state["last"] = now
            free = free_space(settings["out_dir"])
            if free is not None and free < _DISK_MARGIN:
                raise RuntimeError("디스크 공간이 부족합니다. 저장 폴더의 여유 공간을 확인하세요.")
            try:  # 전체 크기를 알면 받을 수 없는 파일을 끝까지 받지 않음 (55회차)
                _total = d.get("total_bytes") or d.get("total_bytes_estimate")
                _done = d.get("downloaded_bytes") or 0
                if free is not None and _total and float(_total) - float(_done) > free - _DISK_MARGIN:
                    raise RuntimeError("디스크 공간이 부족합니다. 저장 폴더의 여유 공간을 확인하세요.")
            except RuntimeError:
                raise
            except Exception:
                pass
        if progress_hook:
            progress_hook(d)
    title, last_err, cancelled, rate_partial, retry_after, partial = _ytdlp_attempts(
        yt_dlp, url, settings, _disk_hook, cancel_flag, status)
    if cancelled:
        return DownloadResult(False, "취소됨", cancelled=True)
    if title is not None:
        # 파일 검증까지 끝난 성공을 취소로 뒤집지 않는다. 폴더에는 완성
        # 파일이 있는데 취소로 보고하면 기록과 실제가 어긋난다 (66회차 A).
        log(f"완료: {title}")  # 화면 완료 표시는 호출 쪽에서 한 번만
        add_history(title, url, True)
        return DownloadResult(True, title, category="rate_limited" if rate_partial else "ok",
                              rate_limited=rate_partial, retry_after=retry_after, partial=partial)
    category = error_category(last_err) if last_err else "unknown"
    if category in _NO_FALLBACK_CATEGORIES:
        # 429/봇검사에서 폴백까지 하면 요청만 늘어 차단이 길어지고,
        # DRM/유료/비공개 등 확정 거부 뒤 페이지 탐색은 설계상 잘못된 방향이다.
        return _fail_with_guide(url, last_err, category)
    return _try_fallback(url, settings, on_status, progress_hook, cancel_flag, _depth, status, last_err)

def _fail_with_guide(url, err, category=None):
    guide = translate_error(err) if err else "알 수 없는 오류"
    retry = parse_retry_after(err) if err else None
    if retry is not None and is_rate_limited(err):
        guide += f" 사이트가 안내한 대기 시간은 약 {retry}초입니다."
    log(f"실패[{category or (error_category(err) if err else 'unknown')}]: {guide}", level="ERROR")
    add_history(url, url, False)
    cat = category or (error_category(err) if err else "unknown")
    return DownloadResult(False, guide, category=cat,
                          rate_limited=(cat == "rate_limited"), retry_after=retry)

def _try_fallback(url, settings, on_status, progress_hook, cancel_flag, depth, status, last_err):
    """페이지 직접 탐색 폴백. 실패하면 원래 yt-dlp 오류 안내를 우선한다."""
    try:
        status("페이지에서 영상을 직접 찾습니다...")
        if (settings.get("format") in AUDIO_FORMATS + ("webm", "mkv") or settings.get("audio_only")
                or settings.get("subtitles") or settings.get("thumbnail") or settings.get("embed_chapters")
                or settings.get("quality") not in (None, "최고화질")):
            status("안내: 페이지 직접 탐색으로 받으면 화질·파일 종류·소리만 변환·자막·썸네일·챕터 옵션이 적용되지 않을 수 있습니다.")
        if settings.get("cookies") in ("chrome", "edge", "firefox") and not settings.get("cookie_file") \
                and not _browser_cookie_header(url, settings.get("cookies")):
            # 브라우저 잠금/미설치로 쿠키를 못 읽으면 조용히 무시하지 않고 알린다 (68회차 A)
            status("안내: 브라우저 로그인 정보를 페이지 직접 탐색에 적용하지 못했습니다. 로그인이 필요한 영상이면 브라우저를 닫고 다시 시도하거나 쿠키 파일을 지정하세요.")
        fb = fallback_download(url, settings, on_status, cancel_flag, depth, progress_hook)
        ok, msg = fb
        if ok:
            add_history(msg, url, True)
            result = fb if isinstance(fb, DownloadResult) else DownloadResult(True, msg)
            _fmt = settings.get("format")
            _exts = re.findall(r"\.(mp4|webm|mkv|mov|m4v)\b", msg.lower())
            if (settings.get("audio_only") or _fmt in AUDIO_FORMATS) and _exts:
                result = DownloadResult(True, msg + " (소리만 변환이 적용되지 않아 영상 파일로 저장됨)",
                                        category=result.category, rate_limited=result.rate_limited,
                                        retry_after=result.retry_after, partial=True)
            elif _fmt in ("mp4", "webm", "mkv") and _exts and _fmt not in _exts:
                result = DownloadResult(True, msg + f" (선택한 {_fmt}이 아니라 {_exts[-1]}로 저장됨)",
                                        category=result.category, rate_limited=result.rate_limited,
                                        retry_after=result.retry_after, partial=True)
            return result
        if getattr(fb, "cancelled", False) or msg == "취소됨":
            return DownloadResult(False, "취소됨", cancelled=True)
        if getattr(fb, "category", "") in ("disk", "permission", "proxy"):
            # 디스크 가득/권한 오류를 원래 yt-dlp 오류로 덮으면 오진단되고
            # 대기열도 멈추지 않는다 (68회차 A)
            log(f"실패[{fb.category}]: {msg}", level="ERROR")
            add_history(url, url, False)
            return fb
        if is_rate_limited(fb):
            # 폴백에서 만난 429는 원래 오류보다 우선 (쿨다운이 걸려야 함)
            log(f"실패[rate_limited]: {msg}", level="ERROR")
            add_history(url, url, False)
            return fb if isinstance(fb, DownloadResult) else DownloadResult(
                False, msg, category="rate_limited", rate_limited=True)
    except Exception as e:
        if is_rate_limited(e):  # 페이지 fetch 429도 쿨다운이 걸려야 한다
            retry = parse_retry_after(e)
            suffix = f" 사이트가 안내한 대기 시간은 약 {retry}초입니다." if retry else ""
            msg = f"사이트가 요청이 너무 많다고 막았습니다(429).{suffix}"
            log(f"실패[rate_limited]: {msg}", level="ERROR")
            add_history(url, url, False)
            return DownloadResult(False, msg, category="rate_limited",
                                  rate_limited=True, retry_after=retry)
        if error_category(e) in ("disk", "permission", "proxy"):
            log(f"실패[{error_category(e)}]: {e}", level="ERROR")
            add_history(url, url, False)
            return DownloadResult(False, translate_error(e), category=error_category(e))
        if last_err is None:
            last_err = e  # 폴백 오류가 원래 yt-dlp 오류를 덮지 않게
    # 브라우저 깊게 찾기는 "영상을 못 찾음" 계열에서만: 네트워크·DNS·404 등은 브라우저도 같다
    if last_err is None or error_category(last_err) in ("unsupported", "not_found", "format", "unknown", "http", "blocked"):
        _sn = _sniff_download(url, settings, on_status, progress_hook, cancel_flag, depth, status)
        if _sn is not None:
            return _sn
    return _fail_with_guide(url, last_err)

def _sniff_download(url, settings, on_status, progress_hook, cancel_flag, depth, status):
    """마지막 단계: 브라우저로 페이지를 열어 실제 재생되는 영상을 찾아 받는다.
    추출기·페이지 탐색이 모두 못 찾은 사이트(주소를 스크립트로 숨기고 blob:으로만
    재생하는 등)용. 브라우저가 보낸 헤더·쿠키를 그대로 다시 보내서 받고, 그래도 안 되거나
    주소 자체가 안 보이면(조각마다 서명, 자체 난독화) 재생 녹화로 받는다.
    못 찾으면 None을 돌려 원래 오류 안내를 쓴다. DRM은 받지 않는다."""
    if depth > 0 or re.search(r"\.(?:mp4|webm|mov|mkv|m4v|mp3|m4a|m3u8|mpd|ts|avi)$", urlparse(url).path, re.I):
        return None
    if cancel_flag and cancel_flag():
        return DownloadResult(False, "취소됨", cancelled=True)
    try:
        import sniff as _sn
        if not _sn.find_browser():
            return None
    except Exception:
        return None
    app = bool(settings.get("app_profile"))
    ua = (settings.get("req_headers") or {}).get("User-Agent") if app else None
    status("브라우저로 페이지를 열어 재생되는 영상을 찾습니다... (최대 30초)")
    res = _sn.sniff(url, timeout=25, proxy=settings.get("proxy", ""), user_agent=ua or UA["User-Agent"],
                    cancel_flag=cancel_flag, log=log, profile=str(BROWSER_PROFILE) if app else None)
    if res.get("error") == "취소됨":
        return DownloadResult(False, "취소됨", cancelled=True)
    _trace_note(f"브라우저 찾기 결과 ({redact_url(url)})", _sniff_summary(res))
    _TRACE.sniff_ran = True
    if res.get("error") and not res.get("items") and not res.get("recordable") and not res.get("drm"):
        _TRACE.sniff_err = res["error"]
    origin = _origin_of(url)
    items = [it for it in res.get("items") or []
             if isinstance(it.get("url"), str) and it["url"].startswith(("http://", "https://"))
             and (not is_blocked_media_url(it["url"]) or _trusted_origin(it["url"], origin))]
    if len(items) != len(res.get("items") or []):
        log(f"브라우저가 찾은 주소 중 {len(res.get('items') or []) - len(items)}개는 내부망 주소라 뺐습니다.")
    can_record = bool(res.get("recordable")) and settings.get("record_fallback", True)
    if not items:
        if res.get("drm"):
            log("실패[drm]: 브라우저 깊게 찾기에서 DRM 재생 확인", level="ERROR")
            add_history(url, url, False)
            return DownloadResult(False, "DRM으로 보호된 영상이라 받을 수 없습니다.", category="drm")
        if can_record:
            return _record_download(url, settings, on_status, progress_hook, cancel_flag)
        return None
    page_title = sanitize_text(res.get("title") or "")[:150]
    main = [it for it in items if not it.get("ad")]
    if not main:
        # 광고(짧은 영상)만 찾았다: 받지 않는다. 플레이어가 재생됐으면 재생 녹화로
        _TRACE.sniff_err = "광고로 보이는 짧은 영상만 찾았고 본 영상 주소는 찾지 못했습니다."
        log(_TRACE.sniff_err)
        if can_record:
            return _record_download(url, settings, on_status, progress_hook, cancel_flag)
        return None
    if len(main) != len(items):
        log(f"광고로 보이는 영상 {len(items) - len(main)}개는 받지 않습니다.")
    items = main
    cap = int(settings.get("playlist_limit") or 20) if settings.get("playlist") else 1
    targets = items[:max(1, min(cap, 50))]
    status(f"브라우저에서 영상 주소 {len(items)}개를 찾았습니다. "
           + ("모두 받습니다." if len(targets) > 1 else "대표 영상 1개를 받습니다. 여러 개면 [사이트에서 영상 찾기]로 고르세요."))
    done, last = [], None
    ck = write_session_cookies(res.get("cookies"))
    for i, it in enumerate(targets, 1):
        if cancel_flag and cancel_flag():
            return DownloadResult(False, "취소됨", cancelled=True)
        sub = dict(settings)
        sub.update(sniff_item_settings(it, res, url, app_profile=app, cookie_file=ck))
        if page_title:
            sub["title_hint"] = settings.get("title_hint") or (page_title + (f" ({i})" if len(targets) > 1 else ""))
        r = download_one(it["url"], sub, on_status, progress_hook=progress_hook,
                         cancel_flag=cancel_flag, _depth=depth + 1)
        if getattr(r, "cancelled", False):
            return r
        last = r
        if r.ok:
            done.append(r.message)
    if not done:
        if can_record and len(targets) == 1 and getattr(last, "category", "") not in ("disk", "permission", "proxy", "drm"):
            status("찾은 주소로는 받지 못했습니다(서명·토큰 만료 등). 재생 녹화로 받습니다.")
            rr = _record_download(url, {**settings, "title_hint": settings.get("title_hint") or page_title},
                                  on_status, progress_hook, cancel_flag)
            if rr.ok or getattr(rr, "cancelled", False):
                return rr
        return last
    if len(done) == len(targets):
        return DownloadResult(True, page_title or done[0], partial=any(getattr(last, "partial", False) for _ in [0]))
    return DownloadResult(True, f"{page_title or done[0]} ({len(targets)}개 중 {len(done)}개)", partial=True)


FAILURE_DIR = APP_DIR / "failure-logs"
FAILURE_KEEP = 50

def _sniff_summary(res):
    """브라우저 찾기 결과 요약. 주소는 토큰을 가리고, 헤더·쿠키는 이름만 남긴다."""
    if not isinstance(res, dict):
        return {}
    return {"제목": res.get("title"), "최종 페이지": redact_url(res.get("final_url") or ""),
            "오류": res.get("error"), "DRM": res.get("drm") or "없음",
            "플레이어(MSE)": res.get("mse"), "재생 녹화 가능": res.get("recordable"),
            "iframe": [redact_url(f) for f in (res.get("frames") or [])][:10],
            "쿠키 이름": sorted({str(c.get("name")) for c in res.get("cookies") or [] if isinstance(c, dict)})[:40],
            "브라우저 UA": res.get("user_agent"),
            "찾은 주소": [{"종류": it.get("kind"), "형식": it.get("mime"), "상태": it.get("status"),
                       "크기": it.get("size"), "찾은 곳": it.get("source"), "주소": redact_url(it.get("url") or ""),
                       "헤더 이름": sorted((it.get("headers") or {}).keys())}
                      for it in (res.get("items") or [])[:20]]}

def _env_summary(settings):
    out = {"프로그램": VERSION, "파이썬": sys.version.split()[0], "운영체제": f"{sys.platform} {os.name}"}
    try:
        import yt_dlp
        out["yt-dlp"] = getattr(getattr(yt_dlp, "version", None), "__version__", "?")
        out["yt-dlp 위치"] = "업데이트판" if ".pyz" in str(getattr(yt_dlp, "__file__", "")) else "기본"
    except Exception as e:
        out["yt-dlp"] = f"없음 ({type(e).__name__})"
    out["ffmpeg"] = "있음" if ffmpeg_path() else "없음"
    try:
        import sniff as _sn
        b = _sn.find_browser()
        out["브라우저"] = Path(b).name if b else "없음"
    except Exception:
        out["브라우저"] = "확인 실패"
    st = settings if isinstance(settings, dict) else {}
    out["설정"] = {k: st.get(k) for k in ("quality", "format", "audio_only", "playlist", "connections",
                                        "speed_limit_kbps", "record_fallback", "filename_style", "capture",
                                        "app_profile")}
    out["설정"]["로그인 정보(브라우저)"] = st.get("cookies")
    out["설정"]["프록시"] = "사용" if st.get("proxy") else "없음"
    out["설정"]["쿠키 파일"] = "있음" if st.get("cookie_file") else "없음"
    out["설정"]["항목 헤더 이름"] = sorted((st.get("req_headers") or {}).keys()) if isinstance(st.get("req_headers"), dict) else []
    out["설정"]["찾은 페이지"] = redact_url(st.get("page_url") or "")
    return out

def write_failure_report(url, settings, result) -> str:
    """다운로드가 실패하면 원인 분석용 기록 파일을 만든다. 경로를 돌려주고, 못 쓰면 "".
    토큰·쿠키 값·비밀번호는 지운다(주소의 비밀 파라미터, 헤더는 이름만)."""
    try:
        FAILURE_DIR.mkdir(parents=True, exist_ok=True)
        host = re.sub(r"[^A-Za-z0-9.-]+", "_", host_of(url) or "site")[:60] or "site"
        now = datetime.now()
        fp = FAILURE_DIR / f"{now:%Y-%m-%d_%H%M%S}_{host}.txt"
        n = 2
        while fp.exists():
            fp = FAILURE_DIR / f"{now:%Y-%m-%d_%H%M%S}_{host} ({n}).txt"; n += 1
        def _mask(v):
            if isinstance(v, dict):
                return {str(k): _mask(x) for k, x in v.items()}
            if isinstance(v, (list, tuple, set)):
                return [_mask(x) for x in v]
            return mask_secrets(v) if isinstance(v, str) else v
        def _j(v):
            return json.dumps(_mask(v), ensure_ascii=False, indent=2, default=str)
        lines = ["영상 다운로드 로더 · 실패 기록",
                 "이 파일을 그대로 보내 주시면 어디서 막혔는지 볼 수 있습니다.",
                 "주소 속 토큰, 쿠키 값, 비밀번호는 지웠습니다(헤더·쿠키는 이름만 남김).", "",
                 f"시각: {now:%Y-%m-%d %H:%M:%S}",
                 f"주소: {redact_url(url)}",
                 f"결과: 실패 [{getattr(result, 'category', '?')}]",
                 f"안내: {mask_secrets(getattr(result, 'message', ''))}", "",
                 "== 환경 ==", _j(_env_summary(settings)), ""]
        for title, data in getattr(_TRACE, "notes", None) or []:
            lines += [f"== {mask_secrets(title)} ==", _j(data), ""]
        lines.append("== 진행 기록 ==")
        lines += list(getattr(_TRACE, "lines", None) or ["(기록 없음)"])
        fd = os.open(str(fp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="\r\n" if os.name == "nt" else "\n") as f:
            f.write("\n".join(lines) + "\n")
        olds = sorted(FAILURE_DIR.glob("*.txt"), key=lambda x: x.stat().st_mtime, reverse=True)
        for old in olds[FAILURE_KEEP:]:
            with contextlib.suppress(OSError):
                old.unlink()
        log(f"실패 기록 파일: {fp}")
        return str(fp)
    except Exception as e:
        log(f"실패 기록 파일을 만들지 못했습니다: {e}", level="WARN")
        return ""

def move_to_trash(paths):
    """파일을 휴지통으로 보낸다(되살릴 수 있게). 반환 (옮긴 수, 실패한 경로 목록).
    윈도우: 셸 휴지통(SHFileOperation, FOF_ALLOWUNDO). 그 밖: freedesktop 휴지통(~/.local/share/Trash)."""
    moved, failed = 0, []
    files = [str(p) for p in dict.fromkeys(paths or []) if p and os.path.isfile(str(p))]
    if not files:
        return 0, []
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            class SHFILEOPSTRUCTW(ctypes.Structure):
                _fields_ = [("hwnd", wintypes.HWND), ("wFunc", ctypes.c_uint), ("pFrom", wintypes.LPCWSTR),
                            ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                            ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
            for f in files:
                op = SHFILEOPSTRUCTW()
                op.wFunc = 3  # FO_DELETE
                op.pFrom = os.path.abspath(f) + "\0"  # 이중 널 종료 목록
                op.fFlags = 0x40 | 0x10 | 0x04 | 0x400  # ALLOWUNDO|NOCONFIRMATION|SILENT|NOERRORUI
                rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
                if rc == 0 and not op.fAnyOperationsAborted and not os.path.exists(f):
                    moved += 1
                else:
                    failed.append(f)
        except Exception as e:
            log(f"휴지통으로 옮기기 실패: {e}", level="WARN")
            failed = [f for f in files if os.path.exists(f)]
            moved = len(files) - len(failed)
        return moved, failed
    from urllib.parse import quote as _q
    trash = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "Trash"
    for f in files:
        try:
            (trash / "files").mkdir(parents=True, exist_ok=True)
            (trash / "info").mkdir(parents=True, exist_ok=True)
            name = Path(f).name
            dest = trash / "files" / name
            n = 1
            while dest.exists() or (trash / "info" / (dest.name + ".trashinfo")).exists():
                n += 1
                dest = trash / "files" / f"{Path(name).stem} ({n}){Path(name).suffix}"
            (trash / "info" / (dest.name + ".trashinfo")).write_text(
                "[Trash Info]\nPath=" + _q(os.path.abspath(f)) + "\nDeletionDate="
                + datetime.now().strftime("%Y-%m-%dT%H:%M:%S") + "\n", encoding="utf-8")
            shutil.move(f, dest)
            moved += 1
        except Exception as e:
            log(f"휴지통으로 옮기기 실패: {f}: {e}", level="WARN")
            failed.append(f)
    return moved, failed

def _fmt_clock(sec):
    sec = int(max(0, sec or 0))
    h, m, s_ = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s_:02d}" if h else f"{m}:{s_:02d}"


def _record_download(page_url, settings, on_status=None, progress_hook=None, cancel_flag=None):
    """재생 녹화: 페이지를 화면 없는 브라우저로 재생시키며 플레이어가 디코더에 넣는 데이터를
    받아 파일로 만든다(최대 16배속). 주소를 숨기거나 조각마다 서명·난독화한 사이트용.
    DRM(EME)을 쓰면 멈추고 아무것도 남기지 않는다."""
    settings = validate_settings(settings)
    def status(m):
        log(m)
        if on_status:
            with contextlib.suppress(Exception):
                on_status(m)
    ff = ffmpeg_path()
    if not ff:
        return DownloadResult(False, "재생 녹화로 받으려면 ffmpeg가 필요합니다. " + ffmpeg_hint(), category="ffmpeg")
    try:
        import sniff as _sn
        import mserec as _mr
    except Exception as e:
        return DownloadResult(False, f"재생 녹화를 쓸 수 없습니다: {e}", category="unknown")
    if not _sn.find_browser():
        return DownloadResult(False, "재생 녹화에는 Edge 또는 Chrome이 필요합니다.", category="unsupported")
    out = Path(settings["out_dir"]).expanduser()
    ok_disk, disk_msg = check_disk(str(out))
    if not ok_disk:
        return DownloadResult(False, disk_msg, category=error_category(disk_msg))
    import tempfile as _tf
    work = Path(_tf.mkdtemp(prefix=".vd-rec-", dir=str(out)))  # 저장 폴더와 같은 디스크(옮길 때 복사 안 함)
    profile = str(BROWSER_PROFILE) if settings.get("app_profile") else None
    ua = (settings.get("req_headers") or {}).get("User-Agent") if profile else None
    stop = {"why": ""}
    last_disk = [0.0]
    def _cancel():
        if cancel_flag and cancel_flag():
            stop["why"] = "cancel"
            return True
        now = time.monotonic()
        if now - last_disk[0] > 5:
            last_disk[0] = now
            free = free_space(str(out))
            if free is not None and free < _DISK_MARGIN:
                stop["why"] = "disk"
                return True
        return False
    def _prog(cur, dur):
        if not progress_hook:
            return
        try:
            progress_hook({"status": "downloading", "downloaded_bytes": int(cur * 1000),
                           "total_bytes": int(dur * 1000), "speed": None,
                           "eta": max(0.0, (dur - cur) / _sn.RECORD_RATE),
                           "vd_text": f"재생 녹화 중 {_fmt_clock(cur)} / {_fmt_clock(dur)}"})
        except Cancelled:
            stop["why"] = "cancel"
        except Exception:
            pass
    status("주소를 숨긴 영상이라 재생하면서 받습니다(재생 녹화, 최대 16배속)...")
    try:
        rec = _sn.record(page_url, str(work), profile=profile, user_agent=ua, proxy=settings.get("proxy", ""),
                         cancel_flag=lambda: bool(stop["why"]) or _cancel(), on_progress=_prog, log=log)
        if stop["why"] == "cancel":
            return DownloadResult(False, "취소됨", cancelled=True)
        _trace_note("재생 녹화 결과", {"완료": rec.get("complete"), "오류": rec.get("error"), "DRM": rec.get("drm"),
                                   "길이(초)": rec.get("duration"), "제목": rec.get("title"),
                                   "트랙": [{"형식": t.get("mime"), "바이트": t.get("bytes"),
                                           "넣은 횟수": len(t.get("index") or [])} for t in rec.get("tracks") or []]})
        if stop["why"] == "disk":
            return DownloadResult(False, "디스크 공간이 부족해 재생 녹화를 멈췄습니다.", category="disk")
        if rec.get("drm"):
            log("실패[drm]: 재생 녹화 중 DRM 사용 확인", level="ERROR")
            add_history(page_url, page_url, False)
            return DownloadResult(False, "DRM으로 보호된 영상이라 받을 수 없습니다.", category="drm")
        if not rec.get("tracks"):
            msg = rec.get("error") or "재생 녹화로도 영상을 받지 못했습니다."
            log(f"실패[record]: {msg}", level="ERROR")
            add_history(page_url, page_url, False)
            return DownloadResult(False, msg, category="unsupported")
        status("녹화한 영상을 파일로 만드는 중...")
        tmp, info = _mr.assemble(rec, str(work / "out"), ff, log=log, on_status=status)
        title = settings.get("title_hint") or sanitize_text(rec.get("title") or "")[:150] or "재생 녹화"
        dest = unique_path(out / (safe_filename(title) + Path(tmp).suffix))
        shutil.move(tmp, str(dest))
        _note_result_file(str(dest))
        partial = not rec.get("complete")
        note = " (재생 녹화" + (", 화질을 맞추느라 다시 인코딩함" if info.get("reencoded") else "") + ")"
        if partial and rec.get("error"):
            note += f" — {rec['error']}"
        log(f"완료: {title}{note}")
        add_history(title, page_url, True)
        return DownloadResult(True, title + note, partial=partial)
    except _mr.DRMError:
        add_history(page_url, page_url, False)
        return DownloadResult(False, "DRM으로 보호된 영상이라 받을 수 없습니다.", category="drm")
    except Exception as e:
        log(f"실패[record]: {type(e).__name__}: {e}", level="ERROR")
        add_history(page_url, page_url, False)
        return DownloadResult(False, f"재생 녹화에 실패했습니다: {str(e)[:200]}", category="unknown")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def browse_page(url, settings, on_found=None, on_status=None, stop_flag=None):
    """보이는 브라우저 창으로 페이지를 연다(사람 확인·로그인·재생은 사용자가 직접).
    창을 닫거나 stop_flag()가 참이면 끝나고 scan_page와 같은 모양의 (items, note)를 돌려준다.
    on_found(item)은 영상을 찾을 때마다 바로 불린다(미리 보기용, extra 없음)."""
    settings = validate_settings(settings)
    import sniff as _sn
    origin = _origin_of(url)
    def _ok(u):
        return isinstance(u, str) and u.startswith(("http://", "https://")) \
            and (not is_blocked_media_url(u) or _trusted_origin(u, origin))
    def _found(it):
        if on_found and _ok(it.get("url")):
            with contextlib.suppress(Exception):
                on_found(it)
    BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
    res = _sn.browse(url, str(BROWSER_PROFILE), proxy=settings.get("proxy", ""), on_found=_found,
                     on_status=on_status, stop_flag=stop_flag, log=log)
    return _sniff_items(url, res, app_profile=True, source="브라우저 창")


def _sniff_items(url, res, app_profile=False, source="브라우저", seen=None, limit=1000):
    """sniff/browse 결과 → 찾기 목록 항목. 항목마다 그 영상을 받을 때 쓸 설정(extra)을 붙인다."""
    origin = _origin_of(url)
    page_title = sanitize_text(res.get("title") or "")[:200]
    seen = set() if seen is None else seen
    ck = write_session_cookies(res.get("cookies"))
    new = []
    for it in res.get("items") or []:
        u = it.get("url")
        if not isinstance(u, str) or not u.startswith(("http://", "https://")):
            continue
        if is_blocked_media_url(u) and not _trusted_origin(u, origin):
            continue  # 페이지가 부른 내부망 주소는 넣지 않는다
        k = canonical_url_key(u)
        if k in seen or len(new) >= limit:
            continue
        seen.add(k)
        new.append({"url": u, "title": None, "duration": it.get("duration"), "ad": bool(it.get("ad")),
                    "thumbnail": None, "source": source,
                    "is_live": False, "referer": it.get("referer") or res.get("final_url") or url,
                    "size": it.get("size") if isinstance(it.get("size"), int) and it.get("kind") == "file" else None,
                    "kind": it.get("kind"),
                    "extra": sniff_item_settings(it, res, url, app_profile=app_profile, cookie_file=ck)})
    new.sort(key=lambda it: bool(it.get("ad")))  # 광고로 보이는 것은 맨 뒤
    for i, it in enumerate(new, 1):
        kind = "재생목록(m3u8/mpd)" if it.get("kind") == "manifest" else Path(urlparse(it["url"]).path).name
        it["title"] = (f"{page_title} - " if page_title else "") + (f"영상 {i} · " if len(new) > 1 else "") + kind
        it["save_title"] = (page_title + (f" ({i})" if len(new) > 1 else "")) if page_title else None
    notes = []
    if res.get("recordable") and not new:
        new.append({"url": res.get("final_url") or url, "title": (f"{page_title} - " if page_title else "")
                    + "재생 녹화 (주소를 숨긴 영상)", "duration": None, "thumbnail": None, "source": source,
                    "is_live": False, "referer": None, "size": None, "kind": "record",
                    "save_title": page_title or None,
                    "extra": {"capture": "record", "app_profile": bool(app_profile), "page_url": url,
                              "req_headers": {"User-Agent": res.get("user_agent")} if app_profile and res.get("user_agent") else {}}})
        notes.append("영상 주소가 숨겨져 있어 재생하면서 받는(재생 녹화) 항목을 만들었습니다.")
    if res.get("drm"):
        notes.append("이 페이지는 DRM 보호 재생을 씁니다. DRM 영상은 받을 수 없습니다.")
    if not new and res.get("error"):
        notes.append(res["error"])
    return new, " ".join(notes)

_PUBLIC_SUFFIXES = {"co.kr","or.kr","go.kr","ac.kr","ne.kr","re.kr","pe.kr","github.io",
    "gitlab.io","herokuapp.com","appspot.com","blogspot.com","wordpress.com","co.jp",
    "co.uk","org.uk","com.au","com.br","com.cn","com.tw","co.nz","co.in",
    # 주요 호스팅/클라우드 테넌트 접미사 (PSL private): 테넌트 간 쿠키 전송 방지 (72회차 A8)
    "vercel.app","netlify.app","pages.dev","workers.dev","s3.amazonaws.com",
    "githubusercontent.com","firebaseapp.com","web.app","azurewebsites.net",
    "cloudfront.net","blogspot.co.kr","tistory.com","notion.site","framer.website"}
def _cookie_header(url, cookie_file):
    """Netscape 쿠키 파일에서 해당 호스트용 Cookie 헤더를 만든다.

    secure 쿠키는 https에만, 만료된 쿠키는 제외, path가 맞는 것만 보낸다.
    별칭 호스트(x.com/twitter.com 등)는 같은 서비스로 본다."""
    if not cookie_file:
        return ""
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    try:
        parsed = urlparse(url)
        scheme, path = parsed.scheme.lower(), parsed.path or "/"
    except Exception:
        return ""
    aliases = {"x.com": {"x.com", "twitter.com"}, "twitter.com": {"x.com", "twitter.com"},
               "facebook.com": {"facebook.com", "fb.watch"}, "fb.watch": {"facebook.com", "fb.watch"}}
    host_set = aliases.get(host, aliases.get(host.removeprefix("www."), {host})) | {host}
    pairs = []
    try:
        _cf = Path(cookie_file).expanduser()
        if not _cf.is_file():  # FIFO 등에서 무한 대기 방지 (54회차)
            return ""
        if _cf.stat().st_size > 5 * 1024 * 1024:
            return ""
        _raw = _cf.read_bytes()  # 검증과 같은 범위 전체 스캔 (5000줄 뒤 쿠키 누락 방지, 62회차)
        if _raw[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"):
            lines = _raw.decode("utf-32", "ignore").splitlines()
        elif _raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            lines = _raw.decode("utf-16", "ignore").splitlines()
        else:
            # surrogateescape: 비UTF-8 바이트가 조용히 사라진 채 다른 세션 값으로
            # 전송되지 않고 latin-1 검사에서 제외되게 (68회차 A)
            lines = _raw.decode("utf-8", "surrogateescape").splitlines()
    except Exception:
        return ""
    now = time.time()
    for line in lines:
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, flag, cpath, secure, exp, name, value = parts[:7]
        domain = domain.lstrip(".").lower().rstrip(".")
        include_sub = flag.strip().upper() == "TRUE"
        if (domain.count(".") < 1 and domain != "localhost") or domain in _PUBLIC_SUFFIXES:
            continue  # .co.kr/.github.io 같은 공개 접미사 쿠키는 새지 않게
        if include_sub:
            if not any(h == domain or h.endswith("." + domain) for h in host_set):
                continue
        elif host != domain:
            continue
        if secure.upper() == "TRUE" and scheme != "https":
            continue
        try:
            exp_f = float(exp) if exp else 0
            while math.isfinite(exp_f) and exp_f > 1e12:  # 밀리초/마이크로초 형식 (검증 경로와 동일, 68회차 A)
                exp_f /= 1000
            if not math.isfinite(exp_f) or exp_f < 0 or (exp_f > 0 and exp_f < now):
                continue
        except (TypeError, ValueError):
            continue  # 만료를 해석 못 하면 보내지 않는다 (만료 쿠키 전송 방지)
        if cpath and cpath != "/" and not (path == cpath or path.startswith(cpath.rstrip("/") + "/")):
            continue  # /foo 쿠키가 /foobar로 새지 않게 (RFC 6265 경로 매칭)
        try:
            f"{name}={value}".encode("latin-1")
        except UnicodeEncodeError:
            continue  # 헤더로 보낼 수 없는 쿠키는 영문 크래시 대신 제외 (64회차)
        if name and not re.search(r"[\s:;\x00-\x1f\x7f]", name) and not re.search(r"[;\x00-\x1f\x7f]", value):
            pairs.append((len(cpath or "/"), f"{name}={value}"))
        if len(pairs) >= 200:
            break
    pairs.sort(key=lambda p: -p[0])  # 구체적인 경로 쿠키 먼저 (RFC 6265)
    return "; ".join(p[1] for p in pairs[:50])

def _browser_cookie_header(url, browser):
    """브라우저 로그인 쿠키 중 해당 주소용만 Cookie 헤더로 만든다 (68회차).
    폴백(페이지 파싱/직접 다운로드)은 yt-dlp를 거치지 않아 브라우저 쿠키가
    적용되지 않던 것을 보완한다. 사용자가 고른 브라우저만 읽고, 도메인·경로·
    secure·만료 규칙은 쿠키 파일 경로와 동일하게 적용한다. 실패하면 빈 값."""
    if browser not in ("chrome", "edge", "firefox"):
        return ""
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    if not host:
        return ""
    try:
        parsed = urlparse(url)
        scheme, path = parsed.scheme.lower(), parsed.path or "/"
    except Exception:
        return ""
    aliases = {"x.com": {"x.com", "twitter.com"}, "twitter.com": {"x.com", "twitter.com"},
               "facebook.com": {"facebook.com", "fb.watch"}, "fb.watch": {"facebook.com", "fb.watch"}}
    host_set = aliases.get(host, aliases.get(host.removeprefix("www."), {host})) | {host}
    # 항목/리다이렉트마다 브라우저 DB를 다시 읽지 않게 60초 캐시 (68회차)
    _cache = globals().setdefault("_browser_cookie_cache", {})
    _hit = _cache.get(browser)
    if _hit and time.monotonic() - _hit[0] < 60:
        cookies = _hit[1]
    else:
        try:
            import yt_dlp.cookies as _yc
            jar = _yc.extract_cookies_from_browser(browser, None, _QuietLogger())
            cookies = list(jar)
        except Exception:
            return ""  # 브라우저 잠금/미설치 등은 조용히 쿠키 없이 진행
        _cache[browser] = (time.monotonic(), cookies)
    now = time.time()
    pairs = []
    for c in cookies:
        try:
            domain = (getattr(c, "domain", "") or "").lstrip(".").lower().rstrip(".")
            name, value = getattr(c, "name", ""), getattr(c, "value", "")
            cpath = getattr(c, "path", "/") or "/"
            if (domain.count(".") < 1 and domain != "localhost") or domain in _PUBLIC_SUFFIXES:
                continue
            if getattr(c, "domain_initial_dot", False):
                if not any(h == domain or h.endswith("." + domain) for h in host_set):
                    continue
            elif host != domain:
                continue
            if getattr(c, "secure", False) and scheme != "https":
                continue
            exp = getattr(c, "expires", None)
            if exp is not None:
                exp_f = float(exp)
                while math.isfinite(exp_f) and exp_f > 1e12:
                    exp_f /= 1000
                if not math.isfinite(exp_f) or exp_f < 0 or (exp_f > 0 and exp_f < now):
                    continue
            if cpath != "/" and not (path == cpath or path.startswith(cpath.rstrip("/") + "/")):
                continue
            if not name or value is None:
                continue
            value = str(value)
            f"{name}={value}".encode("latin-1")
            if re.search(r"[\s:;\x00-\x1f\x7f]", name) or re.search(r"[;\x00-\x1f\x7f]", value):
                continue
            pairs.append((len(cpath), f"{name}={value}"))
        except Exception:
            continue
        if len(pairs) >= 200:
            break
    pairs.sort(key=lambda p: -p[0])
    return "; ".join(p[1] for p in pairs[:50])

def _fallback_cookie_header(url, settings):
    """폴백 요청용 쿠키: 쿠키 파일 우선, 없으면 고른 브라우저 로그인 (68회차)."""
    header = _cookie_header(url, (settings or {}).get("cookie_file", ""))
    if header:
        return header
    if (settings or {}).get("cookie_file"):
        return ""  # 파일을 지정했으면 브라우저 쿠키로 몰래 바꾸지 않는다
    return _browser_cookie_header(url, (settings or {}).get("cookies", ""))

def _fallback_item(u, url, settings, out, idx, on_status, cancel_flag, depth, progress_hook=None, proxy="", trusted_host="", force_m3u8=False):
    """폴백 항목 1개 처리. 반환: 완료 제목 또는 None(건너뜀)."""
    _p = urlparse(u)
    if (_p.hostname or "").lower().removeprefix("www.") in ("youtube.com", "m.youtube.com") \
            and _p.path.startswith("/watch"):
        if depth >= 1:
            return None  # 재귀 깊이 제한 (페이지가 페이지를 부르는 고리 방지)
        result = download_one(u, settings, on_status, progress_hook=progress_hook, cancel_flag=cancel_flag, _depth=depth + 1)
        if getattr(result, "cancelled", False):
            raise Cancelled()
        if not result.ok:
            raise RuntimeError(result.message)
        return result  # 구조화 필드(rate/partial) 전파
    if force_m3u8 or _p.path.lower().endswith((".m3u8", ".mpd")):  # mpd도 yt-dlp로 (69회차)
        if (is_blocked_media_url(u) or (not proxy and _host_resolves_private(u))) and not _trusted_origin(u, trusted_host):
            raise ValueError("차단된 주소입니다")  # m3u8도 직접 다운로드와 같은 SSRF 검사
        import yt_dlp, hashlib as _hl, secrets as _secrets
        _lock_name = "dl-" + _hl.sha256(canonical_url_key(u).encode()).hexdigest()[:8] + ".lock"
        info = collector = None
        _extra = ""
        with _file_lock(_lock_name, timeout=0) as _locked:  # 같은 m3u8 동시 다운로드 방지 (54회차)
            if not _locked:
                raise ValueError("같은 영상을 다른 프로그램이 이미 받고 있습니다. 잠시 후 다시 시도하세요.")
            for _attempt in range(2):
                _suffix = f" (다시 받음 {_secrets.token_hex(3)})" if _attempt else ""
                opts = build_opts(settings, progress_hook, _outtmpl_suffix=_suffix)  # 브라우저/파일 쿠키 유지
                collector = _CollectLogger(); opts["logger"] = collector
                collector.before_snapshot = _media_snapshot(out)
                try:
                    with _explicit_proxy_env(settings):
                        with _new_ydl(yt_dlp, opts) as ydl:
                            info = ydl.extract_info(u, download=True)
                except Exception as e:
                    if settings.get("proxy") and _is_proxy_connect_error(e):
                        raise ValueError(_PROXY_DEAD_MSG) from None
                    raise
                if getattr(collector, "live_rejected", 0):
                    raise ValueError("실시간 방송(라이브)이라 받지 않았습니다. 방송이 끝나 다시보기가 올라온 뒤 시도하세요.")
                _skipped = getattr(collector, "skipped_existing", 0) + getattr(collector, "existing_rejected", 0)
                _after = _media_snapshot(out)
                _new_final = [n for n in _after if n not in collector.before_snapshot
                              and n.lower().endswith("." + _final_ext(settings))]
                if _skipped and not _new_final and _attempt == 0 and not settings.get("playlist"):
                    continue  # 기존 파일 보호: 새 이름으로 다시 받는다 (69회차)
                if _attempt:
                    _extra = " (같은 이름 파일이 있어 새 이름으로 저장했습니다. 기존 파일은 그대로 있습니다)"
                break
        try:
            note = _verify_result_files(info)
        except RuntimeError:
            if getattr(collector, "existing_rejected", 0):
                raise ValueError("이미 같은 영상이 있어 건너뛰었습니다. 기존 파일이 그대로 있습니다.") from None
            raise
        note += _extra
        _skipped = getattr(collector, "skipped_existing", 0)
        if _skipped and not _extra:
            note += f" (같은 이름 파일이 있어 {_skipped}개는 건너뛰었습니다. 기존 파일이 그대로 있습니다)"
        rate = bool(collector.rate_messages)
        return DownloadResult(True, ((info or {}).get("title") or u) + note,
                              category="rate_limited" if rate else "ok", rate_limited=rate,
                              retry_after=parse_retry_after(collector.rate_messages[0]) if rate else None,
                              partial=bool(rate))  # 건너뜀 안내는 partial 아님 (69회차)
    return _download_direct(u, url, out, idx, on_status, cancel_flag, progress_hook=progress_hook, proxy=proxy,
                            rate_bps=int(settings.get("speed_limit_kbps") or 0) * 1024,
                            cookie_header=_fallback_cookie_header(u, settings),
                            cookie_provider=lambda _x: _fallback_cookie_header(_x, settings),
                            trusted_host=trusted_host)

class _NoBypassProxyHandler(urllib.request.ProxyHandler):
    """명시 프록시는 NO_PROXY로 우회하지 않는다 (69회차).
    표준 ProxyHandler는 proxy_bypass()로 127.0.0.1 등을 직접 접속시켜
    프록시 인증 정보가 원본으로 새거나 직접 접속으로 빠져나갔다."""
    def proxy_open(self, req, proxy, type):
        orig_type = req.type
        proxy_type, user, password, hostport = urllib.request._parse_proxy(proxy)
        if proxy_type is None:
            proxy_type = orig_type
        if user and password:
            import base64 as _b64
            creds = _b64.b64encode(f"{unquote(user)}:{unquote(password)}".encode()).decode("ascii")
            req.add_header("Proxy-authorization", "Basic " + creds)
        req.set_proxy(unquote(hostport), proxy_type)
        if orig_type == proxy_type or orig_type == "https":
            return None
        return self.parent.open(req, timeout=req.timeout)

class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 20  # 긴 CDN 체인 허용, 반복은 max_repeats가 잡는다 (69회차)
    max_repeats = 4
    def __init__(self, trusted_host="", proxy="", cookie_provider=None):
        super().__init__()
        self.trusted_host = trusted_host
        self.proxy = proxy
        self.cookie_provider = cookie_provider  # 리다이렉트 주소 기준으로 쿠키 재계산 (68회차)
        self._jar = []  # 리다이렉트 응답 Set-Cookie 최소 보관 (CDN 패턴, 68회차 A)
    def _store_set_cookies(self, req_url, headers):
        try:
            raw_list = headers.get_all("Set-Cookie") if headers is not None else None
        except Exception:
            raw_list = None
        if not raw_list:
            return
        host = (urlparse(req_url).hostname or "").lower().rstrip(".")
        req_path = urlparse(req_url).path or "/"
        for raw in raw_list[:20]:
            parts = [x.strip() for x in str(raw).split(";")]
            if not parts or "=" not in parts[0]:
                continue
            name, value = parts[0].split("=", 1)
            name, value = name.strip(), value.strip()
            if not name or re.search(r"[\s:;\x00-\x1f\x7f]", name) or re.search(r"[;\x00-\x1f\x7f]", value):
                continue
            try:
                f"{name}={value}".encode("latin-1")
            except UnicodeEncodeError:
                continue
            domain, path, secure, expires = host, None, False, None
            host_only = True
            for attr in parts[1:]:
                k, _, v = attr.partition("=")
                k, v = k.strip().lower(), v.strip()
                if k == "domain" and v:
                    d = v.lstrip(".").lower().rstrip(".")
                    if host == d or host.endswith("." + d):
                        if d.count(".") >= 1 and d not in _PUBLIC_SUFFIXES:
                            domain, host_only = d, False
                elif k == "path" and v.startswith("/"):
                    path = v
                elif k == "secure":
                    secure = True
                elif k == "max-age":
                    try:
                        expires = time.time() + int(v)
                    except ValueError:
                        pass
            if path is None:
                path = req_path.rsplit("/", 1)[0] + "/" if "/" in req_path else "/"
            self._jar = [c for c in self._jar if not (c["name"] == name and c["domain"] == domain and c["path"] == path)]
            if expires is None or expires > time.time():
                self._jar.append({"name": name, "value": value, "domain": domain,
                                  "path": path, "secure": secure, "expires": expires,
                                  "host_only": host_only})
            del self._jar[:-50]
    def _jar_header(self, url):
        host = (urlparse(url).hostname or "").lower().rstrip(".")
        scheme = urlparse(url).scheme.lower()
        path = urlparse(url).path or "/"
        pairs = []
        for c in self._jar:
            if c["expires"] is not None and c["expires"] <= time.time():
                continue
            if c["host_only"]:
                if host != c["domain"]:
                    continue
            elif not (host == c["domain"] or host.endswith("." + c["domain"])):
                continue
            if c["secure"] and scheme != "https":
                continue
            cp = c["path"]
            if cp != "/" and not (path == cp or path.startswith(cp.rstrip("/") + "/")):
                continue
            pairs.append((len(cp), f"{c['name']}={c['value']}"))
        pairs.sort(key=lambda x: -x[0])
        return pairs
    """리다이렉트 대상을 요청 전에 검사한다. 검사 후 접속이면 내부망
    요청이 이미 발생한 뒤라 SSRF 방어가 안 된다 (44회차 재현)."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if (is_blocked_media_url(newurl) or (not self.proxy and _host_resolves_private(newurl))) \
                and not _trusted_origin(newurl, self.trusted_host):
            raise ValueError("차단된 주소입니다")
        self._store_set_cookies(req.full_url, headers)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            old, new = urlparse(req.full_url), urlparse(newurl)
            def _origin(p_):
                try: port_ = p_.port
                except ValueError: port_ = None
                return (p_.scheme, (p_.hostname or "").lower(), port_ or (443 if p_.scheme == "https" else 80))
            if _origin(old) != _origin(new):
                for h in ("Referer", "Authorization"):
                    new_req.remove_header(h)  # 다른 호스트/강등으로 비밀 헤더 전달 금지
            if self.cookie_provider is not None:
                # 경로가 바뀌면 경로 스코프 쿠키가 새거나, 호스트가 바뀌면
                # 로그인 쿠키가 사라지던 것: 새 주소 기준으로 다시 계산한다.
                try:
                    _ck = self.cookie_provider(newurl) or ""
                except Exception:
                    _ck = ""
                _names = {x.split("=", 1)[0].strip() for x in _ck.split(";") if "=" in x}
                _jar_pairs = [v for _l, v in self._jar_header(newurl)
                              if v.split("=", 1)[0] not in _names]
                _merged = "; ".join([x for x in [_ck] + _jar_pairs if x])
                new_req.remove_header("Cookie")
                if _merged:
                    new_req.add_header("Cookie", _merged)
            elif self._jar:
                _jar_pairs = [v for _l, v in self._jar_header(newurl)]
                new_req.remove_header("Cookie")
                if _jar_pairs:
                    new_req.add_header("Cookie", "; ".join(_jar_pairs))
            elif _origin(old) != _origin(new):
                new_req.remove_header("Cookie")
        return new_req

def _urlopen(req, timeout, proxy="", trusted_host="", cookie_provider=None, cancel_flag=None, header_deadline=60):
    """프록시 설정이 있으면 폴백 직접 접속도 프록시를 탄다.
    안 그러면 yt-dlp는 프록시, 폴백은 직접 접속으로 새어 나간다 (38회차)."""
    handlers = [_GuardedRedirect(trusted_host, proxy, cookie_provider)]
    if not proxy:
        handlers.append(urllib.request.ProxyHandler({}))  # 환경변수 프록시 자동 적용 차단 (45회차)
    if proxy:
        if not _valid_proxy(proxy):
            raise ValueError("프록시 주소 형식이 잘못됐습니다 (예: http://127.0.0.1:8080). 고급 설정에서 확인하세요.")
        handlers.append(_NoBypassProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    try:  # 한글 경로 주소가 ascii 인코딩 오류로 죽지 않게 (55회차)
        req.full_url.encode("ascii")
    except UnicodeEncodeError:
        from urllib.parse import quote as _quote
        _p = urlparse(req.full_url)
        _host = (_p.hostname or "").encode("idna").decode("ascii")
        if ":" in _host:
            _host = f"[{_host}]"  # IPv6 대괄호 유지 (63회차)
        _netloc = _host + (f":{_p.port}" if _p.port else "")
        if _p.username:
            _netloc = _quote(_p.username, safe="") + ((":" + _quote(_p.password or "", safe="")) if _p.password else "") + "@" + _netloc
        req.full_url = _p._replace(netloc=_netloc, path=_quote(_p.path, safe="/%:@!$&'()*+,;=~-._"),
                                   query=_quote(_p.query, safe="=&%/:@!$'()*+,;~-._?")).geturl()
    def _open_checked():
        try:
            return opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                raise ValueError("주소가 계속 다른 주소로 넘어가며 반복돼 중단했습니다"
                                 "(리다이렉트 반복). 브라우저에서 열리는 최종 영상 주소로 다시 시도하세요.") from None
            raise
        except Exception as e:
            if proxy and _is_proxy_connect_error(e):
                raise ValueError(_PROXY_DEAD_MSG) from None
            raise
    def _attach_jar(resp):
        # 최종 응답 Set-Cookie까지 보관하고, 재요청 쪽이 jar를 이어받게 붙인다.
        # 폴백이 미디어를 재요청할 때 리다이렉트 쿠키를 잃던 것 수정 (72회차 A4).
        try:
            handlers[0]._store_set_cookies(resp.geturl(), resp.headers)
        except Exception:
            pass
        with contextlib.suppress(Exception):
            resp._vd_redirect = handlers[0]  # 목 응답 등 속성 불가 객체 방어
        return resp
    if not cancel_flag and not header_deadline:
        return _attach_jar(_open_checked())
    # 헤더 trickle(소켓 타임아웃 직전 1바이트씩)은 opener.open이 무기한
    # 반환하지 않는다. 별도 스레드에서 열고 취소/전체 마감 시 메인만 빠져나온다.
    # 늦게 도착한 응답은 닫는다 (68회차 점검 A4).
    import threading as _threading
    _box = {}
    def _open():
        try:
            _box["resp"] = _open_checked()
        except BaseException as _e:  # noqa: BLE001 - 메인으로 전달
            _box["err"] = _e
        if _box.get("abandoned") and _box.get("resp") is not None:
            try:
                _box["resp"].close()
            except Exception:
                pass
    _t = _threading.Thread(target=_open, daemon=True)
    _t.start()
    _t0 = time.monotonic()
    while _t.is_alive():
        if cancel_flag and cancel_flag():
            _box["abandoned"] = True
            raise Cancelled()
        if header_deadline and time.monotonic() - _t0 > header_deadline:
            _box["abandoned"] = True
            raise ValueError("서버 응답이 너무 느려 중단했습니다. 다시 시도하세요.")
        _t.join(0.2)
    if "err" in _box:
        raise _box["err"]
    return _attach_jar(_box["resp"])


def _merged_cookie_provider(resp, settings):
    """폴백 재요청용 쿠키 제공자: 브라우저/파일 쿠키 + 리다이렉트 jar 쿠키 병합."""
    _handler = getattr(resp, "_vd_redirect", None)
    def _provider(u):
        base = _fallback_cookie_header(u, settings)
        if _handler is None:
            return base
        _names = {x.split("=", 1)[0].strip() for x in base.split(";") if "=" in x}
        _jar = [v for _l, v in _handler._jar_header(u) if v.split("=", 1)[0] not in _names]
        return "; ".join([x for x in [base] + _jar if x])
    return _provider


def _decompress_bytes(data: bytes, encoding: str, cap: int, strict: bool = False) -> bytes:
    """gzip/deflate 본문 해제. deflate는 zlib 래핑(RFC1950)과 raw 둘 다 시도.
    해제 후 cap을 넘으면 잘라서 반환한다 (압축 폭탄 방어).
    strict면 절단(eof 없음)/CRC 오류/cap 초과를 오류로 본다. 페이지 폴백의
    의도된 절단과 직접 다운로드 완성 판정을 구분한다 (68회차 점검 A3)."""
    import zlib as _zlib
    encs = [e.strip() for e in (encoding or "").lower().split(",") if e.strip() in ("gzip", "deflate")]
    out = data
    for _i, enc in enumerate(reversed(encs)):  # gzip, gzip 같은 이중 압축도 겹마다 해제 (64회차)
        wbits_list = (31,) if enc == "gzip" else (_zlib.MAX_WBITS, -_zlib.MAX_WBITS)
        for wbits in wbits_list:
            try:
                # unconsumed_tail drain + gzip 다중 멤버 이어 풀기 (72회차 A1/A2).
                # 예전엔 첫 멤버만 풀고 뒷부분을 조용히 버렸다.
                _src, _acc = out, b""
                while True:
                    d = _zlib.decompressobj(wbits)
                    while _src and len(_acc) <= cap:
                        _acc += d.decompress(_src, cap + 1 - len(_acc))
                        _src = d.unconsumed_tail
                    if len(_acc) > cap:
                        break
                    if d.eof and d.unused_data:
                        if wbits != 31:
                            if strict:
                                raise _zlib.error("trailing data")
                            break
                        _src = d.unused_data  # 다음 gzip 멤버
                        continue
                    break
                out = _acc
                if strict and len(out) <= cap:
                    out += d.flush()
                    if not d.eof:
                        raise ValueError("다운로드가 중간에 끊겼습니다. 다시 시도하면 이어받습니다.")
                break
            except _zlib.error:
                if strict and wbits == 31:
                    raise ValueError("압축 응답이 손상돼 중단했습니다. 다시 시도하세요.") from None
                continue
        else:
            raise ValueError("압축 응답을 풀 수 없습니다.")
        if len(out) > cap:
            if strict:
                raise ValueError("압축 응답이 너무 커 중단했습니다.")
            return out[:cap + 1] if _i < len(encs) - 1 else out[:cap]
    return out[:cap] if encs else data[:cap]

def _decode_page(data: bytes, content_type: str) -> str:
    """페이지 문자셋 판정: Content-Type > meta charset > UTF-8 시도 > CP949.
    EUC-KR 페이지의 한글 미디어 주소가 UTF-8 ignore로 깨지던 것 방지."""
    if data[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"):
        with contextlib.suppress(Exception):
            return data.decode("utf-32")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        with contextlib.suppress(Exception):
            return data.decode("utf-16")
    charset = None
    m = re.search(r"charset=[\"']?([\w.-]+)", content_type or "", re.I)  # quoted-string 허용 (68회차 A)
    if m:
        charset = m.group(1)
    if not charset:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w.-]+)", data[:4096], re.I)
        if m:
            charset = m.group(1).decode("ascii", "ignore")
    if charset:
        try:
            return data.decode(charset, "replace")  # 깨진 바이트 1개로 전체를 다른 코덱으로 오독 방지
        except LookupError:
            pass
    for enc in ("utf-8", "cp949"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "ignore")

def fallback_download(url, settings, on_status=None, cancel_flag=None, _depth=0, progress_hook=None):
    _user_host = _origin_of(url)  # 사용자가 직접 넣은 주소와 같은 origin만 허용, 다른 포트 내부 서비스는 차단 (67회차 A)
    # 사용자가 직접 미디어 주소를 넣은 경우 페이지로 읽으면 바이너리를 파싱해 실패한다.
    if re.search(r"\.(?:mp4|webm|mov|mkv|m4v|mp3|m4a|m3u8|mpd|ts|avi)$", urlparse(url).path, re.I):
        out = Path(settings["out_dir"])
        if out.exists() and not out.is_dir():
            raise ValueError(f"저장 위치가 폴더가 아닙니다: {out} (파일입니다). 다른 폴더를 선택하세요.")
        out.mkdir(parents=True, exist_ok=True)
        try:
            item = _fallback_item(url, settings.get("referer") or url, settings, out, 1, on_status, cancel_flag, _depth,
                                  progress_hook, proxy=settings.get("proxy", ""), trusted_host=_user_host)
        except Cancelled:
            return DownloadResult(False, "취소됨", cancelled=True)
        except Exception as e:
            if is_rate_limited(e):
                return DownloadResult(False, "사이트가 요청이 너무 많다고 막았습니다(429).", category="rate_limited",
                                      rate_limited=True, retry_after=parse_retry_after(e))
            _cat = error_category(str(e))
            return DownloadResult(False, translate_error(e) if _cat != "unknown" else str(e)[:200], category=_cat)
        if isinstance(item, DownloadResult):
            return item
        return DownloadResult(True, item or url)
    headers = dict(UA); headers["Accept-Encoding"] = "identity"
    cookie = _fallback_cookie_header(url, settings)
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, headers=headers)
    try:
        _resp = _urlopen(req, timeout=30, proxy=settings.get("proxy", ""), trusted_host=_user_host,
                         cookie_provider=lambda _x: _fallback_cookie_header(_x, settings),
                         cancel_flag=cancel_flag)
    except ValueError as e:
        if "차단된 주소" in str(e):
            return DownloadResult(False, "차단된 주소입니다.", category="blocked")
        if error_category(e) in ("proxy", "redirect"):
            return DownloadResult(False, translate_error(e), category=error_category(e))
        raise
    except Exception as e:
        if is_rate_limited(e):
            return DownloadResult(False, "사이트가 요청이 너무 많다고 막았습니다(429).",
                                  category="rate_limited", rate_limited=True,
                                  retry_after=parse_retry_after(e))
        if error_category(e) in ("proxy", "redirect", "http", "network", "dns", "ssl"):
            return DownloadResult(False, translate_error(e), category=error_category(e))
        raise
    with _resp as r:
        if is_blocked_media_url(r.geturl()) and not _trusted_origin(r.geturl(), _user_host):
            return DownloadResult(False, "차단된 주소입니다.", category="blocked")
        _ctype = ((getattr(r, "headers", {}) or {}).get("Content-Type") or "").lower().split(";")[0].strip()
        if _ctype.startswith(("video/", "audio/")) or _ctype in (
                "application/vnd.apple.mpegurl", "application/x-mpegurl", "application/mpegurl",
                "application/dash+xml", "application/octet-stream", "binary/octet-stream",
                "application/mp4", "application/x-mp4", "application/webm",
                "application/x-matroska", "application/ogg", "application/x-ogg"):
            # octet-stream/application/mp4 등 오표기도 직접 받아 서명으로 판정한다 (69회차)
            # 확장자 없는 주소가 실제로는 미디어인 경우 (62회차): 페이지로 파싱하지 않고 직접 받는다
            _final = r.geturl()
            out = Path(settings["out_dir"]); out.mkdir(parents=True, exist_ok=True)
            try:
                if "mpegurl" in _ctype or _ctype == "application/dash+xml":
                    item = _fallback_item(_final, url, settings, out, 1, on_status, cancel_flag, _depth,
                                          progress_hook, proxy=settings.get("proxy", ""), trusted_host=_user_host,
                                          force_m3u8=True)  # 쿼리 꼼수는 path 판정에 안 걸려 플레이리스트 텍스트가 저장됐음
                else:
                    item = _download_direct(_final, url, out, 1, on_status, cancel_flag,
                                            progress_hook=progress_hook, proxy=settings.get("proxy", ""),
                                            rate_bps=int(settings.get("speed_limit_kbps") or 0) * 1024,
                                            cookie_header=_merged_cookie_provider(r, settings)(_final),
                                            cookie_provider=_merged_cookie_provider(r, settings),
                                            trusted_host=_user_host)
            except Cancelled:
                return DownloadResult(False, "취소됨", cancelled=True)
            except Exception as e:
                return DownloadResult(False, str(e)[:200], category=error_category(str(e)),
                                      rate_limited=is_rate_limited(e), retry_after=parse_retry_after(e))
            return item if isinstance(item, DownloadResult) else DownloadResult(True, item or url)
        _chunks, _got, _deadline = [], 0, time.monotonic() + 60
        while _got < 5 * 1024 * 1024:
            if cancel_flag and cancel_flag():
                return DownloadResult(False, "취소됨", cancelled=True)
            if time.monotonic() > _deadline:
                return DownloadResult(False, "페이지 응답이 너무 느려 중단했습니다.", category="network")
            _read1 = getattr(r, "read1", None)
            _c = _read1(min(65536, 5 * 1024 * 1024 - _got)) if _read1 else r.read(min(65536, 5 * 1024 * 1024 - _got))
            if not _c:
                break
            _chunks.append(_c); _got += len(_c)
        raw = b"".join(_chunks)
        try:
            raw = _decompress_bytes(raw, (getattr(r, "headers", {}) or {}).get("Content-Encoding") or "", 5 * 1024 * 1024)
        except Exception:
            return DownloadResult(False, "페이지 응답 압축을 풀 수 없습니다.", category="network")
        html = _decode_page(raw, (getattr(r, "headers", {}) or {}).get("Content-Type") or "")
        _final_url = r.geturl()
    # Content-Type이 text여도 본문 서명이 미디어/m3u8면 페이지가 아니다 (69회차)
    if _media_signature_ext(raw[:4096]) or raw.lstrip()[:7] == b"#EXTM3U":
        out = Path(settings["out_dir"]); out.mkdir(parents=True, exist_ok=True)
        try:
            if raw.lstrip()[:7] == b"#EXTM3U":
                item = _fallback_item(_final_url, url, settings, out, 1, on_status, cancel_flag,
                                      _depth, progress_hook, proxy=settings.get("proxy", ""),
                                      trusted_host=_user_host, force_m3u8=True)
            else:
                item = _download_direct(_final_url, url, out, 1, on_status, cancel_flag,
                                        progress_hook=progress_hook, proxy=settings.get("proxy", ""),
                                        rate_bps=int(settings.get("speed_limit_kbps") or 0) * 1024,
                                        cookie_header=_merged_cookie_provider(_resp, settings)(_final_url),
                                        cookie_provider=_merged_cookie_provider(_resp, settings),
                                        trusted_host=_user_host)
        except Cancelled:
            return DownloadResult(False, "취소됨", cancelled=True)
        except Exception as e:
            _cat = error_category(str(e))
            return DownloadResult(False, translate_error(e) if _cat != "unknown" else str(e)[:200],
                                  category=_cat, rate_limited=is_rate_limited(e),
                                  retry_after=parse_retry_after(e))
        return item if isinstance(item, DownloadResult) else DownloadResult(True, item or url)
    # 개수 제한 설계 (69회차): 재생목록 OFF면 대표 영상 1개만 받고 나머지가
    # 있음을 알린다. partial로 만들면 실패 목록에 영원히 남으므로 안내만 한다.
    # 재생목록 ON이면 기존 상한(최대 20개/설정값)까지 받고 절단을 알린다.
    # 상대 미디어 주소는 리다이렉트 최종 URL 기준으로 해석한다 (72회차 A3)
    _all_media = [u for u in parse_page_media(html, _final_url, allow_host=_user_host) if u != url]
    try:  # 광고로 보이는 주소(광고 서버·/ads/·VAST 등)는 맨 뒤로: 대표 1개를 고를 때 광고를 받지 않게 (v2.3.2)
        import sniff as _sn
        _ads = [u for u in _all_media if _sn._AD_URL.search(u)]
        if _ads and len(_ads) < len(_all_media):
            _all_media = [u for u in _all_media if u not in _ads]
            log(f"광고로 보이는 주소 {len(_ads)}개는 받지 않습니다.")
    except Exception:
        pass
    if not settings.get("title_hint"):
        # index.m3u8 같은 주소 이름 대신 페이지 제목으로 저장
        _tm = re.search(r"<title[^>]*>(.*?)</title>", html[:200000], re.I | re.S)
        import html as _html
        _pt = sanitize_text(_html.unescape(_tm.group(1)))[:150].strip() if _tm else ""
        if _pt:
            settings = {**settings, "title_hint": _pt}
    _total_media = len(_all_media)
    if settings.get("playlist"):
        _fb_limit = min(20, int(settings.get("playlist_limit") or 20))
    else:
        _fb_limit = 1
    media = _all_media[:_fb_limit]
    _trunc_note = ""
    if _total_media > len(media):
        _more = f"{_total_media}개 이상" if _total_media >= 100 else f"{_total_media}개"
        if settings.get("playlist"):
            _trunc_note = (f" (페이지 영상 전체 {_more} 중 {len(media)}개까지만 받았습니다."
                           " 개수 제한을 늘리면 나머지를 받을 수 있습니다)")
        else:
            _trunc_note = (f" (페이지에 영상이 {_more} 있어 첫 번째만 받았습니다."
                           " 모두 받으려면 재생목록을 켜세요)")
    if not media:
        return DownloadResult(False, "페이지에서 영상을 찾지 못했습니다.", category="not_found")
    out = Path(settings["out_dir"])
    if out.exists() and not out.is_dir():
        raise ValueError(f"저장 위치가 폴더가 아닙니다: {out} (파일입니다). 다른 폴더를 선택하세요.")
    out.mkdir(parents=True, exist_ok=True)
    done, errors = [], []
    agg = {"rate": False, "retry": None, "partial": False}
    for i, u in enumerate(media, 1):
        if cancel_flag and cancel_flag():
            return DownloadResult(bool(done), "취소됨" if not done else ", ".join(done) + " (일부 취소됨)", cancelled=not done, partial=bool(done))
        try:
            item = _fallback_item(u, url, settings, out, i, on_status, cancel_flag, _depth, progress_hook,
                                  proxy=settings.get("proxy", ""), trusted_host=_user_host)
            if item is not None:
                if isinstance(item, DownloadResult):
                    done.append(item.message)
                    agg["rate"] = agg["rate"] or item.rate_limited
                    agg["partial"] = agg["partial"] or item.partial
                    if item.retry_after is not None:
                        agg["retry"] = max(agg["retry"] or 0, item.retry_after)
                else:
                    done.append(item)
        except Cancelled:
            return DownloadResult(bool(done), "취소됨" if not done else ", ".join(done) + " (일부 취소됨)", cancelled=not done, partial=bool(done))
        except _DeclaredTooBig as e:
            errors.append(str(e)[:200])  # 선언 크기만 큰 항목은 건너뛰고 다음 항목 계속 (68회차 점검 A7)
            log(f"폴백 항목 실패: {u[:120]} {e}")
        except Exception as e:
            if error_category(e) in ("disk", "permission", "proxy"):
                return DownloadResult(bool(done), translate_error(e), category=error_category(e), partial=bool(done))
            errors.append(str(e)[:200])  # 하나 실패해도 나머지는 계속 (부분 성공 보존)
            log(f"폴백 항목 실패: {u[:120]} {e}")
            if is_rate_limited(e):
                # 같은 호스트를 계속 두드리면 차단만 길어진다. 남은 항목 중단.
                retry = parse_retry_after(e)
                suffix = f" 사이트가 안내한 대기 시간은 약 {retry}초입니다." if retry else ""
                if done:
                    return DownloadResult(True, ", ".join(done) + f" (요청 과다(429)로 나머지 중단){suffix}", category="rate_limited", rate_limited=True, retry_after=retry, partial=True)
                return DownloadResult(False, f"사이트가 요청이 너무 많다고 막았습니다(429).{suffix}", category="rate_limited", rate_limited=True, retry_after=retry)
    if done:
        note = (f" (일부 실패 {len(errors)}개)" if errors else "") + _trunc_note
        return DownloadResult(True, ", ".join(done) + note,
                              category="rate_limited" if agg["rate"] else "ok",
                              rate_limited=agg["rate"], retry_after=agg["retry"],
                              partial=bool(errors) or agg["partial"])
    _fail_msg = (translate_error(errors[0]) if errors and error_category(errors[0]) != "unknown"
                 else errors[0] if errors else "다운로드된 파일 없음")
    return DownloadResult(False, _fail_msg + _trunc_note, category=error_category(errors[0]) if errors else "not_found", rate_limited=bool(errors) and is_rate_limited(errors[0]))

def _read_part_meta(part):
    try:
        meta_path = part.with_name(part.name + ".meta")
        st = meta_path.lstat()
        import stat as _stat
        # FIFO면 read가 무한 대기, 거대 파일은 통째로 읽힌다 (66회차 A)
        if not _stat.S_ISREG(st.st_mode) or st.st_size > 64 * 1024:
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return meta if isinstance(meta, dict) else None  # [] 등 비-dict면 죽지 않게
    except Exception:
        return None

def _discard_part(part):
    part.unlink(missing_ok=True)
    part.with_name(part.name + ".meta").unlink(missing_ok=True)

def _find_resume(out, base, u):
    """이어받을 .part 탐색. (dest, part, resume_from)
    glob 패턴이 아닌 정확한 이름 비교 (a[1].mp4가 a1.mp4.part를 잡던 버그 방지).
    메타의 URL이 다른 부분 파일은 다른 영상이므로 건너뛴다."""
    dest = unique_path(out / base)
    part = dest.with_name(dest.name + ".part")
    stem, dot, ext = base.rpartition(".")
    if dot and stem and ext:
        numbered = re.compile(re.escape(stem) + r" \(\d+\)\." + re.escape(ext) + r"\.part")
    else:
        numbered = re.compile(re.escape(base) + r" \(\d+\)\.part")
    try:
        names = [e.name for e in os.scandir(out)] if out.exists() else []
    except OSError:
        names = []
    # 윈도우 파일시스템은 대소문자를 구분하지 않는다: Video.mp4.part를
    # video.mp4로 받으면 같은 파일이라 메타 검증 없이 잘라 버리게 된다.
    _base_cf = (base + ".part").casefold()
    cands = [n for n in names if n.casefold() == _base_cf
             or numbered.fullmatch(n) or numbered.fullmatch(n.casefold())]
    def _sz(n):
        try: return (out / n).stat().st_size
        except OSError: return -1
    for name in sorted(cands, key=_sz, reverse=True):  # 가장 많이 받은 part부터
        cand = out / name
        meta = _read_part_meta(cand)
        if meta is None:
            continue  # 메타 없는 part는 어느 영상인지 알 수 없어 이어받지 않음 (하이브리드 방지)
        import hashlib as _hl
        same = (meta.get("url_hash") == _hl.sha256(u.encode()).hexdigest()
                or meta.get("url") == u)  # 구버전 meta 호환
        if not same:
            continue
        try:
            if cand.is_symlink() or not cand.is_file():
                continue  # 폴더/FIFO part는 이어받지 않음 (무한 대기 방지)
            size = cand.stat().st_size
        except OSError:
            continue  # 탐색 중 지워진 파일
        return cand.with_name(name[:-5]), cand, size
    # Content-Disposition으로 이름이 바뀐 part는 기본 이름 탐색에 안 잡힌다.
    # 메타의 URL 해시가 같은 .part를 찾아 이어받는다 (고아 part 방지, 62회차).
    import hashlib as _hl3
    _want = _hl3.sha256(u.encode()).hexdigest()
    # 가장 많이 받은 part부터 (파일시스템 순서에 좌우되지 않게, 66회차 A)
    for name in sorted((n for n in names if n.lower().endswith(".part")),
                       key=_sz, reverse=True):
        cand = out / name
        meta = _read_part_meta(cand)
        if meta and (meta.get("url_hash") == _want or meta.get("url") == u):
            try:
                if cand.is_symlink() or not cand.is_file():
                    continue
                return cand.with_name(name[:-5]), cand, cand.stat().st_size
            except OSError:
                continue
    return dest, part, 0

_EXEC_EXTS = {".bat", ".cmd", ".exe", ".scr", ".ps1", ".vbs", ".js", ".jse", ".msi",
              ".com", ".sh", ".jar", ".hta", ".lnk", ".reg", ".dll", ".cpl", ".wsf"}
_MEDIA_NAME_EXTS = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".m4a", ".mp3", ".avi", ".ts", ".m3u8"}
def _safe_media_name(raw_name, out=None):
    """미디어 확장자만 그대로 저장한다 (run.py/.html 등 활성 콘텐츠 방지).
    전체 경로가 윈도우 MAX_PATH(260)를 넘지 않게 파일명을 더 줄인다."""
    budget = 100
    if out is not None:
        budget = max(24, min(100, 250 - len(str(out)) - 6))  # .part+여유 포함
    base = safe_filename(raw_name, max_len=budget)
    if Path(base).suffix and Path(base).suffix.lower() not in _MEDIA_NAME_EXTS:
        base += ".download"  # 확장자 없음은 Content-Type 추론에 맡긴다
    return base

def _prepare_direct_target(u, out, idx):
    """저장 대상 결정 + 심볼릭 링크/경로 탈출 방어. (dest, part, resume_from)"""
    raw_name = unquote(Path(urlparse(u).path).name) or f"video{idx}.mp4"
    base = _safe_media_name(raw_name, out)
    dest, part, resume_from = _find_resume(out, base, u)
    if part.is_symlink() or dest.is_symlink():
        part.unlink(missing_ok=True)  # 링크를 따라 밖으로 쓰지 않는다
        resume_from = 0
        dest = unique_path(out / base)
        part = dest.with_name(dest.name + ".part")
    _meta = _read_part_meta(part) if os.path.lexists(part) else None
    import hashlib as _hl2
    _meta_mismatch = _meta is not None and not (
        _meta.get("url_hash") == _hl2.sha256(u.encode()).hexdigest() or _meta.get("url") == u)
    if resume_from == 0 and os.path.lexists(part) and (
            _meta_mismatch or not part.is_file()):
        # 메타 불일치/폴더/FIFO인 기존 part를 건드리지 않고 새 이름으로
        # (대소문자만 다른 다른 영상 part를 윈도우에서 절단하는 것 방지.
        #  메타 없는 정확히 같은 이름 part는 기존 동작대로 덮어쓴다)
        dest = unique_path(dest.with_name(dest.stem + " (1)" + dest.suffix)) \
            if not os.path.lexists(dest) else unique_path(dest)
        part = dest.with_name(dest.name + ".part")
        while os.path.lexists(part):
            dest = unique_path(dest.with_name(dest.stem + " (1)" + dest.suffix))
            part = dest.with_name(dest.name + ".part")
    if dest.resolve().parent != out.resolve():
        raise ValueError("경로가 올바르지 않습니다")
    return dest, part, resume_from

def _validator_value(v):
    """ETag/Last-Modified 검증자로 쓸 수 있는 값만 통과. 약한 ETag(W/)와
    비문자열/CRLF 포함 값은 검증자 없음으로 취급한다 (57회차 A2)."""
    if not isinstance(v, str):
        return None
    v = v.strip()
    if not v or len(v) > 500 or any(c in v for c in "\r\n\x00"):
        return None
    if v.startswith("W/"):
        return None
    return v

def _direct_headers(referer, part, resume_from, cookie_header=""):
    # 압축 본문을 받으면 길이 검증·재개가 어긋나므로 비압축을 요구한다.
    # 그래도 압축해 보내는 서버는 _download_direct에서 풀어서 받는다 (38회차).
    try:
        _rp = urlparse(referer)
        _host = _rp.hostname or ""
        if ":" in _host and not _host.startswith("["):
            _host = f"[{_host}]"  # IPv6 Referer 대괄호
        _ref = f"{_rp.scheme}://{_host}" + (f":{_rp.port}" if _rp.port else "") + "/" if _host else referer
    except Exception:
        _ref = referer
    headers = {**UA, "Referer": _ref, "Accept-Encoding": "identity"}
    if cookie_header:
        headers["Cookie"] = cookie_header
    if resume_from:
        headers["Range"] = f"bytes={resume_from}-"
        meta = _read_part_meta(part) or {}
        validator = _validator_value(meta.get("etag")) or _validator_value(meta.get("last_modified"))
        if validator:
            headers["If-Range"] = validator  # 원본이 바뀌었으면 서버가 200으로 처음부터 보냄
    return headers

def _handle_416(e, part, dest, resume_from, retry, trusted=False):
    """416 응답 처리. 반환: 완성 파일명 / "retry" / None(원래 오류 전파)"""
    if not resume_from:
        return None
    total_hdr = (e.headers.get("Content-Range") or "") if e.headers else ""
    m = re.search(r"/(\d{1,18})$", total_hdr.strip())
    if (m and int(m.group(1)) == resume_from) or (trusted and not m):
        # trusted: 총량 미상(*) 구간을 이어 요청했는데 416이면 구간 끝이 곧 전체 끝
        # 이미 다 받은 부분 파일
        dest = _signature_dest(part, dest)  # 확장자 오표기는 서명 기준으로 저장 (69회차)
        ok, why = verify_media_file(part, dest.suffix)
        if not ok:
            _discard_part(part)
            raise ValueError(f"받은 파일이 영상이 아닙니다 ({why}). 다시 시도하세요.") from None
        return _finalize_part(part, dest).name
    _discard_part(part)  # 부분 파일이 원본보다 큼: 버리고 처음부터
    return "retry" if retry < 1 else None

def _apply_content_disposition(r, out, dest, part, resume_from):
    """서버가 알려준 파일명 반영 (이어받는 중이면 이름 유지)."""
    if resume_from:
        return dest, part
    disp = r.headers.get("Content-Disposition") or ""
    m = re.search(r"filename\*=(?:([^']*)'[^']*')?([^;]+)", disp, re.I) or \
        re.search(r'filename="([^"]+)"', disp, re.I) or \
        re.search(r"filename=([^;]+)", disp, re.I)
    if not m:
        return dest, part
    charset = (m.group(1) if m.lastindex and m.lastindex >= 2 else None) or "utf-8"
    raw_name = m.group(m.lastindex).strip().strip('"')
    try:
        name = unquote(raw_name, encoding=charset, errors="replace")
    except (LookupError, ValueError):
        name = unquote(raw_name)
    try:  # UTF-8 원문이 latin-1로 잘못 디코딩된 헤더 복원
        name = name.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    _MEDIA_EXTS = {".mp4", ".webm", ".mkv", ".mov", ".m4v", ".m4a", ".mp3", ".avi", ".ts"}
    if Path(name).suffix.lower() not in _MEDIA_EXTS:
        return dest, part  # .html/.svg/.url 등 비미디어 이름은 원래 이름 유지
    cand = unique_path(out / _safe_media_name(name, out))
    if cand.resolve().parent != out.resolve() or cand.is_symlink():
        return dest, part
    new_part = cand.with_name(cand.name + ".part")
    if new_part.is_symlink():
        new_part.unlink(missing_ok=True)
    if os.path.lexists(new_part):
        return dest, part  # 기존 part(다른 영상/폴더)를 건드리지 않음
    # 락은 호출 쪽이 스트리밍 내내 보유한다 (확인만 하고 풀면 TOCTOU, 57회차 A)
    return cand, new_part

def _direct_total(r, resume_from):
    """응답에서 전체 길이와 실제 이어받기 위치 계산. (total, resume_from)"""
    _all_cl = r.headers.get_all("Content-Length") if hasattr(r.headers, "get_all") else None
    if _all_cl and len({str(v).strip() for v in _all_cl}) > 1:
        raise ValueError("서버 응답 길이가 올바르지 않아 중단했습니다.")  # 중복 헤더 줄 (64회차)
    _all_cr = r.headers.get_all("Content-Range") if hasattr(r.headers, "get_all") else None
    if _all_cr and len({str(v).strip() for v in _all_cr}) > 1:
        raise ValueError("서버가 잘못된 구간을 보내 중단했습니다. 다시 시도하면 처음부터 받습니다.")
    _cl = r.headers.get("Content-Length")
    if _cl is None or str(_cl).strip() == "":
        length = None
    elif re.fullmatch(r"\+?\d{1,18}", str(_cl).strip()):
        length = int(str(_cl).strip())
    else:
        raise ValueError("서버 응답 길이가 올바르지 않아 중단했습니다.")  # 쓰레기 길이는 검증 무력화 (62회차)
    if r.status != 206:
        _cr = (r.headers.get("Content-Range") or "").strip()
        _m = re.fullmatch(r"bytes (\d{1,18})-(\d{1,18})/(\d{1,18}|\*)", _cr)
        if _m and _m.group(3) != "*" and int(_m.group(2)) + 1 < int(_m.group(3)):
            # 200인데 부분 구간만 보낸 응답을 완성으로 확정하지 않는다 (62회차).
            # 전체 길이를 돌려주면 호출 쪽이 다음 구간을 이어 요청한다.
            if int(_m.group(1)) != 0:
                raise ValueError("서버가 잘못된 구간을 보내 중단했습니다. 다시 시도하면 처음부터 받습니다.")
            return int(_m.group(3)), 0
        # 서버가 Range를 무시하면 처음부터
        return length, 0 if resume_from else resume_from
    cr = (r.headers.get("Content-Range") or "").strip()
    m = re.fullmatch(r"bytes (\d{1,18})-(\d{1,18})/(\d{1,18}|\*)", cr)
    if not m or int(m.group(1)) != resume_from or int(m.group(2)) < int(m.group(1)) \
            or (m.group(3) != "*" and int(m.group(2)) >= int(m.group(3))):
        # 서버가 엉뚱한 구간을 보냄: 이어붙이면 파일이 조용히 깨진다
        raise ValueError("서버가 잘못된 구간을 보내 중단했습니다. 다시 시도하면 처음부터 받습니다.")
    seg_len = int(m.group(2)) - int(m.group(1)) + 1
    if length is not None and length != seg_len:
        raise ValueError("서버 응답 길이가 맞지 않아 중단했습니다.")
    if m.group(3) != "*":
        # 부분 구간(예: bytes 0-999/10000)도 정상이다. 전체 길이는 total로
        # 따로 돌려주고, 호출 쪽이 다음 구간을 이어 요청한다 (57회차).
        return int(m.group(3)), resume_from
    # 총량 미상(*): 구간 끝이 전체 끝이라는 보장이 없다. total=None으로 두고
    # 호출 쪽이 다음 구간을 이어 요청해 416/빈 응답으로 끝을 확인한다.
    return None, resume_from

_DISK_MARGIN = 50 * 1024 * 1024
_DISK_CHECK_EVERY = 2 * 1024 * 1024  # 동시 실행 경합 폭 축소 (68회차 A)
class _DeclaredTooBig(ValueError):
    """선언된 크기만으로 사전 중단. 실제 여유는 마진 이상이라 다른 항목은 계속 가능."""

def _check_direct_disk(out, total, resume_from):
    free = free_space(out)
    need = (total - resume_from) if total else None
    if need and free is not None and need > max(0, free - _DISK_MARGIN):
        if free >= _DISK_MARGIN:
            # 거짓 큰 Content-Length 하나로 폴백 전체가 중단되지 않게 항목 단위 실패로
            raise _DeclaredTooBig("선언된 파일 크기가 디스크 여유보다 커 중단했습니다")
        raise ValueError("디스크 공간이 부족해 중단했습니다")

def _segment_cap(r, resume_from):
    """Content-Range 구간 끝+1. chunked/무길이 응답이 구간을 넘어 쓰레기를
    이어붙이지 않게 본문 상한으로 쓴다 (68회차 점검 A1)."""
    cr = (r.headers.get("Content-Range") or "").strip() if getattr(r, "headers", None) else ""
    m = re.fullmatch(r"bytes (\d{1,18})-(\d{1,18})/(\d{1,18}|\*)", cr)
    if m and int(m.group(1)) == resume_from and int(m.group(2)) >= int(m.group(1)):
        return int(m.group(2)) + 1
    if m and resume_from == 0 and int(m.group(1)) == 0:
        return int(m.group(2)) + 1
    return None

def _stream_direct(r, part, resume_from, out, cancel_flag, total=None, progress_hook=None, rate_bps=0,
                   _clock=time.monotonic, _stall_window=30.0, _stall_min_bps=1024, seg_cap=None):
    """본문을 .part에 기록. 반환: 최종 크기. 취소 시 .part를 남겨 재개 가능.
    trickle 서버(소켓 타임아웃 직전에 1바이트씩)가 무기한 점유하지 않게
    구간 평균 속도가 하한 미만이면 중단한다. .part는 남아 재개된다 (68회차).
    속도 제한을 건 경우 하한은 제한 속도의 절반까지 낮춘다."""
    written = resume_from
    since_check = 0
    import time as _time
    started = _clock(); sent = 0
    _win_start = started; _win_bytes = 0
    _min_bps = min(_stall_min_bps, rate_bps // 2) if rate_bps else _stall_min_bps
    with open(part, "ab" if resume_from else "wb") as f:
        while True:
            if cancel_flag and cancel_flag():
                raise Cancelled()
            read1 = getattr(r, "read1", None)
            # 속도 제한이 낮으면 청크를 줄인다. 256KB 청크를 한 번에 받으면
            # 1KB/s 제한이어도 처음 청크만큼은 즉시 받아 제한이 무의미해진다.
            chunk_size = min(1024 * 256, max(4096, rate_bps)) if rate_bps else 1024 * 256
            chunk = read1(chunk_size) if read1 else r.read(chunk_size)
            if not chunk:
                break
            _cap = total
            if seg_cap is not None:
                _cap = seg_cap if _cap is None else min(_cap, seg_cap)
            if _cap is not None and written + len(chunk) > _cap:
                chunk = chunk[:max(0, _cap - written)]  # 구간 초과분은 버린다 (part 오염 방지, 62회차/68회차 점검 A1)
                if not chunk:
                    break
            written += len(chunk); since_check += len(chunk); _win_bytes += len(chunk)
            _now = _clock()
            if _min_bps > 0 and _now - _win_start >= _stall_window:
                if _win_bytes < _min_bps * (_now - _win_start):
                    raise ValueError("서버 응답이 너무 느려 중단했습니다. 다시 시도하면 이어받습니다.")
                _win_start = _now; _win_bytes = 0
            if since_check >= _DISK_CHECK_EVERY:
                since_check = 0
                free = free_space(out)
                # 현재 여유 자체와 비교한다. 쓴 양을 또 빼면 이중 계산이 되어
                # 여유가 충분한데도 중간에 중단된다 (30회차 재현 버그).
                if free is not None and free < _DISK_MARGIN:
                    raise ValueError("디스크 공간이 부족해 중단했습니다")
                # 동시 실행이 여유를 같이 먹으면 남은 양이 마진 안 여유를
                # 넘는 순간 중단한다. 단독 실행에서는 쓴 만큼 여유도 줄어
                # 이 조건이 새로 참이 되지 않는다 (68회차 A)
                if total and free is not None and (total - written) > max(0, free - _DISK_MARGIN):
                    raise ValueError("디스크 공간이 부족해 중단했습니다")
            f.write(chunk); f.flush()
            if progress_hook and total:
                # 쓰기 전에 보고하면 취소 시 보고량만큼 파일에 없다 (66회차 A)
                try:
                    progress_hook({"status": "downloading", "downloaded_bytes": written,
                                   "total_bytes": total, "speed": None, "eta": None})
                except Cancelled:
                    raise  # GUI 취소 신호는 삼키면 안 됨
                except Exception:
                    pass
            if rate_bps:
                # 정체 뒤 버스트 방지: 누적 허용량을 경과시간+1초분으로 제한 (토큰 버킷 상한)
                sent = min(sent + len(chunk),
                           int(((_time.monotonic() - started) + 1) * rate_bps) + len(chunk))
                # 제한 속도에 맞게 실제로 기다린다. 한 번에 오래 자면 취소가
                # 늦으므로 0.5초씩 나눠 자며 취소 신호를 확인한다.
                while True:
                    wait = sent / rate_bps - (_time.monotonic() - started)
                    if wait <= 0:
                        break
                    if cancel_flag and cancel_flag():
                        raise Cancelled()
                    _time.sleep(min(wait, 0.5))
    return written

def _finish_direct(part, dest, written, total, on_status):
    if total is not None and written != total:
        raise ValueError(f"다운로드가 중간에 끊겼습니다 ({written}/{total}바이트). 다시 시도하면 이어받습니다.")
    if written == 0:
        _discard_part(part)
        raise ValueError("빈 파일이 내려왔습니다")
    dest = _signature_dest(part, dest)  # 컨테이너 불일치는 서명 기준 rename 저장 (69회차)
    ok, why = verify_media_file(part, dest.suffix)
    if not ok:
        if why.startswith("파일을 읽을 수 없음"):
            # 폴더 삭제/권한 회수 등 파일시스템 오류를 로그인 페이지로 오진단 금지 (68회차 A)
            raise ValueError(f"저장 폴더에서 파일을 읽을 수 없습니다 ({why}). 폴더가 있는지 확인하세요.")
        # 오류 페이지/오염된 재개를 완성 파일로 남기지 않음
        _discard_part(part)
        raise ValueError(f"받은 파일이 영상이 아닙니다 ({why}). 로그인/차단 페이지일 수 있습니다.")
    dest = _finalize_part(part, dest)
    if on_status:
        with contextlib.suppress(Exception):
            on_status(f"저장: {dest.name} ({human_size(dest.stat().st_size)})")
    return dest.name

@contextlib.contextmanager
def _part_lock(part):
    """같은 .part를 두 프로세스가 동시에 쓰면 파일이 조용히 섞인다.
    락 파일 핸들에 OS 락을 걸어 프로세스 종료 시 자동 해제되게 한다.
    pid 생존 확인(os.kill)은 Windows에서 소유 프로세스를 죽일 수 있고,
    mtime stale 판정은 긴 다운로드/절전/시계 점프에서 락을 훔친다 (45회차)."""
    # 락 파일은 저장 폴더가 아니라 앱 폴더에 둔다. 저장 폴더에 .part.lock이
    # 파일마다 남아 사용자 폴더가 지저분해지던 것 방지. 대상 절대경로 해시로 구분.
    import hashlib as _hl
    _key = str(part.resolve())
    if os.name == "nt":
        _key = _key.casefold()  # 윈도우 경로는 대소문자 구분 없음
    APP_DIR.mkdir(parents=True, exist_ok=True)
    lock = APP_DIR / ("part-" + _hl.sha256(_key.encode()).hexdigest()[:8] + ".lock")
    fh = open(lock, "a+")  # noqa: SIM115 락 유지 위해 핸들을 열어 둠
    acquired = False
    try:
        try:
            try:
                import fcntl; fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except ImportError:
                import msvcrt; fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            acquired = True
        except OSError:
            raise ValueError("같은 파일을 다른 프로그램이 받는 중입니다. 끝나면 다시 시도하세요.") from None
        yield
    finally:
        if acquired:
            try:
                try:
                    import fcntl; fcntl.flock(fh, fcntl.LOCK_UN)
                except ImportError:
                    import msvcrt; fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except Exception:
                pass
        fh.close()
        # 락 파일은 지우지 않는다. 지우면 다른 프로세스가 새 파일을 만들어
        # 같은 이름에 두 개의 락이 생기는 경합이 된다.

class _EncodedReader:
    """gzip/deflate(다중 겹 포함) 증분 해제 리더 (68회차 점검 A4).
    원본 청크마다 취소/정체를 검사해 압축 trickle이 무기한 점유하지 못하고,
    이중 gzip도 통째로 메모리에 적재하지 않는다. 절단(eof 없음)은 오류."""
    def __init__(self, src, encs, cancel_flag=None, rate_bps=0):
        import zlib as _zlib
        self._zlib = _zlib
        self.src = src
        self.cancel_flag = cancel_flag
        self.layers = [{"enc": e, "d": None, "pending": b"", "wbits": None} for e in reversed(encs)]
        self.buf = b""; self.eof = False
        self._win_start = time.monotonic(); self._win_bytes = 0
        self._min_bps = min(1024, rate_bps // 2) if rate_bps else 1024
    def _drain(self, layer, data):
        """unconsumed_tail을 끝까지 비우고, gzip 다중 멤버(unused_data)도 이어 푼다.
        첫 청크가 256KB 넘게 팽창하면 tail이 남아 절단으로 오판하던 것(72회차 A2)과
        다중 멤버 gzip 뒷부분이 조용히 버려지던 것(72회차 A1) 수정."""
        _zlib = self._zlib
        out = b""
        while data:
            d = layer["d"]
            out += d.decompress(data, 262144)
            data = d.unconsumed_tail
            if d.eof:
                rest = d.unused_data
                if rest:
                    if layer["wbits"] != 31:
                        raise _zlib.error("trailing data")
                    layer["d"] = _zlib.decompressobj(31)  # 다음 gzip 멤버
                    data = rest + data
                elif data:
                    raise _zlib.error("trailing data")
        return out
    def _make(self, layer, chunk):
        _zlib = self._zlib
        if layer["enc"] == "gzip":
            layer["wbits"] = 31
            layer["d"] = _zlib.decompressobj(31)
            return self._drain(layer, chunk)
        # deflate: zlib 래핑/raw 판정 (2바이트 필요)
        layer["pending"] += chunk
        if len(layer["pending"]) < 2:
            return b""
        chunk, layer["pending"] = layer["pending"], b""
        for wbits in (_zlib.MAX_WBITS, -_zlib.MAX_WBITS):
            try:
                layer["wbits"] = wbits
                layer["d"] = _zlib.decompressobj(wbits)
                return self._drain(layer, chunk)
            except _zlib.error:
                layer["d"] = None
                continue
        raise ValueError("압축 응답을 풀 수 없습니다.")
    def _feed_layer(self, layer, data):
        if not data:
            return b""
        try:
            if layer["d"] is None:
                return self._make(layer, data)
            return self._drain(layer, data)
        except self._zlib.error:
            raise ValueError("압축 응답이 손상돼 중단했습니다. 다시 시도하세요.") from None
    def _feed(self, data):
        for layer in self.layers:
            data = self._feed_layer(layer, data)
            if not data:
                return b""
        return data
    def _finish(self):
        data = b""
        for layer in self.layers:
            if data:
                data = self._feed_layer(layer, data)
            if layer["d"] is None:
                if layer["pending"] and layer["enc"] == "deflate":
                    data = self._make(layer, b"\x00") + data
                if layer["d"] is None:
                    raise ValueError("다운로드가 중간에 끊겼습니다. 다시 시도하면 이어받습니다.")
            if not layer["d"].eof:
                raise ValueError("다운로드가 중간에 끊겼습니다. 다시 시도하면 이어받습니다.")
            try:
                data = data + layer["d"].flush()
            except self._zlib.error:
                raise ValueError("압축 응답이 손상돼 중단했습니다. 다시 시도하세요.") from None
        return data
    def read(self, n=-1):
        limit = n if n and n > 0 else 65536
        while len(self.buf) < limit and not self.eof:
            if self.cancel_flag and self.cancel_flag():
                raise Cancelled()
            read1 = getattr(self.src, "read1", None)
            chunk = read1(65536) if read1 else self.src.read(65536)
            if not chunk:
                self.eof = True
                self.buf += self._finish()
                break
            self._win_bytes += len(chunk)
            _now = time.monotonic()
            if self._min_bps > 0 and _now - self._win_start >= 30:
                if self._win_bytes < self._min_bps * (_now - self._win_start):
                    raise ValueError("서버 응답이 너무 느려 중단했습니다. 다시 시도하면 이어받습니다.")
                self._win_start = _now; self._win_bytes = 0
            self.buf += self._feed(chunk)
        out, self.buf = self.buf[:limit], self.buf[limit:]
        return out
    def read1(self, n=-1):
        return self.read(n)


class _PrefixReader:
    """서명 판정으로 먼저 읽은 앞부분을 스트림 앞에 다시 붙인다."""
    def __init__(self, prefix, src):
        self._prefix = prefix
        self._src = src
    def read(self, n=-1):
        if self._prefix:
            if n is None or n < 0 or n >= len(self._prefix):
                out, self._prefix = self._prefix, b""
                return out
            out, self._prefix = self._prefix[:n], self._prefix[n:]
            return out
        return self._src.read(n)
    def read1(self, n=-1):
        return self.read(n)

def _download_direct(u, referer, out, idx, on_status, cancel_flag, _retry=0, progress_hook=None, proxy="", rate_bps=0, cookie_header="", _segment=0, _trusted_resume=False, trusted_host="", cookie_provider=None):
    """직접 mp4 등 다운로드: .part + Range 재개 + 길이 검증 + 빈/오류 파일 거부.
    재개 메타(.part.meta)로 같은 이름 다른 영상의 부분 파일을 이어받지 않는다.
    부분 206 구간은 재귀가 아닌 루프로 이어 요청한다 (작은 구간 서버에서도
    스택/상한에 걸리지 않게, 57회차 A2). 확정된 dest/part를 루프 내내 유지해
    Content-Disposition 이름 변경 후에도 구간 연속이 깨지지 않는다."""
    if (is_blocked_media_url(u) or (not proxy and _host_resolves_private(u))) and not _trusted_origin(u, trusted_host):
        raise ValueError("차단된 주소입니다")
    dest, part, resume_from = _prepare_direct_target(u, out, idx)
    if resume_from and not _trusted_resume:
        _meta0 = _read_part_meta(part) or {}
        if not (_validator_value(_meta0.get("etag")) or _validator_value(_meta0.get("last_modified"))):
            # 검증자 없는 재개는 원본이 같은 크기로 바뀌면 하이브리드가 된다.
            # 단, 이미 전체 크기(meta total 일치)이고 미디어 검증까지 통과하면
            # 완성본으로 확정해 버리지 않는다.
            _mtotal = _meta0.get("total")
            if type(_mtotal) is int and _mtotal == resume_from and resume_from > 0:
                dest = _signature_dest(part, dest)
                _ok, _why = verify_media_file(part, dest.suffix)
                if _ok:
                    with _part_lock(part):
                        return _finalize_part(part, dest).name
            _discard_part(part)
            dest, part, resume_from = _prepare_direct_target(u, out, idx)
    # _retry>=100은 구 재귀 진입 규약 호환 (락 보유 상태로 들어온 경우)
    retry = _retry - 100 if _retry >= 100 else _retry
    segment = _segment
    trusted = _trusted_resume
    with contextlib.ExitStack() as _locks:
        _locked_parts = set()
        def _lock_part(pth):
            key = str(pth.resolve())
            if key in _locked_parts:
                return True
            try:
                _locks.enter_context(_part_lock(pth))
            except ValueError:
                return False
            _locked_parts.add(key)
            return True
        if _retry < 100 and not _lock_part(part):
            raise ValueError("같은 파일을 다른 프로그램이 받는 중입니다. 끝나면 다시 시도하세요.")
        _loop_t0 = time.monotonic(); _loop_bytes0 = resume_from
        while True:
            if cancel_flag and cancel_flag():
                raise Cancelled()
            _seg_start = resume_from
            req = urllib.request.Request(u, headers=_direct_headers(referer, part, resume_from, cookie_header))
            try:
                resp = _urlopen(req, timeout=20, proxy=proxy, trusted_host=trusted_host,
                                cookie_provider=cookie_provider, cancel_flag=cancel_flag)
            except urllib.error.HTTPError as e:
                if e.code == 416:
                    outcome = _handle_416(e, part, dest, resume_from, retry, trusted=trusted)
                    if outcome == "retry":
                        retry += 1; trusted = False; segment = 0
                        dest, part, resume_from = _prepare_direct_target(u, out, idx)
                        if not _lock_part(part):
                            raise ValueError("같은 파일을 다른 프로그램이 받는 중입니다. 끝나면 다시 시도하세요.") from None
                        continue
                    if outcome is not None:
                        return outcome
                raise
            restart = False
            with resp as r:
                if (is_blocked_media_url(r.geturl()) or (not proxy and _host_resolves_private(r.geturl()))) \
                        and not _trusted_origin(r.geturl(), trusted_host):
                    raise ValueError("차단된 주소입니다")
                ctype = (r.headers.get("Content-Type") or "").lower()
                # text/json 오표기여도 본문 서명이 미디어면 받는다. 거부는
                # 스트림 직전 서명 peek에서 서명도 텍스트일 때만 한다 (69회차).
                if not resume_from:
                    _cand_dest, _cand_part = _apply_content_disposition(r, out, dest, part, resume_from)
                    if _cand_part != part:
                        if _lock_part(_cand_part):
                            dest, part = _cand_dest, _cand_part
                        # 락을 못 잡으면 원래 이름으로 받는다 (동시 기록 방지)
                _enc0 = (r.headers.get("Content-Encoding") or "").lower()
                _encoded = "gzip" in _enc0 or "deflate" in _enc0
                if r.status == 206 and _encoded:
                    _m = re.fullmatch(r"bytes (\d{1,18})-(\d{1,18})/(\d{1,18}|\*)",
                                      (r.headers.get("Content-Range") or "").strip())
                    if _m and int(_m.group(1)) == resume_from and int(_m.group(2)) >= int(_m.group(1)) \
                            and (_m.group(3) == "*" or int(_m.group(2)) < int(_m.group(3))):
                        _is_full = (int(_m.group(1)) == 0 and _m.group(3) != "*"
                                    and int(_m.group(2)) == int(_m.group(3)) - 1)
                        if not _is_full:
                            _discard_part(part)
                            if retry < 1:
                                retry += 1; trusted = False; segment = 0; restart = True
                            else:
                                raise ValueError("서버가 압축된 부분 구간만 보내 중단했습니다. 다시 시도하세요.")
                        else:
                            _cl = r.headers.get("Content-Length")
                            if _cl is not None:
                                try:
                                    if int(str(_cl).strip()) < 0 or "," in str(_cl):
                                        raise ValueError
                                except (TypeError, ValueError):
                                    raise ValueError("서버 응답 길이가 올바르지 않아 중단했습니다.") from None
                            total, resume_from = None, 0
                    else:
                        total, resume_from = _direct_total(r, resume_from)
                else:
                    try:
                        total, resume_from = _direct_total(r, resume_from)
                    except ValueError as _se:
                        if "잘못된 구간" in str(_se) and resume_from:
                            # 안내와 달리 part가 남아 같은 실패가 영구 반복되던 것:
                            # 폐기하고 같은 호출에서 처음부터 1회 재시도 (68회차 점검 A6)
                            _discard_part(part)
                            if retry < 1:
                                retry += 1; trusted = False; segment = 0
                                dest, part, resume_from = _prepare_direct_target(u, out, idx)
                                if not _lock_part(part):
                                    raise ValueError("같은 파일을 다른 프로그램이 받는 중입니다. 끝나면 다시 시도하세요.") from None
                                continue
                        raise
                if restart:
                    dest, part, resume_from = _prepare_direct_target(u, out, idx)
                    if not _lock_part(part):
                        raise ValueError("같은 파일을 다른 프로그램이 받는 중입니다. 끝나면 다시 시도하세요.")
                    continue
                _unknown_total_segment = (r.status == 206 and total is None and not _encoded)
                # 재개 검증: 응답 검증자가 메타와 다르면 원본이 바뀐 것.
                # 메타를 새 검증자로 덮기 전에 검사해야 세탁 하이브리드를 막는다.
                if resume_from:
                    _meta = _read_part_meta(part) or {}
                    _old_etag = _validator_value(_meta.get("etag"))
                    _old_lm = _validator_value(_meta.get("last_modified"))
                    _new_etag = _validator_value(r.headers.get("ETag"))
                    _new_lm = _validator_value(r.headers.get("Last-Modified"))
                    # 최초 재개에서 meta 검증자가 응답에 없으면 원본 동일성을
                    # 확인할 수 없어 하이브리드가 된다. 폐기 후 처음부터 받는다.
                    # 구간 연속(trusted) 중 소실은 같은 응답 흐름이라 옛 검증자를
                    # 보존하며 이어받는다 (68회차 점검 A2, 67회차 결정 좁힘).
                    _validator_lost = (not trusted and (_old_etag or _old_lm)
                                       and not _new_etag and not _new_lm)
                    _validator_mismatch = _validator_lost or (
                        (_old_etag and _new_etag and _new_etag != _old_etag) or
                        (not _old_etag and _old_lm and _new_lm and _new_lm != _old_lm))
                    _total_mismatch = bool(_meta.get("total") and total and _meta["total"] != total)
                    if _validator_mismatch or _total_mismatch:
                        _discard_part(part)
                        if retry < 1:
                            retry += 1; trusted = False; segment = 0
                            dest, part, resume_from = _prepare_direct_target(u, out, idx)
                            if not _lock_part(part):
                                raise ValueError("같은 파일을 다른 프로그램이 받는 중입니다. 끝나면 다시 시도하세요.")
                            continue
                        raise ValueError("원본 파일이 바뀌어 처음부터 다시 받아야 합니다.")
                encoding = _enc0
                reader = r
                if _encoded:
                    if resume_from:
                        _discard_part(part)
                        if retry < 1:
                            retry += 1; trusted = False; segment = 0
                            dest, part, resume_from = _prepare_direct_target(u, out, idx)
                            if not _lock_part(part):
                                raise ValueError("같은 파일을 다른 프로그램이 받는 중입니다. 끝나면 다시 시도하세요.")
                            continue
                        raise ValueError("서버가 압축 응답을 보내 이어받을 수 없습니다. 다시 시도하세요.")
                    _encs = [e.strip() for e in encoding.split(",") if e.strip() in ("gzip", "deflate")]
                    reader = _EncodedReader(r, _encs, cancel_flag, rate_bps)
                    total = None
                    _unknown_total_segment = False
                if not dest.suffix and not resume_from and not part.exists():
                    ext = {"video/mp4": ".mp4", "application/mp4": ".mp4", "application/x-mp4": ".mp4",
                           "video/webm": ".webm", "application/webm": ".webm", "video/quicktime": ".mov",
                           "video/x-matroska": ".mkv", "application/x-matroska": ".mkv",
                           "video/x-msvideo": ".avi", "video/mp2t": ".ts",
                           "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/webm": ".webm",
                           "audio/ogg": ".ogg", "application/ogg": ".ogg"}.get(ctype.split(";")[0].strip())
                    if ext:
                        _cand = unique_path(dest.with_suffix(ext))
                        _cand_part = _cand.with_name(_cand.name + ".part")
                        if _lock_part(_cand_part):
                            dest, part = _cand, _cand_part
                            if part.is_symlink():
                                part.unlink(missing_ok=True)
                _check_direct_disk(out, total, resume_from)
                if not resume_from and os.path.lexists(part):
                    # 메타를 새 검증자로 덮기 전에 옛 part를 먼저 비운다.
                    # 사이에서 죽으면 옛 내용+새 메타로 하이브리드가 된다 (62회차).
                    # 하드링크면 링크를 끊어 다른 파일을 덮지 않는다.
                    try:
                        if part.stat().st_nlink > 1:
                            part.unlink()
                        else:
                            with open(part, "wb"):
                                pass
                    except OSError:
                        pass
                elif resume_from and os.path.lexists(part):
                    with contextlib.suppress(OSError):
                        if part.stat().st_nlink > 1:  # 이어쓰기가 링크된 원본을 바꾸지 않게 복사 분리
                            import secrets as _sec
                            _tmp = part.with_name(part.name + f".copytmp{_sec.token_hex(6)}")
                            _fd = os.open(_tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                            with open(part, "rb") as _src, os.fdopen(_fd, "wb") as _dst:
                                shutil.copyfileobj(_src, _dst, 1024 * 1024)  # 전체 메모리 적재 금지
                            part.unlink(); _tmp.replace(part)
                meta_path = part.with_name(part.name + ".meta")
                with contextlib.suppress(Exception):
                    # 임시 파일+rename: 하드링크/심볼릭/FIFO 메타를 따라가
                    # 다른 파일을 덮지 않는다 (66회차 A)
                    import hashlib as _hl
                    import secrets as _sec2
                    _mtmp = meta_path.with_name(meta_path.name + f".tmp{_sec2.token_hex(6)}")
                    _mfd = os.open(_mtmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(_mfd, "w", encoding="utf-8") as _mf:
                        _mf.write(
                            json.dumps({"url_hash": _hl.sha256(u.encode()).hexdigest(), "total": total,
                                        "etag": _validator_value(r.headers.get("ETag")) or (_read_part_meta(part) or {}).get("etag"),
                                        "last_modified": _validator_value(r.headers.get("Last-Modified")) or (_read_part_meta(part) or {}).get("last_modified")}))
                    os.replace(_mtmp, meta_path)
                if not resume_from and ctype.startswith(("text/", "application/json")):
                    _prefix = reader.read(4096)
                    if not _media_signature_ext(_prefix):
                        _discard_part(part)
                        raise ValueError("영상 파일이 아닌 응답입니다")
                    reader = _PrefixReader(_prefix, reader)
                try:
                    written = _stream_direct(reader, part, resume_from, out, cancel_flag, total, progress_hook, rate_bps=rate_bps,
                                             seg_cap=None if _encoded else _segment_cap(r, resume_from))
                except EOFError:
                    raise ValueError("다운로드가 중간에 끊겼습니다. 다시 시도하면 이어받습니다.") from None
                except Exception as _se:
                    if _se.__class__.__name__ in ("BadGzipFile", "error") and _encoded:
                        raise ValueError("압축 응답이 손상돼 중단했습니다. 다시 시도하세요.") from None
                    raise
            # 부분 구간 연속: 총량 미상(*)이면 다음 구간 요청으로 끝을 확인한다.
            _need_more = (total is not None and written < total) or _unknown_total_segment
            if _need_more:
                if written <= _seg_start and segment > 0:
                    # Range를 무시하고 같은 앞부분만 반복하는 서버: 무한 구간 루프 방지 (62회차)
                    raise ValueError(f"다운로드가 중간에 끊겼습니다 ({written}/{total}바이트). 다시 시도하면 이어받습니다.")
                if written <= resume_from:
                    raise ValueError(f"다운로드가 중간에 끊겼습니다 ({written}바이트). 다시 시도하면 이어받습니다.")
                if cancel_flag and cancel_flag():
                    raise Cancelled()
                segment += 1
                if segment > 100000:
                    raise ValueError("서버가 너무 작은 구간으로 나눠 보내 중단했습니다. 다시 시도하세요.")
                # 구간 루프 누적 속도 하한: 1바이트 구간 서버가 요청 10만 회로
                # 몇 시간 점유하지 않게 한다. .part는 남아 재개된다 (68회차 A)
                _elapsed = time.monotonic() - _loop_t0
                _gained = written - _loop_bytes0
                _min_bps = min(1024, rate_bps // 2) if rate_bps else 1024
                if _min_bps > 0 and _elapsed >= 30 and _gained < _min_bps * _elapsed:
                    raise ValueError("서버 응답이 너무 느려 중단했습니다. 다시 시도하면 이어받습니다.")
                if segment >= 1000 and _gained < segment * 256:
                    raise ValueError("서버가 너무 작은 구간으로 나눠 보내 중단했습니다. 다시 시도하면 이어받습니다.")
                resume_from = written
                trusted = True
                continue
            return _finish_direct(part, dest, written, total, on_status)

def free_space(path):
    p = Path(path)
    for cand in [p, *p.parents]:  # 아직 없는 폴더면 부모 기준으로 검사 (첫 실행 무력화 방지)
        try:
            if cand.exists():
                return shutil.disk_usage(cand).free
        except Exception:
            continue
    return None

def check_disk(path, need_bytes=None):
    p = Path(_clean_str(path))
    if p.exists() and not p.is_dir():
        return False, f"저장 위치가 폴더가 아닙니다: {path} (파일입니다). 다른 폴더를 선택하세요."
    if p.is_dir() and not os.access(p, os.W_OK | os.X_OK):
        # out_dir 자체가 읽기 전용이면 부모가 쓰기 가능해도 저장할 수 없다 (69회차)
        return False, f"저장 폴더에 쓸 수 없습니다: {path}. 다른 폴더를 선택하세요."
    for anc in p.parents:  # 상위 경로가 파일이면 폴더를 만들 수 없음
        if anc.exists():
            if not anc.is_dir():
                return False, f"저장 폴더를 만들 수 없습니다: {anc} 가 파일입니다. 다른 폴더를 선택하세요."
            if not os.access(anc, os.W_OK):
                return False, f"저장 폴더에 쓸 수 없습니다: {anc}. 다른 폴더를 선택하세요."
            break
    free = free_space(path)
    if free is None:
        return True, ""
    if free < 50 * 1024 * 1024:  # 작은 파일까지 막지 않도록 최소 기준만
        return False, f"저장 폴더 여유 공간이 {human_size(free)}뿐입니다. 공간을 확보한 뒤 다시 시도하세요."
    if need_bytes and free < need_bytes * 1.1:
        return False, f"공간 부족: 필요 약 {human_size(need_bytes)}, 여유 {human_size(free)}"
    return True, ""

_WINDOWS_RESERVED = {"CON","PRN","AUX","NUL"} | {f"COM{i}" for i in range(1,10)} | {f"LPT{i}" for i in range(1,10)}
def safe_filename(name: str, max_len: int = 100) -> str:
    name = unicodedata.normalize("NFC", _clean_str(name))
    name = re.sub(r"[\u202a-\u202e\u2066-\u2069\ufeff]", "", name)  # bidi 위장 제거
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]', "_", name).strip()
    if re.fullmatch(r"\.+[A-Za-z0-9]{1,10}", name):
        name = "video." + name.lstrip(".")  # ".mp4"/"..mp4" -> "video.mp4"
    name = name.strip(" .") if not name.startswith("video.") else name
    stem, dot, ext = name.rpartition(".")
    if dot and stem and len(ext) <= 10 and ext.isalnum():
        pass
    else:
        stem, ext = name, ""
    if not stem.strip(" ."):
        stem = "video"
    _first = stem.split(".")[0].strip().upper()  # AUX.tar.mp4도 윈도우 예약명
    if _first in _WINDOWS_RESERVED or _first in ("CONIN$","CONOUT$") or re.fullmatch(r"(?i)(COM|LPT)[\u00b9\u00b2\u00b3]", _first):
        stem = "_" + stem
    budget = max_len - (len(ext) + 1 if ext else 0)
    stem = stem[:max(1, budget)].rstrip(" .") or "video"
    while len((stem + ("." + ext if ext else "")).encode("utf-8")) > 200:
        stem = stem[:-1]
        if not stem:
            stem = "video"; break
    stem = stem.rstrip("\u200d\ufe0f")  # ZWJ/변이선택자가 끝에 홀로 남으면 표시가 깨짐
    while stem and unicodedata.combining(stem[-1]):
        stem = stem[:-1]
    stem = stem.rstrip(" .")  # 바이트 자름 뒤 노출되는 끝 점/공백 (윈도우가 임의로 떼어 이름이 어긋남)
    if not stem.strip(" ."):
        stem = "video"  # ZWJ/결합문자만 있던 이름이 빈 문자열이 되는 것 방지
    return stem + ("." + ext if ext else "")


_SENSITIVE_PARAMS = {"token","access_token","refresh_token","id_token","auth","authorization",
    "accesstoken","authtoken","sessiontoken","sessionid","session_id",
    "signature","sig","key","api_key","apikey","password","passwd","secret","session",
    "cookie","x-amz-signature","x-amz-credential","x-amz-security-token",
    "x-goog-signature","x-goog-credential","policy","key-pair-id","authkey","hdnts","hdnea",
    "sid","refreshtoken","phpsessid","jsessionid","connect.sid","_session","jwt","hdntl","hmac",
    "h","hash","md5","secure","expires","exp","e","st","oh","oe","_nc_ohc","_nc_ht"}
def _is_sensitive_param(key) -> bool:
    k = str(key).lower()
    return k in _SENSITIVE_PARAMS or any(w in k for w in
           ("token", "secret", "password", "passwd", "session", "signature", "credential"))

def redact_url(url: str) -> str:
    """URL 속 아이디/비밀번호와 서명·토큰 쿼리/프래그먼트를 가림 (기록·로그·화면 표시용)"""
    url = str(url).encode("utf-8", "replace").decode("utf-8", "replace")
    try:
        p = urlparse(url)
        netloc = p.netloc
        if p.username or p.password:
            host = p.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            netloc = "***@" + host + (f":{p.port}" if p.port else "")
        def mask_pairs(qs):
            out = []
            for pair in re.split(r"([&;])", qs):
                if pair in ("&", ";") or not pair:
                    out.append(pair); continue
                k, eq, _v = pair.partition("=")
                out.append(f"{k}=***" if eq and _is_sensitive_param(unquote(k)) else pair)
            return "".join(out)
        query = mask_pairs(p.query) if p.query else p.query
        path = re.sub(r"(?i)(/(?:token|secret|session|auth|signature|sig)/)[^/]+", r"\1***", p.path)
        path = re.sub(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}", "***", path)
        fragment = mask_pairs(p.fragment) if "=" in p.fragment else (
            "***" if any(w in p.fragment.lower() for w in
                         ("token", "secret", "session", "auth", "password")) else p.fragment)
        return p._replace(netloc=netloc, path=path, query=query, fragment=fragment).geturl()
    except Exception:
        return _URL_RE.sub("***", str(url))

def mask_secrets(text) -> str:
    """임의 텍스트(오류 메시지·로그) 속 URL 자격증명/토큰/쿠키를 가림"""
    s = str(text)
    s = _URL_RE.sub(lambda m: redact_url(m.group(0)), s)
    s = re.sub(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}", "***", s)
    s = re.sub(r"(?i)\b(authorization\s*:\s*bearer|bearer)\s+[A-Za-z0-9._~+/=-]+",
               r"\1 ***", s)
    s = re.sub(r"(?i)\b((?:proxy-)?authorization\s*:\s*basic)\s+\S+", r"\1 ***", s)
    s = re.sub(r"(?i)\b(cookie|set-cookie)\s*:\s*[^\r\n]+", r"\1: ***", s)
    s = re.sub(r"(?i)(['\"]?(?:cookie|cookies)['\"]?\s*[:=]\s*['\"])[^'\"]*(['\"])", r"\1***\2", s)
    s = re.sub(r'(?i)("(?:password|passwd|secret|api[_-]?key|access[_-]?token|token|auth|session[_-]?id|sessionid|session|client[_-]?secret)"\s*:\s*")[^"]*(")',
               r"\1***\2", s)
    s = re.sub(r"(?i)\bwww\.[^\s<>]+", lambda m: redact_url("https://" + m.group(0))[8:], s)
    s = re.sub(r"(?i)\b(hmac|exp|hdntl)=[^\s/~&]+", r"\1=***", s)
    return re.sub(r"(?i)\b(password|passwd|client[_-]?secret|secret|api[_-]?key|access[_-]?token|auth[_-]?token|session[_-]?token|session[_-]?id|sessionid|session|token|auth)\s*[:=]\s*[^\s,;]+",
                  r"\1=***", s)

def _scrub_history_item(it):
    """기존 기록의 레거시 비밀/서로게이트를 정리 (새 기록 추가 시 함께 스크럽)."""
    return {"time": _clean_str(it.get("time", ""))[:40],
            "title": mask_secrets(_clean_str(it.get("title", "")))[:300],
            "url": redact_url(_clean_str(it.get("url", "")))[:2000],
            "ok": bool(it.get("ok"))}

HISTORY_FILE = APP_DIR / "history.json"
_HISTORY_LOCK = threading.Lock()
_HISTORY_SCRUBBED = {"hash": None}  # 이미 스크럽한 내용 해시 (매 추가마다 200개 재스크럽 방지)

def _history_content_hash(items):
    import hashlib as _hl
    try:
        return _hl.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False,
                                     default=str).encode()).hexdigest()
    except Exception:
        return None
def add_history(title, url, ok) -> bool:
    """기록 추가. 성공하면 True (락 경합으로 버려지면 False)."""
    with _HISTORY_LOCK, _file_lock("history.lock", timeout=6.0) as locked:
        if not locked:
            log("기록 저장 실패: 다른 프로그램이 기록을 쓰고 있습니다.", level="WARN")
            return False  # 무락으로 쓰면 다른 프로세스 기록을 덮을 수 있다
        try:
            _ensure_app_dir()
            items, state = _read_history_file()
            for _ in range(8):  # 윈도우: 방금 교체된 파일을 백신이 잠깐 잡고 있으면 읽기가 막힌다 → 잠깐 뒤 다시
                if state != "transient":
                    break
                time.sleep(0.1)
                items, state = _read_history_file()
            if state == "transient":
                return False  # 일시 잠금: 기존 기록을 덮지 않고 이번 항목만 포기
            if state == "corrupt":
                _quarantine(HISTORY_FILE, "history")  # 손상 기록을 흔적 없이 덮지 않음
                items = []
            dict_items = [it for it in items if isinstance(it, dict)]
            if _history_content_hash(dict_items) != _HISTORY_SCRUBBED["hash"]:
                dict_items = [_scrub_history_item(it) for it in dict_items]
            items = dict_items
            items.append({"time": datetime.now().astimezone().isoformat(timespec="seconds"),
                          "title": mask_secrets(_clean_str(title))[:300], "url": redact_url(url)[:2000], "ok": bool(ok)})
            items = items[-200:]
            _atomic_write_json(HISTORY_FILE, items, compact=True)
            _HISTORY_SCRUBBED["hash"] = _history_content_hash(items)
            return True
        except Exception:
            return False


def _read_history_file():
    """(항목, 상태 ok/corrupt/transient). 일시 오류를 손상으로 오인해
    기록 전체를 격리·유실시키지 않기 위해 구분한다."""
    try:
        _hst = HISTORY_FILE.stat()
        if not __import__("stat").S_ISREG(_hst.st_mode):
            return [], "transient"  # FIFO에서 무한 대기 방지
        if _hst.st_size > 5 * 1024 * 1024:
            return [], "corrupt"
        items = _loads_loose(HISTORY_FILE.read_bytes())
        return (items, "ok") if isinstance(items, list) else ([], "corrupt")
    except FileNotFoundError:
        return [], "ok"
    except OSError:
        return [], "transient"
    except Exception:
        return [], "corrupt"

_HISTORY_CACHE = {"mtime": None, "size": None, "ctime": None, "ino": None, "items": []}
def load_history() -> list:
    # 기록 창 키 입력마다 파일 전체를 다시 읽고 락을 기다리면 입력이 멈춘다.
    # mtime/크기가 같으면 캐시를 쓰고, 락은 짧게만 기다린다.
    def _stat_key():
        st = HISTORY_FILE.stat()
        return (st.st_mtime_ns, st.st_size, st.st_ctime_ns, st.st_ino)
    try:
        key = _stat_key()
        if (_HISTORY_CACHE["mtime"], _HISTORY_CACHE["size"],
                _HISTORY_CACHE.get("ctime"), _HISTORY_CACHE.get("ino")) == key:
            return list(_HISTORY_CACHE["items"])
    except Exception:
        key = None
    with _file_lock("history.lock", timeout=0.3):
        items, _state = _read_history_file()
    if _state == "transient":
        return items  # 일시 실패를 빈 목록으로 캐시하지 않음
    # 읽기와 stat 사이에 파일이 교체되면 옛 내용이 새 키로 캐시된다.
    # 읽기 전후 키가 같을 때만 캐시한다 (50회차 재현).
    try:
        key_after = _stat_key()
    except Exception:
        key_after = None
    if key is not None and key_after == key:
        _HISTORY_CACHE.update(mtime=key[0], size=key[1], ctime=key[2], ino=key[3],
                              items=list(items))
    else:
        _HISTORY_CACHE.update(mtime=None, size=None, ctime=None, ino=None, items=list(items))
    return items

def search_history(keyword: str = "") -> list:
    # 손상/수동 편집된 기록에 dict 아닌 항목이 섞여도 표시 쪽이 죽지 않게 거른다
    items = []
    for i in load_history():
        if isinstance(i, dict):
            j = dict(i)
            for k in ("title", "url", "time"):
                j[k] = j[k] if isinstance(j.get(k), str) else ("" if j.get(k) is None else str(j[k]))
            j["ok"] = j.get("ok") is True
            items.append(j)
    import unicodedata
    words = unicodedata.normalize("NFC", keyword or "").strip().lower().split()
    if words:
        def _hay(i):
            return unicodedata.normalize("NFC", " ".join(
                str(i.get(k, "")) for k in ("title", "url", "time"))).lower()
        items = [i for i in items if all(w in _hay(i) for w in words)]
    return list(reversed(items))[:500]  # 수동 편집된 거대 기록으로 창이 멈추지 않게

def delete_history(keyword: str = None):
    """기록 삭제. keyword 없으면 전체, 있으면 검색과 같은 기준으로 일치 항목만.
    반환: 삭제 개수, 락/일시 오류면 None. 손상 파일은 격리 후 빈 기록으로."""
    with _HISTORY_LOCK, _file_lock("history.lock", timeout=2.0) as locked:
        if not locked:
            return None
        try:
            _ensure_app_dir()
            items, state = _read_history_file()
            if state == "transient":
                return None
            if state == "corrupt":
                _quarantine(HISTORY_FILE, "history"); items = []
            dict_items = [it for it in items if isinstance(it, dict)]
            if keyword:
                import unicodedata
                words = unicodedata.normalize("NFC", keyword).strip().lower().split()
                def _match(i):
                    hay = unicodedata.normalize("NFC", " ".join(
                        str(i.get(k, "")) for k in ("title", "url", "time"))).lower()
                    return all(w in hay for w in words)
                kept = [i for i in dict_items if not _match(i)]
            else:
                kept = []
            removed = len(dict_items) - len(kept)
            # 남은 항목도 스크럽해 레거시 토큰이 영구히 남지 않게 (72회차 A7)
            kept = [_scrub_history_item(i) for i in kept]
            _atomic_write_json(HISTORY_FILE, kept, compact=True)
            _HISTORY_SCRUBBED["hash"] = _history_content_hash(kept)
            _HISTORY_CACHE.update(mtime=None, size=None, ctime=None, ino=None, items=list(kept))
            return removed
        except Exception:
            return None

def _quality_table(info):
    """정보 확인 결과의 화질별 예상 용량. 화질 선택(최고화질/1080p/...)이 실제로 고를
    영상 높이와 대략 크기(영상+소리)를 계산한다. 크기 정보가 없으면 비트레이트×길이로 추정.
    반환: {"rows": [{"label", "height", "size"}], "max_height", "audio_size"} 또는 None."""
    fmts = [f for f in (info.get("formats") or []) if isinstance(f, dict)]
    if not fmts:
        return None
    try:
        dur = float(info.get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    def _size(f):
        if not f:
            return None
        for k in ("filesize", "filesize_approx"):
            v = f.get(k)
            if isinstance(v, (int, float)) and math.isfinite(v) and v > 0:
                return float(v)
        tbr = f.get("tbr") or ((f.get("vbr") or 0) + (f.get("abr") or 0))
        if isinstance(tbr, (int, float)) and tbr > 0 and dur > 0:
            return tbr * 1000 / 8 * dur
        return None
    vids = [f for f in fmts if f.get("vcodec") not in (None, "none")
            and isinstance(f.get("height"), int) and f["height"] > 0]
    auds = [f for f in fmts if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")]
    best_a = max(auds, key=lambda f: (f.get("abr") or f.get("tbr") or 0), default=None)
    a_size = _size(best_a) or 0
    if not vids:
        return {"rows": [], "max_height": None, "audio_size": a_size or None}
    rows = []
    for label in QUALITIES:
        cap = _QUALITY_CAP.get(label, 10 ** 6)
        cand = [f for f in vids if f["height"] <= cap]
        if not cand:
            continue
        top = max(f["height"] for f in cand)
        best = max((f for f in cand if f["height"] == top), key=lambda f: (f.get("tbr") or 0))
        vs = _size(best)
        progressive = best.get("acodec") not in (None, "none")
        rows.append({"label": label, "height": top,
                     "size": (vs + (0 if progressive else a_size)) if vs else None})
    return {"rows": rows, "max_height": max(f["height"] for f in vids), "audio_size": a_size or None}

def fetch_metadata(url, settings):
    """다운로드 전 제목/길이/썸네일 확인. 실패하면 (None, 안내).
    쿠키 오류 시 쿠키 없이 재시도 (다운로드 경로와 동일하게)."""
    try:
        import yt_dlp
    except Exception:
        return None, "yt-dlp가 설치돼 있지 않습니다. '로더실행.bat'으로 실행하면 자동 설치됩니다."
    settings = validate_settings(settings)
    chosen = settings.get("cookies", "chrome")
    first = chosen if chosen and chosen != "none" else ("file" if settings.get("cookie_file") else None)
    attempts = [(first, False)]
    last_err = None
    for cookies, relaxed in attempts:
        try:
            opts = build_opts(settings, cookies_override=cookies, create_dir=False)
        except Exception as e:
            return None, translate_error(e)
        # 순수 재생목록 URL도 전체 열거하지 않게 상한 (정보 확인은 가볍게)
        collector = _CollectLogger()
        opts["logger"] = collector
        opts.update({"simulate": True, "quiet": True,
                     "noplaylist": not settings.get("playlist"),
                     "ignoreerrors": True,
                     "playlistend": int(settings.get("playlist_limit") or 100)})
        if relaxed:
            opts["format"] = "best"; opts.pop("format_sort", None)
        try:
            with _explicit_proxy_env(settings):
                with _new_ydl(yt_dlp, opts) as ydl:
                    info = ydl.extract_info(url, download=False)
            rate_msgs = list(collector.rate_messages)
            if not info:
                collected = _collector_error(collector)
                if collected:
                    nxt = _next_cookie_attempt(cookies, chosen, collected)
                    if nxt != "__stop__" and len(attempts) < 3 and (nxt, relaxed) not in attempts:
                        attempts.append((nxt, relaxed)); continue
                    if error_category(collected) == "format" and not relaxed and len(attempts) < 3:
                        attempts.append((cookies, True)); continue
                    return None, translate_error(collected)
                if rate_msgs:
                    return None, "사이트가 요청이 너무 많다고 막았습니다(429). 잠시 기다렸다 다시 시도하세요."
                return None, "영상 정보를 가져오지 못했습니다. 주소와 로그인 상태를 확인하세요."
            entries = info.get("entries")
            if entries is not None and not isinstance(entries, (list, tuple, str, bytes, dict)):
                try:
                    entries = list(entries)  # 제너레이터 entries도 개수 표시
                except TypeError:
                    entries = None
            elif isinstance(entries, tuple):
                entries = list(entries)
            elif isinstance(entries, (str, bytes, dict)):
                entries = None  # 타입 이상을 개수로 오계산 금지
            def _sub_entries(e):
                # 중첩 제너레이터도 한 번만 물질화 (66회차 A)
                if not isinstance(e, dict):
                    return None
                sub = e.get("entries")
                if isinstance(sub, (list, tuple)):
                    return list(sub)
                if sub is not None and not isinstance(sub, (str, bytes, dict)):
                    try:
                        e["entries"] = list(sub)
                        return e["entries"]
                    except TypeError:
                        return None
                return None
            def _leaves(nodes):
                out = []
                for e in nodes or []:
                    sub = _sub_entries(e)
                    if sub is not None:
                        out.extend(_leaves(sub))
                    elif e:
                        out.append(e)
                return out
            valid = _leaves(entries) if isinstance(entries, list) else None
            def _leaf_total(nodes):
                n = 0
                for e in nodes or []:
                    sub = _sub_entries(e)
                    n += _leaf_total(sub) if sub is not None else 1
                return n
            _failed_entries = (_leaf_total(entries) - len(valid)) if valid is not None else 0
            def _num(v):
                try:
                    f = float(v)
                    return f if math.isfinite(f) and f >= 0 else None
                except (TypeError, ValueError):
                    return None
            _req_size = None
            _rf = info.get("requested_formats")
            if isinstance(_rf, (list, tuple)) and _rf:
                _sizes = [_num(f.get("filesize_approx")) or _num(f.get("filesize"))
                          for f in _rf if isinstance(f, dict)]
                if _sizes and all(v is not None for v in _sizes):
                    _req_size = sum(_sizes)
            if isinstance(entries, list) and not valid:
                collected = _collector_error(collector)
                if collected:
                    nxt = _next_cookie_attempt(cookies, chosen, collected)
                    if nxt != "__stop__" and len(attempts) < 3 and (nxt, relaxed) not in attempts:
                        attempts.append((nxt, relaxed)); continue
                    if error_category(collected) == "format" and not relaxed and len(attempts) < 3:
                        attempts.append((cookies, True)); continue
                    return None, translate_error(collected)
                if rate_msgs:
                    return None, "사이트가 요청이 너무 많다고 막았습니다(429). 잠시 기다렸다 다시 시도하세요."
                return None, "재생목록에 받을 영상이 없습니다. 주소와 로그인 상태를 확인하세요."
            def _txt(v):
                return v if isinstance(v, str) and v else None
            _pc = info.get("playlist_count")
            _qt = None
            if not isinstance(entries, list):
                with contextlib.suppress(Exception):
                    _qt = _quality_table(info)
            return {"title": _txt(info.get("title")), "duration": _num(info.get("duration")),
                    "qualities": _qt,
                    "thumbnail": _txt(info.get("thumbnail")), "uploader": _txt(info.get("uploader")),
                    "is_live": info.get("is_live") is True or info.get("live_status") == "is_live",
                    "filesize_approx": _req_size or _num(info.get("filesize_approx")) or _num(info.get("filesize")),
                    "playlist_failed": _failed_entries,
                    "playlist_count": (int(_pc) if type(_pc) is int and _pc >= 0 else len(valid)) if valid is not None else None,
                    "rate_limited": bool(rate_msgs),
                    "retry_after": parse_retry_after(rate_msgs[0]) if rate_msgs else None}, ""
        except Exception as e:
            last_err = RuntimeError(_PROXY_DEAD_MSG) if settings.get("proxy") and _is_proxy_connect_error(e) else e
            if error_category(e) == "format" and not relaxed and len(attempts) < 3:
                attempts.append((cookies, True))
            else:
                nxt = _next_cookie_attempt(cookies, chosen, e)
                if nxt != "__stop__" and len(attempts) < 3 and (nxt, relaxed) not in attempts:
                    attempts.append((nxt, relaxed))
    return None, translate_error(last_err)

def _image_size(data):
    """PNG/GIF/JPEG/WebP 헤더에서 치수만 읽는다. 모르면 None."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
            return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
        if data[:3] == b"\xff\xd8\xff":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1; continue
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    i += 2; continue
                seg = int.from_bytes(data[i + 2:i + 4], "big")
                if seg < 2:
                    return None
                i += 2 + seg
            return None
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
            kind = data[12:16]
            if kind == b"VP8X":
                return (int.from_bytes(data[24:27], "little") + 1,
                        int.from_bytes(data[27:30], "little") + 1)
            if kind == b"VP8L" and len(data) >= 25:
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if kind == b"VP8 " and len(data) >= 30:
                return (int.from_bytes(data[26:28], "little") & 0x3FFF,
                        int.from_bytes(data[28:30], "little") & 0x3FFF)
    except Exception:
        return None
    return None

def _scan_entry_url(e):
    """yt-dlp flat 항목에서 받을 수 있는 http(s) 주소를 고른다. 없으면 None."""
    if not isinstance(e, dict):
        return None
    _ext = str(e.get("extractor_key") or e.get("extractor") or e.get("ie_key") or "").lower()
    # flat 항목(_type=url)과 generic/html5가 찾은 항목은 url이 실제 영상 주소이고,
    # webpage_url은 원래 페이지라 그것을 넣으면 페이지 전체를 다시 받는다.
    _order = (("url", "webpage_url", "original_url")
              if e.get("_type") in ("url", "url_transparent") or _ext in ("generic", "html5", "html5mediaembed")
              else ("webpage_url", "url", "original_url"))
    for k in _order:
        v = e.get(k)
        if isinstance(v, str) and v.startswith(("http://", "https://")) and len(v) <= 4096:
            return v
    vid, ie = e.get("id"), str(e.get("ie_key") or e.get("extractor_key") or "")
    if isinstance(vid, str) and re.fullmatch(r"[\w-]{11}", vid) and ie.lower().startswith("youtube"):
        return f"https://www.youtube.com/watch?v={vid}"
    return None

_IFRAME_RE = re.compile(r"""<iframe[^>]+?(?:data-src|src)\s*=\s*["']([^"']+)["']""", re.I)
def _scan_page_html(url, settings, cancel_flag=None, limit=200, refs=None, _trusted=None, _depth=0):
    """페이지 HTML에서 직접 미디어 후보를 찾는다 (폴백과 같은 네트워크 규칙).
    반환 (주소 목록, 오류 안내). 주소 자체가 미디어면 [url].
    refs에 {미디어 주소: 그 주소를 실은 페이지}를 채운다(Referer용).
    영상이 안 보이면 포함된 플레이어 iframe을 한 단계만 따라간다."""
    _user_host = _trusted if _trusted is not None else _origin_of(url)
    if re.search(r"\.(?:mp4|webm|mov|mkv|m4v|mp3|m4a|m3u8|mpd|ts|avi)$", urlparse(url).path, re.I):
        return [url], ""
    headers = dict(UA); headers["Accept-Encoding"] = "identity"
    cookie = _fallback_cookie_header(url, settings)
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, headers=headers)
    try:
        resp = _urlopen(req, timeout=30, proxy=settings.get("proxy", ""), trusted_host=_user_host,
                        cookie_provider=lambda _x: _fallback_cookie_header(_x, settings),
                        cancel_flag=cancel_flag)
    except Exception as e:
        if "차단된 주소" in str(e):
            return [], "차단된 주소입니다."
        return [], translate_error(e)
    with resp as r:
        final = r.geturl()
        if is_blocked_media_url(final) and not _trusted_origin(final, _user_host):
            return [], "차단된 주소입니다."
        ctype = ((getattr(r, "headers", {}) or {}).get("Content-Type") or "").lower().split(";")[0].strip()
        if ctype.startswith(("video/", "audio/")) or "mpegurl" in ctype or ctype == "application/dash+xml":
            return [url], ""
        chunks, got, deadline = [], 0, time.monotonic() + 60
        while got < 5 * 1024 * 1024:
            if cancel_flag and cancel_flag():
                raise Cancelled()
            if time.monotonic() > deadline:
                return [], "페이지 응답이 너무 느려 중단했습니다."
            _read1 = getattr(r, "read1", None)
            c = _read1(min(65536, 5 * 1024 * 1024 - got)) if _read1 else r.read(min(65536, 5 * 1024 * 1024 - got))
            if not c:
                break
            chunks.append(c); got += len(c)
        raw = b"".join(chunks)
        try:
            raw = _decompress_bytes(raw, (getattr(r, "headers", {}) or {}).get("Content-Encoding") or "", 5 * 1024 * 1024)
        except Exception:
            return [], "페이지 응답 압축을 풀 수 없습니다."
        if _media_signature_ext(raw[:4096]) or raw.lstrip()[:7] == b"#EXTM3U":
            return [url], ""
        html = _decode_page(raw, (getattr(r, "headers", {}) or {}).get("Content-Type") or "")
    found = [u for u in parse_page_media(html, final, limit=limit, allow_host=_user_host) if u != url]
    if refs is not None:
        for u in found:
            refs.setdefault(u, final)
    if _depth == 0 and len(found) < limit:
        # 영상 플레이어를 iframe으로 따로 싣는 사이트: 그 iframe 페이지도 한 번 본다
        frames = []
        for m in _IFRAME_RE.finditer(html[:2_000_000]):
            try:
                fu = urljoin(final, m.group(1).replace("&amp;", "&").strip())
            except ValueError:
                continue
            if not fu.startswith(("http://", "https://")) or YT_RE.search(fu):
                continue  # 유튜브 임베드는 parse_page_media가 이미 주소로 바꿨다
            if is_blocked_media_url(fu) and not _trusted_origin(fu, _user_host):
                continue  # 페이지가 심은 내부망 iframe은 열지 않는다
            if fu not in frames:
                frames.append(fu)
        for fu in frames[:5]:
            if cancel_flag and cancel_flag():
                raise Cancelled()
            try:
                sub, _e = _scan_page_html(fu, settings, cancel_flag, limit - len(found), refs=refs,
                                          _trusted=_user_host, _depth=1)
            except Cancelled:
                raise
            except Exception:
                continue
            for u in sub:
                if u not in found and u != url:
                    found.append(u)
                    if refs is not None:
                        refs.setdefault(u, fu)
    return found, ""

def _scan_basic(url, settings, cancel_flag=None, limit=200):
    """사이트·게시글·채널·재생목록 주소에서 받을 수 있는 영상 후보를 찾는다.

    1단계 yt-dlp 추출기(채널/재생목록은 펼치지 않고 목록만, extract_flat),
    2단계 추출기가 아무것도 못 찾으면 페이지 HTML 직접 탐색.
    반환: (items, note). items = [{"url", "title", "duration", "thumbnail",
    "source": "추출기"|"페이지", "is_live"}], note = 사람용 안내(실패 이유 등).
    네트워크 규칙(프록시·쿠키·내부망 차단)은 다운로드 경로와 같다."""
    settings = validate_settings(settings)
    limit = max(1, min(int(limit or 200), 1000))
    items, seen, notes = [], set(), []
    rate_limited, retry_after = False, None
    def _num(v):
        try:
            f = float(v)
            return f if math.isfinite(f) and f >= 0 else None
        except (TypeError, ValueError):
            return None
    _page_origin = _origin_of(url)
    def _add(u, title=None, duration=None, thumb=None, source="추출기", is_live=False, referer=None, size=None):
        if not u or len(items) >= limit:
            return
        # 페이지가 심은 내부망 주소는 목록에 넣지 않는다. 넣으면 사용자가 직접 넣은
        # 주소로 취급돼 폴백의 내부망 차단을 우회한다 (페이지 주소와 같은 origin은 허용).
        if is_blocked_media_url(u) and not _trusted_origin(u, _page_origin):
            return
        k = canonical_url_key(u)
        if k in seen:
            return
        seen.add(k)
        items.append({"url": u, "title": sanitize_text(title)[:300] if isinstance(title, str) and title else None,
                      "duration": _num(duration),
                      "thumbnail": thumb if isinstance(thumb, str) and thumb.startswith(("http://", "https://")) else None,
                      "source": source, "is_live": bool(is_live),
                      "referer": referer if isinstance(referer, str) and referer.startswith(("http://", "https://")) else None,
                      "size": size if isinstance(size, int) and size > 0 else None})
    def _walk(nodes, depth=0):
        for e in nodes or []:
            if cancel_flag and cancel_flag():
                raise Cancelled()
            if len(items) >= limit or not isinstance(e, dict):
                continue
            sub = e.get("entries")
            if sub is not None and not isinstance(sub, (str, bytes, dict)) and depth < 3:
                try:
                    _walk(list(sub), depth + 1)
                except TypeError:
                    pass
                continue
            _thumb = e.get("thumbnail")
            if not _thumb and isinstance(e.get("thumbnails"), list) and e["thumbnails"]:
                _t = e["thumbnails"][-1]
                _thumb = _t.get("url") if isinstance(_t, dict) else None
            _add(_scan_entry_url(e), e.get("title"), e.get("duration"), _thumb,
                 is_live=e.get("live_status") == "is_live" or e.get("is_live") is True)
    extractor_err = None
    generic_page = False
    try:
        import yt_dlp
    except Exception:
        yt_dlp = None
        notes.append("yt-dlp가 없어 페이지 직접 탐색만 했습니다.")
    if yt_dlp is not None:
        chosen = settings.get("cookies", "chrome")
        first = chosen if chosen and chosen != "none" else ("file" if settings.get("cookie_file") else None)
        attempts = [first]
        for cookies in attempts:
            if cancel_flag and cancel_flag():
                raise Cancelled()
            try:
                opts = build_opts(settings, cookies_override=cookies, create_dir=False)
            except Exception as e:
                return [], translate_error(e), True
            collector = _CollectLogger()
            opts["logger"] = collector
            opts.pop("match_filter", None)  # 목록 찾기는 거르지 않는다 (받을 때 다시 거른다)
            opts.update({"simulate": True, "skip_download": True, "quiet": True,
                         "extract_flat": "in_playlist", "noplaylist": False,
                         "ignoreerrors": True, "playlistend": limit})
            info, err = None, None
            try:
                with _explicit_proxy_env(settings):
                    with _new_ydl(yt_dlp, opts) as ydl:
                        info = ydl.extract_info(url, download=False)
            except Cancelled:
                raise
            except Exception as e:
                err = RuntimeError(_PROXY_DEAD_MSG) if settings.get("proxy") and _is_proxy_connect_error(e) else e
            if collector.rate_messages:
                rate_limited = True
                retry_after = parse_retry_after(collector.rate_messages[0])
            if info is None and err is None:
                err = _collector_error(collector)
            if info is None and err is not None:
                extractor_err = err
                nxt = _next_cookie_attempt(cookies, chosen, err)
                if nxt != "__stop__" and len(attempts) < 3 and nxt not in attempts:
                    attempts.append(nxt); continue
                break
            if isinstance(info, dict):
                entries = info.get("entries")
                if entries is not None and not isinstance(entries, (str, bytes, dict)):
                    try:
                        _walk(list(entries))
                    except TypeError:
                        pass
                else:
                    _ie = str(info.get("extractor_key") or info.get("extractor") or "").lower()
                    # generic이 페이지 자체를 영상이라고 돌려준 경우도 주소는 원래 페이지가 아니라
                    # 실제 영상 주소(url)를 쓴다. 다른 추출기는 webpage_url이 받기용 주소다.
                    _u = (info.get("url") if _ie == "generic" and isinstance(info.get("url"), str)
                          and info.get("url", "").startswith(("http://", "https://"))
                          else _scan_entry_url(info)) or url
                    _add(_u, info.get("title"), info.get("duration"), info.get("thumbnail"),
                         is_live=info.get("live_status") == "is_live" or info.get("is_live") is True)
                if str(info.get("extractor_key") or info.get("extractor") or "").lower() in (
                        "generic", "html5", "html5mediaembed"):
                    generic_page = True  # 일반 페이지: 추출기가 놓친 링크도 직접 탐색해 합친다
            break
    if rate_limited and not items:
        return [], "사이트가 요청이 너무 많다고 막았습니다(429). 잠시 기다렸다 다시 시도하세요.", True
    if items and generic_page and len(items) < limit:
        with contextlib.suppress(Exception):
            _refs = {}
            _more, _e = _scan_page_html(url, settings, cancel_flag, limit, refs=_refs)
            for u in _more:
                _add(u, Path(urlparse(u).path).name or u, source="페이지", referer=_refs.get(u, url))
    if not items:
        # 확정 거부(DRM·비공개·유료 등)는 페이지를 다시 두드리지 않는다 (41회차 결정과 동일)
        if extractor_err is not None and error_category(extractor_err) in _NO_FALLBACK_CATEGORIES:
            return [], translate_error(extractor_err), True
        _refs = {}
        try:
            found, page_err = _scan_page_html(url, settings, cancel_flag, limit, refs=_refs)
        except Cancelled:
            raise
        except Exception as e:
            found, page_err = [], translate_error(e)
        for u in found:
            _name = Path(urlparse(u).path).name or u
            _add(u, _name, source="페이지", referer=_refs.get(u, url))
        if not items:
            return [], (page_err or (translate_error(extractor_err) if extractor_err is not None
                                     else "이 페이지에서 받을 수 있는 영상을 찾지 못했습니다.")), False
    if rate_limited:
        notes.append("일부 항목은 요청 과다(429)로 확인하지 못했습니다.")
    if len(items) >= limit:
        notes.append(f"영상이 많아 처음 {limit}개까지만 보여 줍니다.")
    return items, " ".join(notes), False

def scan_page(url, settings, cancel_flag=None, limit=200, deep="auto", on_status=None):
    """사이트·게시글·채널·재생목록 주소에서 받을 수 있는 영상 후보를 찾는다.

    1단계 yt-dlp 추출기(채널/재생목록 목록만), 2단계 페이지 HTML 직접 탐색
    (스크립트 속·base64로 숨긴 주소, 포함된 플레이어 iframe 한 단계),
    3단계 브라우저로 페이지를 열어 실제 재생 요청을 지켜보는 깊게 찾기(sniff).
    deep="auto"면 1·2단계가 아무것도 못 찾았을 때만 3단계, True면 항상, False면 안 함.
    확정 거부(DRM·비공개·유료·429 등)면 3단계도 하지 않는다.
    반환: (items, note). items = [{"url", "title", "duration", "thumbnail", "source",
    "is_live", "referer", "size"}]. 네트워크 규칙은 다운로드 경로와 같다."""
    settings = validate_settings(settings)
    limit = max(1, min(int(limit or 200), 1000))
    items, note, stop = _scan_basic(url, settings, cancel_flag, limit)
    if stop or deep is False or (deep == "auto" and items):
        return items, note
    if cancel_flag and cancel_flag():
        raise Cancelled()
    if on_status:
        on_status("브라우저로 페이지를 열어 재생되는 영상 주소를 찾는 중… (최대 30초)")
    try:
        import sniff as _sniff
    except Exception as e:
        return items, note or f"깊게 찾기를 쓸 수 없습니다: {e}"
    res = _sniff.sniff(url, timeout=25, proxy=settings.get("proxy", ""), user_agent=UA["User-Agent"],
                       cancel_flag=cancel_flag, log=log)
    if res.get("error") == "취소됨":
        raise Cancelled()
    seen = {canonical_url_key(it["url"]) for it in items}
    new, snote = _sniff_items(url, res, seen=seen, limit=max(0, limit - len(items)))
    notes = [note] if note and items else []  # 1·2단계 실패 안내는 브라우저로 찾았으면 버린다
    items = items + new
    if snote:
        notes.append(snote)
    if not items:
        return [], res.get("error") or note or "영상을 찾지 못했습니다."
    if any(it.get("kind") in ("manifest", "file") for it in new):
        notes.append(f"브라우저로 열어 영상 주소 {len(new)}개를 찾았습니다.")
    return items, " ".join(n for n in notes if n)

def fetch_thumbnail_png(url, settings=None):
    """정보 확인용 썸네일 미리보기. 성공하면 PNG/GIF 바이트, 실패하면 None.
    썸네일 주소는 사이트가 주는 값이라 내부망 차단·크기 상한·서명 검사를 거친다.
    JPEG/WebP는 Pillow나 ffmpeg가 있을 때만 PNG로 바꾸고, 없으면 조용히 생략한다."""
    try:
        if not url or not isinstance(url, str) or len(url) > 4096:
            return None
        settings = validate_settings(settings or {})
        if is_blocked_media_url(url) or (not settings.get("proxy") and _host_resolves_private(url)):
            return None
        headers = dict(UA); headers["Accept-Encoding"] = "identity"
        headers["Accept"] = "image/png,image/jpeg,image/webp,image/gif"
        req = urllib.request.Request(url, headers=headers)
        cap = 2 * 1024 * 1024
        _ck = _fallback_cookie_header(url, settings)
        if _ck:
            headers["Cookie"] = _ck
            req = urllib.request.Request(url, headers=headers)
        with _urlopen(req, timeout=10, proxy=settings.get("proxy", ""),
                      cookie_provider=lambda _x: _fallback_cookie_header(_x, settings)) as r:
            final = r.geturl()
            if is_blocked_media_url(final):
                return None
            data = r.read(cap + 1)
            enc = r.headers.get("Content-Encoding", "") if getattr(r, "headers", None) else ""
        if len(data) > cap:
            return None
        data = _decompress_bytes(data, enc, cap)
        if len(data) > cap or len(data) < 16:
            return None
        _size = _image_size(data)
        if _size and (_size[0] <= 0 or _size[1] <= 0 or _size[0] * _size[1] > 40_000_000):
            return None  # 치수 폭탄: 디코딩 전에 거부 (64회차)
        if data[:8] == b"\x89PNG\r\n\x1a\n" or data[:6] in (b"GIF87a", b"GIF89a"):
            if _size and _size[0] * _size[1] <= 2_000_000:
                return data  # Tk PhotoImage가 바로 읽음 (큰 이미지는 아래에서 축소 변환)
            if not _size:
                return None
        is_jpeg = data[:3] == b"\xff\xd8\xff"
        is_webp = data[:4] == b"RIFF" and data[8:12] == b"WEBP"
        is_png_gif = data[:8] == b"\x89PNG\r\n\x1a\n" or data[:6] in (b"GIF87a", b"GIF89a")
        if not (is_jpeg or is_webp or is_png_gif):
            return None  # HTML 오류 페이지 등을 이미지로 표시하지 않음
        try:
            from PIL import Image
            import io as _io
            img = Image.open(_io.BytesIO(data))
            if img.width * img.height > 40_000_000:
                return None  # 디코딩 전에 치수 검사 (64회차)
            img.load()
            img.thumbnail((320, 320))
            out = _io.BytesIO(); img.convert("RGB").save(out, "PNG")
            return out.getvalue()
        except Exception:
            pass
        exe = ffmpeg_path()
        if not exe:
            return None
        import subprocess as _sp
        try:
            # 출력 상한: 깨진 ffmpeg가 거대 출력을 토해도 메모리를 채우지 않게
            proc = _sp.Popen([exe, "-v", "error", "-i", "pipe:0", "-vf", "scale='min(320,iw)':-2",
                              "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
                             stdin=_sp.PIPE, stdout=_sp.PIPE, stderr=_sp.DEVNULL)
            try:
                proc.stdin.write(data); proc.stdin.close()
            except Exception:
                pass
            out = proc.stdout.read(cap + 1) if proc.stdout else b""
            if len(out) > cap:
                proc.kill(); return None
            proc.wait(timeout=15)
        except Exception:
            return None
        return out if proc.returncode == 0 and out[:8] == b"\x89PNG\r\n\x1a\n" and len(out) <= cap else None
    except Exception:
        return None

def _prune_app_files(protect=()):
    """백업/격리 파일이 비밀 사본으로 무기한 쌓이지 않게 최근 5개만 유지.
    protect 경로는 날짜가 오래됐어도 지우지 않는다 (방금 만든 백업/복원 원본)."""
    protected = set()
    for x in protect or ():
        try: protected.add(Path(x).resolve())
        except Exception: pass
    # 락 파일은 지우지 않는다: 사용 중인 락을 지우면 동시 다운로드 락이
    # 무력화된다 (55회차 재현). 빈 파일이라 잔재 비용도 작다.
    for pattern in ("settings-backup-*.json", "settings.corrupt-*.json",
                    "history.corrupt-*.json", "queue.corrupt-*.json"):
        try:
            # 파일명 속 날짜를 우선한다. mtime만 보면 시계를 되돌린 뒤 만든
            # 최신 백업이 먼저 지워진다 (45회차).
            def _prune_key(f):
                m = re.search(r"(\d{8}-\d{6})", f.name)
                try:
                    mt = f.stat().st_mtime
                except Exception:
                    mt = 0  # 깨진 링크 하나가 정리 전체를 막지 않게
                # 시간대 이동으로 파일명 날짜가 이른 최신 백업도 mtime으로 보호
                return (max(m.group(1) if m else "",
                            datetime.fromtimestamp(mt).strftime("%Y%m%d-%H%M%S") if mt else ""), mt)
            files = sorted(APP_DIR.glob(pattern), key=_prune_key, reverse=True)
            kept = 0
            for f in files:
                try:
                    if f.resolve() in protected:
                        continue
                except Exception:
                    pass
                kept += 1
                if kept > 5:
                    f.unlink(missing_ok=True)
        except Exception:
            pass
    try:  # 오래된 임시 파일 잔재 정리 (비밀 사본이 남지 않게)
        cutoff = time.time() - 86400
        for f in APP_DIR.glob("*.tmp"):
            with contextlib.suppress(Exception):
                if f.stat().st_mtime < cutoff:
                    f.unlink(missing_ok=True)
    except Exception:
        pass

def backup_settings(dest=None, protect=None):
    """현재 설정을 백업 파일로 복사. 반환: 백업 경로 또는 None.
    복사 도중 다른 인스턴스가 교체한 반쪽 파일을 백업하지 않게 락 안에서 복사.
    손상된 설정은 백업하지 않는다 (정상 백업을 밀어내고 복원 불가 백업이 남는 것 방지)."""
    try:
        _ensure_app_dir()
        if not SETTINGS_FILE.exists():
            save_settings(load_settings())
        if dest:
            dest = Path(dest)
            if dest.is_symlink():
                return None  # 링크 대상을 덮어쓰지 않음
        else:
            _base = f"settings-backup-{datetime.now():%Y%m%d-%H%M%S-%f}"
            dest = APP_DIR / f"{_base}.json"
            for _i in range(2, 100):
                if not dest.exists() and not dest.is_symlink():
                    break
                dest = APP_DIR / f"{_base}-{_i}.json"
        with _file_lock("settings.lock", timeout=2.0) as locked:
            if not locked:
                return None
            if SETTINGS_FILE.stat().st_size > 1024 * 1024:
                return None
            data = SETTINGS_FILE.read_bytes()
            try:
                raw = _loads_loose(data)
            except Exception:
                return None
            if not isinstance(raw, dict) or not (set(raw) & set(DEFAULT_SETTINGS)):
                return None
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            with contextlib.suppress(Exception):
                os.chmod(dest, 0o600)
        _prune_app_files(protect=[dest, protect] if protect else [dest])
        return dest if dest.exists() else None
    except Exception:
        return None

def reset_settings():
    """설정을 기본값으로 초기화 (기존 설정은 자동 백업). 실패하면 None.
    백업이 실패하면 초기화하지 않는다 (복구 불가 초기화 방지)."""
    if backup_settings() is None and SETTINGS_FILE.exists():
        return None
    if not save_settings(dict(DEFAULT_SETTINGS), replace_unknown=True):
        return None
    return dict(DEFAULT_SETTINGS)

def read_log_tail(lines: int = 200) -> list:
    """로그 뷰어용: 마지막 N줄 (없으면 빈 목록)"""
    try:
        if not __import__("stat").S_ISREG(LOG_FILE.stat().st_mode):
            return []
        size = LOG_FILE.stat().st_size
        with open(LOG_FILE, "rb") as f:
            f.seek(max(0, size - 512 * 1024))
            text = f.read().decode("utf-8", "ignore")
        return text.splitlines()[-max(1, int(lines)):]
    except Exception:
        return []

def _version_tuple(v):
    # dev < alpha/beta/rc < 정식 < post. post1이 정식보다 낮게 판정되던 것 수정 (64회차).
    parts = re.split(r"[.\-_]", str(v).lower())
    nums = []
    rank = 3  # 정식
    suffix_num = 0
    for part in parts:
        if part.isdigit():
            nums.append(int(part)); continue
        m = re.fullmatch(r"(dev|alpha|a|beta|b|rc|pre|preview|post)(\d*)", part)
        if m:
            kind = m.group(1)
            rank = {"dev": 0, "alpha": 1, "a": 1, "beta": 1, "b": 1,
                    "rc": 2, "pre": 2, "preview": 2, "post": 4}[kind]
            suffix_num = int(m.group(2) or 0)
        elif part:
            nums.append(0)
    return tuple(nums) + (rank, suffix_num)

def check_ytdlp_update(fetcher=None, proxy=""):
    """yt-dlp 최신 버전 확인. 반환 (현재, 최신, 업데이트필요). 실패 시 최신=None.
    fetcher는 테스트 주입용: () -> 최신 버전 문자열"""
    try:
        import yt_dlp
        current = yt_dlp.version.__version__
    except Exception:
        current = None  # 미설치여도 최신 버전은 확인해 설치 필요를 알린다
    try:
        if fetcher:
            latest = fetcher()
        else:
            if proxy and not _valid_proxy(proxy):
                return current, None, False
            req = urllib.request.Request("https://pypi.org/pypi/yt-dlp/json", headers=UA)
            _handlers = [_NoBypassProxyHandler({"http": proxy, "https": proxy}) if proxy
                         else urllib.request.ProxyHandler({})]
            _opener = urllib.request.build_opener(*_handlers)
            with _opener.open(req, timeout=10) as r:
                latest = json.loads(r.read(1024 * 1024).decode("utf-8"))["info"]["version"]
        if not isinstance(latest, str) or not re.fullmatch(r"\d+(\.\d+)+([.\-_][0-9A-Za-z]+)*", latest.strip()):
            return current, None, False  # 형식이 아닌 응답을 "최신"으로 오보하지 않음
        latest = latest.strip()
        need = current is None or _version_tuple(latest) > _version_tuple(current)
        return current, latest, need
    except Exception:
        return current, None, False


_SETTING_LABELS = {
    "out_dir": "저장 폴더", "quality": "화질", "audio_only": "소리만", "cookies": "로그인 정보",
    "playlist": "재생목록", "subtitles": "자막", "clipboard_watch": "클립보드 감시",
    "topmost": "항상 위", "format": "파일 종류", "playlist_limit": "재생목록 개수 제한",
    "thumbnail": "썸네일", "open_when_done": "완료 시 폴더 열기", "large_font": "큰 글씨",
    "speed_limit_kbps": "속도 제한(KB/s)", "proxy": "프록시", "cookie_file": "쿠키 파일",
    "embed_chapters": "챕터 포함", "update_manifest_url": "업데이트 주소", "window_width": "창 너비", "window_height": "창 높이",
    "window_x": "창 위치(가로)", "window_y": "창 위치(세로)", "window_maximized": "창 최대화",
}
def _setting_display(key, value):
    if key == "proxy":
        if not value:
            return "(없음)"
        # 스킴 없는 user:pass@host 형태도 비밀번호를 가린다
        return re.sub(r"^[^/@\s]+@", "***@", mask_secrets(str(value)))
    if key == "cookie_file":
        if not value:
            return "(없음)"
        pp = Path(str(value))
        parts = [x.rstrip("\\/") for x in pp.parts if x not in ("\\", "/")]
        # 상위 2단계까지 보여 같은 이름의 다른 폴더를 구분한다
        return ("…/" + "/".join(parts[-3:])) if len(parts) > 3 else "/".join(parts)
    if isinstance(value, bool):
        return "켬" if value else "끔"
    return str(value) if value not in ("", None) else "(없음)"

def preview_restore_settings(backup_path, current=None):
    """복원 미리보기. 반환: (복원될 설정, 변경 diff 줄 목록) 또는 None.
    공유받은 백업의 프록시/저장 폴더가 몰래 바뀌는 것을 복원 전에 보여준다."""
    try:
        _bst = Path(backup_path).stat()
        if not __import__("stat").S_ISREG(_bst.st_mode) or _bst.st_size > 1024 * 1024:
            return None
        raw = _loads_loose(Path(backup_path).read_bytes())
        if not isinstance(raw, dict) or not (set(raw) & set(DEFAULT_SETTINGS)):
            return None  # 타 앱 JSON으로 설정을 기본값 초기화하지 않음
        cur = validate_settings(current) if isinstance(current, dict) else load_settings()
        new = validate_settings(raw)
        # 부분 백업(일부 키만 있는 파일)을 복원할 때 없는 키를 기본값으로
        # 초기화하지 않는다. 미리보기 diff와 실제 복원이 같은 값을 쓰도록
        # 현재 값으로 채운다. 단, 현재 설정을 읽을 수 없는 transient 상태에서는
        # 기본값으로 채운 미리보기를 만들지 않는다.
        if not isinstance(current, dict):
            _cur2, _state = load_settings_with_status()
            if _state == "transient":
                return None
            cur = _cur2
        for _k in DEFAULT_SETTINGS:
            if _k not in raw:
                new[_k] = cur.get(_k, DEFAULT_SETTINGS[_k])
        # GUI 적용 시 audio 트레이스가 format을 mp3로 바꾸는 정규화를 미리보기에도 반영 (67회차 B)
        if new.get("audio_only") and new.get("format") not in AUDIO_FORMATS:
            new["format"] = "mp3"
        diff = []
        # 민감 항목(프록시/쿠키/저장 폴더)을 맨 앞에: 잘려서 숨지 않게
        ordered = ["proxy", "cookie_file", "out_dir"] + [k for k in DEFAULT_SETTINGS
                   if k not in ("proxy", "cookie_file", "out_dir")]
        for key in ordered:
            if key == "schema_version":
                continue
            if cur.get(key) != new.get(key):
                diff.append(f"{_SETTING_LABELS.get(key, key)}: "
                            f"{_setting_display(key, cur.get(key))} → {_setting_display(key, new.get(key))}")
        # diff만으로 숨는 변경 경고: 미래 스키마/미지 키 소실/유효하지 않은 값
        if type(raw.get("schema_version")) is int and raw["schema_version"] > SETTINGS_SCHEMA_VERSION:
            diff.append(f"⚠ 이 백업은 더 새로운 버전(schema {raw['schema_version']})에서 만들었습니다. "
                        "모르는 항목은 복원되지 않습니다.")
        unknown = sorted(k for k in raw if k not in DEFAULT_SETTINGS)
        if unknown:
            diff.append("⚠ 복원되지 않는 항목: " + ", ".join(mask_secrets(k) for k in unknown[:10]))
        if new.get("proxy") and not _valid_proxy(str(new["proxy"])):
            diff.append("⚠ 백업의 프록시 형식이 올바르지 않습니다 (http만 지원). 복원 후 다운로드가 실패할 수 있습니다.")
        if new.get("cookie_file") and not Path(str(new["cookie_file"])).is_file():
            diff.append("⚠ 백업의 쿠키 파일이 이 컴퓨터에 없습니다. 복원 후 로그인 정보 없이 진행됩니다.")
        return new, diff
    except Exception:
        return None

def restore_settings(backup_path, expected=None, expected_current=None):
    """백업 파일에서 설정 복원. 반환: 복원된 설정 또는 None.
    expected(미리보기한 설정)를 주면 파일이 그 사이 바뀌었을 때 중단한다.
    expected_current(미리보기 시점의 현재 설정)를 주면, 그 사이 다른
    프로그램이 설정을 바꿨을 때 diff에 없던 변경을 덮지 않고 중단한다."""
    cur, state = load_settings_with_status()
    if state == "transient":
        return None  # 현재 설정을 모르면 부분 백업의 빈 키를 보존할 수 없다
    if expected_current is not None and validate_settings(cur) != validate_settings(expected_current):
        return None  # 미리보기 뒤 현재 설정이 바뀜: 다시 미리보기 필요
    preview = preview_restore_settings(backup_path, current=cur)
    if preview is None:
        return None
    s, _diff = preview
    if expected is not None and validate_settings(expected) != s:
        return None  # 미리보기와 다른 내용: diff가 보장하지 않는 복원 금지
    # 미지 키까지 CAS에 포함: 미리보기 시점 원본을 다시 읽어 expected로 삼는다.
    # 그 사이 미지 키만 바뀌어도 save_settings 락 내 CAS가 잡는다.
    if expected_current is None:
        try:
            _raw_cur = _loads_loose(SETTINGS_FILE.read_bytes()) if SETTINGS_FILE.exists() else {}
            expected_current = _raw_cur if isinstance(_raw_cur, dict) else cur
        except Exception:
            expected_current = cur
    else:
        # 호출자가 본 현재 설정이 기준이다. 복원 도중 동시 변경을 새 기준으로
        # 삼으면 diff에 없던 변경(프록시 등)이 조용히 덮인다 (62회차).
        # 미지 키만 현재 파일에서 보태 CAS 비교에 포함한다.
        try:
            _raw_cur = _loads_loose(SETTINGS_FILE.read_bytes()) if SETTINGS_FILE.exists() else {}
            if isinstance(_raw_cur, dict):
                _merged_exp = {k: v for k, v in _raw_cur.items() if k not in DEFAULT_SETTINGS}
                _merged_exp.update(validate_settings(expected_current))
                # 동시 변경 감지: 아는 키가 미리보기 시점과 다르면 중단
                if validate_settings(_raw_cur) != validate_settings(expected_current):
                    return None
                expected_current = _merged_exp
        except Exception:
            pass
    try:
        if backup_settings(protect=backup_path) is None and SETTINGS_FILE.exists():
            return None  # 백업 실패 시 복원하지 않음 (복원 원본은 prune에서 보호)
        return s if save_settings(s, replace_unknown=False, expected_current=expected_current) else None  # 현재 미지 키 보존
    except Exception:
        return None


_INSTANCE_LOCK_FH = None
def acquire_instance_lock() -> bool:
    """GUI 단일 인스턴스 락. 이미 다른 창이 떠 있으면 False.

    두 창이 같은 복원 대기열을 동시에 받거나 서로의 persist를
    덮어쓰는 것을 원천 차단한다. 프로세스 종료 시 자동 해제."""
    global _INSTANCE_LOCK_FH
    if _INSTANCE_LOCK_FH is not None:
        return True
    try:
        _ensure_app_dir()
        fh = open(APP_DIR / "instance.lock", "a+")
        try:
            import fcntl; fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            import msvcrt; fh.seek(0); msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        _INSTANCE_LOCK_FH = fh
        return True
    except Exception:
        return False

def sync_cooldown(cooldown) -> bool:
    """파일에 저장된 쿨다운을 불러와 병합하고, 현재 쿨다운을 다시 저장한다.

    GUI/CLI/재시작 간 429 쿨다운 조율용. 대기열 항목은 건드리지 않고
    그대로 다시 쓴다. 세대 충돌이면 한 번 재시도하고, 그래도 안 되면
    False (다운로드 자체를 막지는 않는다)."""
    for _ in range(2):
        pending, failed, generation, saved = _load_queue_state_retry()
        if generation < 0:
            return False
        cooldown.restore(saved)
        _snap = cooldown.snapshot()
        if _snap == saved:
            return True  # 변화 없으면 전체 재작성/세대 증가 생략 (54회차)
        ok, _gen = save_queue_state(pending, failed, base_generation=generation,
                                    cooldown=_snap, timeout=0.5,
                                    cooldown_authoritative=True)
        if ok:
            return True
    return False


def remove_from_saved_queue(url) -> bool:
    """저장된 대기열에서 같은 주소 항목 제거. CLI가 받은 영상을 GUI가
    복원해 다시 받는 것 방지 (54회차)."""
    key = canonical_url_key(url)
    for _ in range(2):
        pending, failed, generation, saved = _load_queue_state_retry()
        if generation < 0:
            return False
        kept = [p for p in pending if canonical_url_key(p.get("url", "")) != key]
        if len(kept) == len(pending):
            return True
        ok, _gen = save_queue_state(kept, failed, base_generation=generation, cooldown=saved, timeout=0.5)
        if ok:
            return True
    return False


def merge_file_cooldown(cooldown) -> bool:
    """파일 쿨다운만 읽어 병합 (쓰기 없음). 항목 시작 직전 동기화용.

    sync_cooldown은 대기열 전체를 재작성해 세대 충돌을 일으키므로,
    매 항목 전에는 이 읽기 전용 병합을 쓴다 (50회차)."""
    # 5000개 대기열 전체 재검증 없이 쿨다운 필드만 읽는다 (60회차 B: 1.19초→경량)
    for _try in range(3):
        try:
            with _file_lock("queue.lock", timeout=0.3) as locked:
                if not locked:
                    time.sleep(0.05); continue
                _st = QUEUE_FILE.stat()
                if not __import__("stat").S_ISREG(_st.st_mode) or _st.st_size > 20 * 1024 * 1024:
                    return False
                raw = _read_queue_raw()
            if not isinstance(raw, dict):
                return False
            _schema = raw.get("schema_version", 1)
            if type(_schema) is not int or _schema != 1:
                return False
            cooldown.restore(_cooldown_remaining(raw.get("cooldown"), raw.get("saved_at")))
            return True
        except FileNotFoundError:
            return True
        except OSError:
            time.sleep(0.05); continue  # 일시 잠금은 재시도 (57회차 동작 유지)
        except Exception:
            return False
    return False
