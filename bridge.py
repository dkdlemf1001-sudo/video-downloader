"""브라우저 연동 (v2.5): 크롬·엣지 확장 프로그램이 보낸 주소를 앱 대기열에 넣는다.

- 127.0.0.1에서만 듣는 작은 HTTP 연결(포트 47321~47325). 밖(다른 PC)에서는 닿지 않는다.
- 받는 요청은 두 가지뿐:
  · 우리 확장 프로그램(Origin: chrome-extension://<EXT_ID>, ID는 확장 manifest의 key로 고정)
  · 같은 PC의 우리 프로그램(두 번째 실행 → 첫 창 앞으로): bridge.json의 무작위 토큰
  웹페이지는 Origin을 속일 수 없으므로 아무 사이트나 다운로드를 몰래 넣을 수 없다.
  Host 머리글도 127.0.0.1/localhost만 받아 DNS 리바인딩을 막는다.
- videodl:// 주소는 앱을 켜기만 한다(주소·쿠키를 싣지 않음): 웹페이지의 videodl:// 링크로
  다운로드를 넣을 수 없게. 켜진 뒤 확장이 연결로 다시 보낸다.
"""
import base64, hashlib, hmac, json, os, secrets, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

PORTS = (47321, 47322, 47323, 47324, 47325)
APP_ID = "video-downloader"
PROTOCOL = "videodl"
MAX_BODY = 1_000_000      # 쿠키 포함 요청 최대 1MB
MAX_URLS = 50             # 한 번에 넣을 수 있는 주소 수
MAX_URL_LEN = 8192

# 확장 manifest.json의 "key"(공개 키)에서 나온 고정 ID. tests.py가 manifest와 일치하는지 확인한다.
EXT_PUBLIC_KEY = "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAi11K8M3bYTKfFPaEZNnviRFinkbVZENNk1boTcGRNkZU7p90SxMxq6t4JHa9VqelyoHOIfgsPIzO1xm67VftunvAMsQsDqQ8ArVSz8dntP/pP9sfF5gtI4RfzqNI2xTukqnTrRXJC3TrKb2h/GXaxezQHZW7Gw8DBArvlfSnc6eWKsISixtRn1/BId+t7wO8M508a7oARrUHzHBt7DnZK8JOaQLpFHVr02q+q/BIdWQF/+14eJnP3//p6fRZYODdmPrG1VXBPMJ902Q7F+zeXgMlZvS11UkxkJx8ZlUvEfuInzJinz0zBInf6PRUCemvR5jaxEaSbbKZOJmgJg0e+wIDAQAB"
EXT_ID = "nlbdgkjlmkdjkenodihgllfjdnifjcka"


def extension_id_from_key(key_b64: str) -> str:
    """크롬 확장 ID = 공개 키(DER) sha256 앞 16바이트를 a~p 글자로."""
    der = base64.b64decode(key_b64)
    return "".join(chr(ord("a") + int(c, 16)) for c in hashlib.sha256(der).hexdigest()[:32])


def _app_dir() -> Path:
    try:
        from core import APP_DIR
        return Path(APP_DIR)
    except Exception:
        return Path.home() / ".video-downloader"


def info_path() -> Path:
    return _app_dir() / "bridge.json"


def extension_dir_source() -> Path:
    """프로그램에 든 확장 폴더 (exe면 임시 폴더라 매번 바뀐다)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / "browser-extension"


def install_extension_files() -> Path:
    """확장 폴더를 사용자 폴더(~/.video-downloader/browser-extension)로 복사해 경로를 고정한다.
    크롬은 '압축해제된 확장 프로그램'을 그 폴더에서 계속 읽으므로 exe 임시 폴더를 쓰면 안 된다."""
    import shutil
    src, dst = extension_dir_source(), _app_dir() / "browser-extension"
    if not src.is_dir():
        raise FileNotFoundError(f"확장 폴더가 없습니다: {src}")
    dst.mkdir(parents=True, exist_ok=True)
    for p in src.rglob("*"):
        rel = p.relative_to(src)
        t = dst / rel
        if p.is_dir():
            t.mkdir(parents=True, exist_ok=True)
        elif not t.exists() or t.read_bytes() != p.read_bytes():
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, t)
    return dst


class _Handler(BaseHTTPRequestHandler):
    server_version = "vd-bridge"
    sys_version = ""

    def log_message(self, *a):  # 표준 출력에 접속 기록을 찍지 않는다
        pass

    # --- 허용 판정 ---
    def _origin_ok(self):
        o = self.headers.get("Origin") or ""
        return o in self.server.ext_origins

    def _token_ok(self):
        t = self.headers.get("X-VD-Token") or ""
        return bool(t) and hmac.compare_digest(t, self.server.token)

    def _host_ok(self):
        h = (self.headers.get("Host") or "").lower()
        port = self.server.server_address[1]
        return h in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _send(self, code, obj=None, cors=True):
        body = json.dumps(obj or {}, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        o = self.headers.get("Origin") or ""
        if cors and o in self.server.ext_origins:
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Vary", "Origin")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _ext_get_ok(self):
        """확장 서비스 워커의 GET은 크롬이 Origin을 붙이지 않는다(실측). 대신 웹페이지가 꾸밀 수 없는
        Sec-Fetch-Site: none + cors 모드로 온다. 주소창 입력(navigate)과 웹페이지(same/cross-site)는 아니다.
        상태 확인(/ping)에만 쓰고, 작업을 넣는 POST는 Origin(우리 확장)이나 토큰이 있어야 한다."""
        return (not self.headers.get("Origin") and self.headers.get("Sec-Fetch-Site") == "none"
                and self.headers.get("Sec-Fetch-Mode") == "cors")

    def _guard(self, allow_ext_get=False):
        if not self._host_ok():
            self._send(403, {"error": "host"}, cors=False); return False
        if not (self._origin_ok() or self._token_ok() or (allow_ext_get and self._ext_get_ok())):
            self._send(403, {"error": "origin"}, cors=False); return False
        return True

    def do_OPTIONS(self):  # CORS 사전 확인: 우리 확장만
        if not self._host_ok() or not self._origin_ok():
            self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers(); return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin"))
        self.send_header("Access-Control-Allow-Methods", "GET, POST")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self._guard(allow_ext_get=True):
            return
        if self.path.split("?")[0] == "/ping":
            if not self._token_ok():
                self.server.last_ext_seen = time.time()
            self._send(200, {"app": APP_ID, "version": self.server.version, "ext_id": EXT_ID})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._guard():
            return
        path = self.path.split("?")[0]
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            if 0 < n <= 4 * MAX_BODY:  # 읽고 버린 뒤 답한다: 안 읽고 닫으면 윈도우는 연결을 끊어 답을 못 받는다
                with __import__("contextlib").suppress(Exception):
                    self.rfile.read(n)
            self.close_connection = True
            self._send(413, {"error": "too large"}); return
        if "json" not in (self.headers.get("Content-Type") or ""):
            self._send(415, {"error": "json only"}); return
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            if not isinstance(data, dict):
                raise ValueError
        except Exception:
            self._send(400, {"error": "bad json"}); return
        if path == "/add":
            try:
                job = parse_add(data)
            except ValueError as e:
                self._send(400, {"error": str(e)}); return
            if self._origin_ok():
                self.server.last_ext_seen = time.time()
            try:
                res = self.server.on_add(job) or {}
            except Exception as e:
                self._send(500, {"error": f"{type(e).__name__}"}); return
            self._send(200, {"ok": True, **res})
        elif path == "/show":
            with_cb = getattr(self.server, "on_show", None)
            if with_cb:
                with_cb()
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not found"})


def _clean_cookie(c):
    if not isinstance(c, dict):
        return None
    out = {}
    for k in ("name", "value", "domain", "path"):
        v = c.get(k, "")
        if not isinstance(v, str) or len(v) > 8192 or any(ch in v for ch in "\t\r\n\x00"):
            return None
        out[k] = v
    if not out["name"] or not out["domain"]:
        return None
    out["secure"] = bool(c.get("secure"))
    out["httpOnly"] = bool(c.get("httpOnly"))
    exp = c.get("expirationDate", c.get("expires"))
    out["expires"] = int(exp) if isinstance(exp, (int, float)) and exp > 0 else 0
    out["session"] = bool(c.get("session")) or not out["expires"]
    if not c.get("hostOnly", False) and not out["domain"].startswith("."):
        out["domain"] = "." + out["domain"]  # 크롬 cookies API: hostOnly가 아니면 하위 도메인 포함
    return out


def _http_url(u):
    if not isinstance(u, str) or len(u) > MAX_URL_LEN:
        return None
    u = u.strip()
    p = urlparse(u)
    if p.scheme not in ("http", "https") or not p.netloc:
        return None
    return u


def parse_add(data: dict) -> dict:
    """확장이 보낸 요청을 검사해 앱이 쓸 작업으로. 이상한 값은 ValueError."""
    urls = data.get("urls")
    if urls is None:
        urls = [data.get("url")]
    if not isinstance(urls, list) or not urls:
        raise ValueError("url 없음")
    clean = []
    for u in urls[:MAX_URLS]:
        cu = _http_url(u)
        if cu and cu not in clean:
            clean.append(cu)
    if not clean:
        raise ValueError("http/https 주소만 받을 수 있습니다")
    mode = data.get("mode") if data.get("mode") in ("video", "music") else "video"
    page = _http_url(data.get("page_url")) or ""
    title = data.get("title") if isinstance(data.get("title"), str) else ""
    title = "".join(ch for ch in title if ch >= " ")[:200]
    ua = data.get("user_agent") if isinstance(data.get("user_agent"), str) else ""
    ua = ua if (0 < len(ua) <= 512 and all(" " <= ch < "\x7f" for ch in ua)) else ""
    cookies = [c for c in map(_clean_cookie, data.get("cookies") or [] if isinstance(data.get("cookies"), list) else [])
               if c][:300]
    return {"urls": clean, "mode": mode, "page_url": page, "title": title, "user_agent": ua,
            "cookies": cookies, "source": data.get("source") if data.get("source") in
            ("popup", "page", "link", "video", "audio", "selection") else "popup"}


class Bridge:
    """앱 안에서 도는 연결. start()가 성공하면 port가 정해지고 bridge.json에 포트·토큰을 쓴다."""
    def __init__(self, on_add, version="", on_show=None):
        self.on_add, self.on_show, self.version = on_add, on_show, version
        self.httpd = None
        self.port = None
        self.token = secrets.token_urlsafe(24)
        self.error = ""

    def start(self, ports=PORTS):
        for p in ports:
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", p), _Handler)
            except OSError as e:
                self.error = f"{p}: {e}"
                continue
            httpd.daemon_threads = True
            httpd.on_add, httpd.on_show, httpd.version, httpd.token = self.on_add, self.on_show, self.version, self.token
            httpd.ext_origins = {f"chrome-extension://{EXT_ID}", f"extension://{EXT_ID}"}
            httpd.last_ext_seen = 0.0
            self.httpd, self.port = httpd, p
            threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True,
                             name="vd-bridge").start()
            self._write_info()
            return True
        return False

    def _write_info(self):
        try:
            fp = info_path()
            fp.parent.mkdir(parents=True, exist_ok=True)
            tmp = fp.with_name(f".bridge-{secrets.token_hex(4)}.tmp")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"port": self.port, "token": self.token, "pid": os.getpid()}, f)
            os.replace(tmp, fp)
        except OSError:
            pass

    @property
    def last_ext_seen(self):
        return getattr(self.httpd, "last_ext_seen", 0.0) if self.httpd else 0.0

    def stop(self):
        if self.httpd:
            try:
                self.httpd.shutdown(); self.httpd.server_close()
            except Exception:
                pass
            try:
                fp = info_path()
                if json.loads(fp.read_text(encoding="utf-8")).get("token") == self.token:
                    fp.unlink()
            except Exception:
                pass
            self.httpd = None


def call_running(path="/show", payload=None, timeout=2.0):
    """이미 켜진 앱에 토큰으로 요청 (두 번째 실행 → 첫 창 앞으로). 성공하면 응답 dict, 아니면 None."""
    try:
        info = json.loads(info_path().read_text(encoding="utf-8"))
        port, token = int(info["port"]), str(info["token"])
    except Exception:
        return None
    if not 1024 <= port <= 65535:
        return None
    body = json.dumps(payload or {}).encode("utf-8")
    req = Request(f"http://127.0.0.1:{port}{path}", data=body, method="POST",
                  headers={"Content-Type": "application/json", "X-VD-Token": token})
    try:
        import urllib.request as _ur
        opener = _ur.build_opener(_ur.ProxyHandler({}))  # 시스템 프록시를 타지 않게
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except Exception:
        return None


# ---------- videodl:// 프로토콜 (윈도우, 사용자 계정만 / 관리자 권한 필요 없음) ----------
def launch_command():
    """앱을 켜는 명령줄. exe면 exe, 스크립트면 pythonw + gui.py."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" "%1"'
    exe = Path(sys.executable)
    pw = exe.with_name("pythonw.exe")
    gui = Path(__file__).resolve().with_name("gui.py")
    return f'"{pw if pw.exists() else exe}" "{gui}" "%1"'


def register_protocol(command=None):
    """HKCU\\Software\\Classes\\videodl → 이 프로그램. 이미 같으면 건드리지 않는다. 윈도우 외에는 False."""
    if os.name != "nt":
        return False
    import winreg
    cmd = command or launch_command()
    base = rf"Software\Classes\{PROTOCOL}"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + r"\shell\open\command") as k:
            if winreg.QueryValueEx(k, "")[0] == cmd:
                return True
    except OSError:
        pass
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base) as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:영상 다운로드 로더")
            winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + r"\shell\open\command") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, cmd)
        return True
    except OSError:
        return False


def launched_by_protocol(argv=None) -> bool:
    return any(str(a).lower().startswith(PROTOCOL + ":") for a in (argv if argv is not None else sys.argv)[1:])
