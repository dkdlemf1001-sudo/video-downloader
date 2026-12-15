"""yt-dlp 최신 유지 (v2.2).

사이트가 바뀌면 yt-dlp를 업데이트해야 다시 받아진다. exe 안에 묶인 yt-dlp는
앱을 다시 빌드하기 전까지 그대로라, yt-dlp 공식 릴리스의 zipapp(파일 하나,
약 3MB)를 앱 폴더에 내려받아 두고 다음 실행부터 그것을 먼저 쓴다.

- 출처: https://github.com/yt-dlp/yt-dlp/releases/latest (공식 릴리스)
- 검증: 같은 릴리스의 SHA2-256SUMS와 sha256 일치, zip 안에 yt_dlp/version.py 확인,
        실행 시마다 파일 해시를 다시 확인(바뀐 파일은 쓰지 않음)
- 안전장치: 새 yt-dlp를 불러오다 실패하면 그 파일을 '불량'으로 표시하고
           exe에 들어 있던 yt-dlp로 되돌아간다.
- 묶인 yt-dlp가 더 새것이면(앱 업데이트 후) 내려받은 것은 쓰지 않는다.

activate()는 yt_dlp를 import하기 전에(프로그램 시작 직후) 불러야 한다.
"""
import hashlib
import json
import os
import re
import sys
import time
import zipfile

import core

RELEASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"
ASSET = "yt-dlp"  # 파이썬 zipapp (윈도우/리눅스 공용, 순수 파이썬)
DIR = core.APP_DIR / "ytdlp"
STATE = DIR / "state.json"
MAX_BYTES = 60 * 1024 * 1024
CHECK_INTERVAL = 24 * 3600


def _vt(v):
    """'2026.12.12' / '2026.12.12.1' -> 비교용 튜플. 형식이 틀리면 ()."""
    if not isinstance(v, str) or not re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}(\.\d+)*", v.strip()):
        return ()
    return tuple(int(x) for x in v.strip().split("."))


def _load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(st):
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_name(STATE.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def bundled_version():
    """exe(또는 설치된 파이썬 패키지)에 들어 있는 yt-dlp 버전. 모르면 None.
    yt_dlp를 import하지 않고 알아낸다 (import하면 나중에 바꿀 수 없다)."""
    try:
        import _build_info  # build_exe.py가 만든다
        v = getattr(_build_info, "YTDLP_VERSION", None)
        if _vt(v):
            return v
    except Exception:
        pass
    try:
        from importlib.metadata import version
        v = version("yt-dlp")
        if _vt(v):
            return v
    except Exception:
        pass
    return None


def _zip_version(path):
    """zipapp 안의 yt_dlp/version.py에서 버전. 형식이 이상하면 None."""
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "yt_dlp/__init__.py" not in names or "yt_dlp/version.py" not in names:
                return None
            txt = z.read("yt_dlp/version.py").decode("utf-8", "replace")
        m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", txt)
        return m.group(1) if m and _vt(m.group(1)) else None
    except Exception:
        return None


def active_info():
    """지금 쓰는 yt-dlp 정보: {"version", "source": "업데이트"|"기본"}."""
    mod = sys.modules.get("yt_dlp")
    ver = None
    try:
        ver = mod.version.__version__ if mod else None
    except Exception:
        pass
    src = "업데이트" if mod is not None and str(getattr(mod, "__file__", "")).startswith(str(DIR)) else "기본"
    return {"version": ver, "source": src}


def activate():
    """내려받아 둔 새 yt-dlp가 있으면 그것을 쓰게 한다. 반환: 쓰게 된 버전 또는 None.
    yt_dlp가 이미 import됐으면 아무것도 하지 않는다."""
    if "yt_dlp" in sys.modules:
        return None
    st = _load_state()
    path, ver, sha = st.get("file"), st.get("version"), st.get("sha256")
    if not (isinstance(path, str) and _vt(ver) and isinstance(sha, str)):
        return None
    full = DIR / os.path.basename(path)
    if not full.is_file() or sha in (st.get("bad") or []):
        return None
    base = bundled_version()
    if base and _vt(base) >= _vt(ver):
        return None  # 묶인 쪽이 같거나 더 새것 (앱 업데이트 후)
    try:
        if _sha256(full) != sha:
            core.log("내려받은 yt-dlp 파일이 바뀌어 있어 쓰지 않습니다.", level="WARN")
            return None
    except OSError:
        return None
    finder = _ZipFirst(str(full))
    sys.meta_path.insert(0, finder)  # exe(PyInstaller)는 묶인 모듈을 sys.path보다 먼저 찾아서 meta_path 맨 앞에 둔다
    try:
        import yt_dlp  # noqa: F401
        if not str(getattr(yt_dlp, "__file__", "")).startswith(str(full)):
            raise ImportError("다른 위치의 yt_dlp가 불러와졌습니다")
        return ver
    except Exception as e:
        core.log(f"새 yt-dlp({ver})를 불러오지 못해 기본 yt-dlp로 돌아갑니다: {e}", level="WARN")
        with _silent():
            sys.meta_path.remove(finder)
        for name in [n for n in sys.modules if n == "yt_dlp" or n.startswith("yt_dlp.")]:
            sys.modules.pop(name, None)
        st.setdefault("bad", []).append(sha)
        with _silent():
            _save_state(st)
        return None


class _ZipFirst:
    """yt_dlp(·yt_dlp_ejs) 패키지만 내려받은 zipapp에서 먼저 찾는 import 찾개."""
    _TOPS = ("yt_dlp", "yt_dlp_ejs")

    def __init__(self, zip_path):
        self.zip_path = zip_path

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] not in self._TOPS:
            return None
        import importlib.machinery
        search = [self.zip_path] if "." not in fullname else path
        return importlib.machinery.PathFinder.find_spec(fullname, search)

    def invalidate_caches(self):
        pass


class _silent:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return True


def check_and_download(settings=None, force=False, cancel_flag=None):
    """새 yt-dlp가 있으면 내려받아 둔다 (다음 실행부터 적용).
    반환: {"status": "updated"|"latest"|"skipped"|"error", "version", "message"}"""
    settings = core.validate_settings(settings or {})
    st = _load_state()
    now = time.time()
    if not force and now - float(st.get("checked_at") or 0) < CHECK_INTERVAL:
        return {"status": "skipped", "version": st.get("version"), "message": "최근에 확인했습니다."}
    running = active_info().get("version") or bundled_version()
    proxy = settings.get("proxy", "")
    try:
        sums = _get(RELEASE + "SHA2-256SUMS", proxy, 64 * 1024, cancel_flag).decode("utf-8", "replace")
        m = re.search(r"^([0-9a-f]{64})\s+\*?" + re.escape(ASSET) + r"\s*$", sums, re.M)
        if not m:
            raise RuntimeError("yt-dlp 릴리스의 해시 목록 형식이 바뀌어 업데이트를 중단했습니다.")
        want = m.group(1)
        st["checked_at"] = now
        if want in (st.get("sha256"), st.get("latest_seen_sha")) or want in (st.get("bad") or []):
            _save_state(st)
            v = st.get("version") if want == st.get("sha256") else running
            return {"status": "latest", "version": v, "message": f"yt-dlp가 최신입니다 ({v or '버전 미상'})."}
        DIR.mkdir(parents=True, exist_ok=True)
        tmp = DIR / f"download-{os.getpid()}.part"
        data = _get(RELEASE + ASSET, proxy, MAX_BYTES, cancel_flag)
        if hashlib.sha256(data).hexdigest() != want:
            raise RuntimeError("내려받은 yt-dlp의 해시가 공식 목록과 달라 버렸습니다.")
        with open(tmp, "wb") as f:
            f.write(data)
        ver = _zip_version(tmp)
        if not ver:
            os.remove(tmp)
            raise RuntimeError("내려받은 yt-dlp 파일 형식이 올바르지 않아 버렸습니다.")
        if running and _vt(ver) <= _vt(running):
            os.remove(tmp)
            st["latest_seen_sha"] = want
            _save_state(st)
            return {"status": "latest", "version": running, "message": f"yt-dlp가 최신입니다 ({running})."}
        final = DIR / f"yt-dlp-{ver}.pyz"
        os.replace(tmp, final)
        old = st.get("file")
        st.update({"file": final.name, "version": ver, "sha256": want, "downloaded_at": now,
                   "latest_seen_sha": want})
        _save_state(st)
        if old and old != final.name:
            with _silent():
                os.remove(DIR / os.path.basename(old))  # 이번 실행이 쓰는 파일이면 윈도우에서 실패해도 괜찮다
        return {"status": "updated", "version": ver,
                "message": f"yt-dlp 새 버전({ver})을 받았습니다. 프로그램을 다시 시작하면 적용됩니다."}
    except core.Cancelled:
        raise
    except Exception as e:
        with _silent():
            _save_state(st)
        return {"status": "error", "version": running,
                "message": f"yt-dlp 업데이트 확인 실패: {core.translate_error(e) if not isinstance(e, RuntimeError) else e}"}


def _get(url, proxy, cap, cancel_flag=None):
    import urllib.request
    req = urllib.request.Request(url, headers={**core.UA, "Accept-Encoding": "identity"})
    with core._urlopen(req, timeout=30, proxy=proxy, cancel_flag=cancel_flag) as r:
        out = bytearray()
        while True:
            if cancel_flag and cancel_flag():
                raise core.Cancelled()
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            out += chunk
            if len(out) > cap:
                raise RuntimeError("yt-dlp 파일이 예상보다 커서 중단했습니다.")
        return bytes(out)
