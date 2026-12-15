"""브라우저로 페이지를 열어 실제로 재생되는 영상을 찾는다 (v2.3 깊게 찾기).

다운로드 버튼을 숨기거나, 영상 주소를 스크립트·API 응답 속에 감추고 blob:으로만
재생하는 사이트도 브라우저가 영상을 재생하려면 결국 영상 데이터를 네트워크로 받아야
한다. 이 모듈은 PC에 이미 있는 Edge/Chrome을 DevTools 프로토콜로 조종해서 세 가지를 한다.

1. sniff()   화면 없이(headless) 페이지를 열고, 진짜 마우스 클릭으로 재생시킨 뒤,
             페이지·iframe·워커가 보내는 미디어 요청과 그 요청의 실제 헤더·쿠키를 모은다.
             .m3u8이 아닌 API 주소로 오는 재생목록은 응답 내용(#EXTM3U, <MPD)으로 알아본다.
2. browse()  보이는 브라우저 창을 띄운다. 사람 확인(캡차)·로그인·광고 닫기는 사용자가
             직접 하고, 그동안 재생되는 영상 주소를 실시간으로 모은다. 이 창의 프로필은
             프로그램 폴더에 따로 두어 로그인이 유지된다(사용자의 평소 브라우저와 분리).
3. record()  주소를 받아서는 못 받는 영상(조각마다 서명, 자체 난독화 등)의 마지막 수단.
             플레이어가 디코더(MSE SourceBuffer)에 넣는 데이터를 그대로 받아 적는다.
             최대 16배속으로 재생시켜 빠르게 끝낸다. 조립은 mserec.py가 한다.

하지 않는 것
- DRM(Widevine/PlayReady/FairPlay, EME) 영상. EME를 쓰는 순간 녹화를 멈추고 버린다.
  DRM 영상은 SourceBuffer에도 암호화된 채 들어가므로 받아도 재생되지 않는다.
- 사람 확인 화면을 자동으로 푸는 것. 그런 사이트는 browse()에서 사용자가 직접 통과한다.

안전 규칙
- sniff/record는 매번 새 임시 프로필(browse 뒤의 record만 browse 프로필)을 쓴다.
- 명시 프록시가 있으면 브라우저도 그 프록시로만 접속한다.
- 페이지가 심은 내부망 미디어 주소는 호출 쪽(core)이 SSRF 규칙으로 뺀다.
- 원격 디버깅 포트는 127.0.0.1에만 열리고 임의 포트(0)를 쓴다.
- 페이지가 보내는 녹화 데이터의 이름·형식은 믿지 않는다(파일 이름은 우리가 정한 번호만).
"""
import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlparse

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
RECORD_RATE = 16          # 크롬이 허용하는 최대 재생 속도
BIND = "__vdBind"

_MANIFEST_MIME = ("application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl",
                  "audio/x-mpegurl", "application/dash+xml")
_MEDIA_EXT = re.compile(r"\.(m3u8|mpd|mp4|m4v|webm|mov|mkv|mp3|m4a|aac|ogg|flv)$", re.I)
_SEGMENT_EXT = re.compile(r"\.(ts|m4s|m4f|aac|cmfv|cmfa|vtt|webvtt|key|jpg|png)$", re.I)
_RANGE_QUERY = re.compile(r"(?i)([?&])(range|bytestart|byteend|rbuf|rn|cpn)=[^&]*")
_BODY_MIME = ("text/plain", "application/json", "text/json", "application/octet-stream",
              "binary/octet-stream", "application/xml", "text/xml", "")
_BODY_MAX = 512 * 1024
_BODY_CHECKS_MAX = 80
_URL_IN_TEXT = re.compile(r"https?://[^\s\"'<>]+?\.(?:m3u8|mpd|mp4|webm|m4v|mov)(?=[?#\"'\s<>,]|$)"
                          r"(?:\?[^\s\"'<>#]*)?", re.I)
_DROP_HDR = {"host", "connection", "content-length", "accept-encoding", "range", "cookie", "if-range",
             "if-none-match", "if-modified-since", "upgrade-insecure-requests", "priority", "pragma",
             "cache-control", "te", "transfer-encoding", "keep-alive", "proxy-authorization",
             "proxy-connection", "upgrade", "expect", "dnt", "content-type"}
_HDR_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$%&'*+.^_`|~-]{0,63}$")
MAX_RECORD_BYTES = 40 * 1024 ** 3
# 광고로 보이는 주소 (낮은 순위로 미루고 자동 다운로드에서 빼는 데만 쓴다. 숨기지는 않음)
_AD_URL = re.compile(r"doubleclick\.net|googlesyndication|googleadservices|imasdk\.googleapis|adservice|"
                     r"adnxs|adsystem|adserver|advertis|[/._-]vast[/._-]|vast\.xml|vpaid|exoclick|exosrv|"
                     r"trafficjunky|juicyads|magsrv|adsco\.re|adspyglass|popads|propellerads|tsyndicate|"
                     r"realsrv|adtng|ad-delivery|spotx|springserve|smartadserver|teads\.|preroll|pre-roll|"
                     r"/ads?/|/ad_|adcdn|[?&]ad_?(?:id|tag|unit)=", re.I)
_VAST_MEDIA = re.compile(r"<MediaFile[^>]*>\s*(?:<!\[CDATA\[)?\s*(https?://[^\]<\s]+)", re.I)
SHORT_SECONDS = 30       # 이보다 짧은 영상은 본 영상이 따로 있으면 광고로 본다

# 페이지 안에 먼저 심는 스크립트: DRM(EME) 감지, MSE(SourceBuffer) 사용 감지·녹화, 재생 상태 보고.
# 원래 함수는 항상 그대로 부른다(플레이어 동작을 바꾸지 않음).
_HOOK = r"""
(() => {
  if (window.__vdHooked) return;
  try { Object.defineProperty(window, '__vdHooked', {value: true}); } catch (e) { return; }
  const REC = __REC__, RATE = __RATE__, B = '__BIND__', FAST = __FAST__;
  const FID = Math.random().toString(36).slice(2, 8);
  const send = o => { try { const f = window[B]; if (typeof f === 'function') f(JSON.stringify(o)); } catch (e) {} };
  let drm = false;
  const markDrm = ks => { drm = true; try { window.__vdDRM = String(ks); } catch (e) {} send({t: 'eme', ks: String(ks).slice(0, 80)}); };
  try {
    const N = Navigator.prototype, o = N.requestMediaKeySystemAccess;
    if (o) N.requestMediaKeySystemAccess = function (ks) { markDrm(ks); return o.apply(this, arguments); };
  } catch (e) {}
  try {
    const M = HTMLMediaElement.prototype, o = M.setMediaKeys;
    if (o) M.setMediaKeys = function (k) { if (k) markDrm('setMediaKeys'); return o.apply(this, arguments); };
  } catch (e) {}
  const MS = window.MediaSource, SBP = window.SourceBuffer && window.SourceBuffer.prototype;
  let pending = 0;
  if (MS && SBP) {
    let msN = 0, sbN = 0;
    const msIds = new WeakMap(), sbs = new WeakMap(), SBL = [], MSURL = new Map();
    try {
      const oURL = URL.createObjectURL;
      URL.createObjectURL = function (o) {
        const u = oURL.apply(this, arguments);
        try { if (o instanceof MS) MSURL.set(u, o); } catch (e) {}
        return u;
      };
    } catch (e) {}
    const until = sb => new Promise(r => { if (!sb.updating) return r(); sb.addEventListener('updateend', r, {once: true}); setTimeout(r, 3000); });
    // 녹화 중 낮은 화질로 받은 구간 [a, b)를 버퍼에서 지우고 그 위치로 되감는다 → 플레이어가 지금 화질로 다시 받음
    const patch = async (mid, a, b) => {
      const list = SBL.filter(x => x.mid === mid);
      if (!list.length) return;
      const ms = list[0].ms;
      for (const x of list) {
        try {
          await until(x.sb);
          const end = Math.min(b, isFinite(ms.duration) ? ms.duration : b);
          if (end > a) { x.sb.remove(a, end); await until(x.sb); }
        } catch (e) {}
      }
      for (const v of document.querySelectorAll('video, audio')) {
        const src = v.currentSrc || v.src;
        if ((src && MSURL.get(src) === ms) || v.srcObject === ms) {
          try { v.currentTime = a + 0.01; const p = v.play(); if (p && p.catch) p.catch(() => {}); } catch (e) {}
        }
      }
    };
    try { Object.defineProperty(window, '__vdPatch', {value: (m, a, b) => { patch(m, a, b); return SBL.some(x => x.mid === m); }}); } catch (e) {}
    const msId = m => { let i = msIds.get(m); if (!i) { i = FID + ':' + (++msN); msIds.set(m, i); } return i; };
    const oAdd = MS.prototype.addSourceBuffer;
    MS.prototype.addSourceBuffer = function (mime) {
      const sb = oAdd.apply(this, arguments);
      try { const id = FID + ':' + (++sbN); sbs.set(sb, {id, ms: msId(this), seq: 0, bytes: 0, rep: 0});
            SBL.push({sb, ms: this, mid: msId(this)});
            send({t: 'sb', ms: msId(this), sb: id, mime: String(mime).slice(0, 120)}); } catch (e) {}
      return sb;
    };
    const oEos = MS.prototype.endOfStream;
    MS.prototype.endOfStream = function () { try { send({t: 'eos', ms: msId(this)}); } catch (e) {} return oEos.apply(this, arguments); };
    const oApp = SBP.appendBuffer;
    SBP.appendBuffer = function (data) {
      const s = sbs.get(this);
      if (s) {
        try {
          const u8 = data instanceof ArrayBuffer ? new Uint8Array(data)
                   : new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
          s.bytes += u8.byteLength; const seq = ++s.seq;
          if (REC && !drm) {
            const copy = u8.slice(); let tso = 0;
            try { tso = this.timestampOffset; } catch (e) {}
            pending++;
            const fr = new FileReader();
            fr.onload = () => {
              const r = String(fr.result), b = r.slice(r.indexOf(',') + 1), P = 4194304;
              const parts = Math.max(1, Math.ceil(b.length / P));
              for (let i = 0; i < parts; i++) send({t: 'd', sb: s.id, ms: s.ms, seq, tso, part: i, parts, b64: b.slice(i * P, (i + 1) * P)});
              pending--;
            };
            fr.onerror = () => { pending--; send({t: 'derr', sb: s.id, seq}); };
            fr.readAsDataURL(new Blob([copy]));
          } else if (seq === 1 || s.bytes - s.rep > 1048576) { s.rep = s.bytes; send({t: 'ab', sb: s.id, ms: s.ms, n: s.bytes}); }
        } catch (e) {}
      }
      return oApp.apply(this, arguments);
    };
  }
  const SKIP = /^(skip( ad| ads)?|광고 건너뛰기|건너뛰기|스킵|skip »|skip >)/i;
  setInterval(() => {
    let i = 0;
    for (const v of document.querySelectorAll('video, audio')) {
      i++;
      const src = v.currentSrc || v.src || '';
      const blob = src.startsWith('blob:');
      const dur = isFinite(v.duration) ? v.duration : -1;
      // 화면 없는 찾기·녹화: 짧은 영상(광고)은 빨리 넘기고, 녹화하는 본 영상은 16배속
      if ((FAST || REC) && !drm && ((REC && blob) || (dur > 0 && dur < 120))) {
        try { if (!v.muted) v.muted = true; if (v.playbackRate !== RATE) v.playbackRate = RATE; } catch (e) {}
        try { if (v.paused && !v.ended && v.readyState >= 2) { const p = v.play(); if (p && p.catch) p.catch(() => {}); } } catch (e) {}
      }
      if (!src) continue;
      send({t: 'p', v: FID + ':' + i, cur: v.currentTime, dur, ended: v.ended, paused: v.paused, pending, blob,
            src: blob ? '' : src.slice(0, 800)});
    }
    if (FAST || REC) {
      for (const el of document.querySelectorAll('button, [class*="skip" i], [id*="skip" i], [aria-label*="skip" i]')) {
        const t = (el.innerText || el.getAttribute('aria-label') || '').trim();
        if (t.length > 0 && t.length < 30 && SKIP.test(t) && el.getBoundingClientRect().width > 0) { try { el.click(); } catch (e) {} }
      }
    }
  }, 500);
})();
"""

# 재생 버튼 후보를 찾아 화면 가운데로 스크롤하고 좌표를 돌려준다 (진짜 마우스 클릭용)
_CANDIDATE = r"""
(() => {
  const out = {playing: false};
  for (const v of document.querySelectorAll('video')) if (!v.paused && !v.ended && v.currentTime > 0) out.playing = true;
  const SEL = '.vjs-big-play-button,.jw-icon-display,.jw-display-icon-container,.plyr__control--overlaid,' +
    '.ytp-large-play-button,.fp-play,.mejs__overlay-button,.play-button,[class*="play-btn" i],' +
    '[class*="playbtn" i],[class*="big-play" i],[class*="play-overlay" i],[class*="playoverlay" i],' +
    'button[aria-label^="play" i],button[aria-label*="재생"],[data-testid*="play" i]';
  let best = null, score = 0;
  const take = (el, base, mw, mh) => {
    const r = el.getBoundingClientRect();
    if (r.width < mw || r.height < mh) return;
    const s = getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none' || +s.opacity === 0) return;
    const sc = base + Math.min(r.width * r.height, 2073600) / 2000;
    if (sc > score) { score = sc; best = el; }
  };
  try { document.querySelectorAll(SEL).forEach(el => take(el, 3000, 24, 24)); } catch (e) {}
  document.querySelectorAll('video').forEach(el => take(el, 2000, 120, 68));
  document.querySelectorAll('iframe').forEach(el => take(el, 1500, 200, 112));
  try { document.querySelectorAll('[class*="player" i],[id*="player" i]').forEach(el => take(el, 800, 200, 112)); } catch (e) {}
  if (!best) {
    let n = 0;
    for (const el of document.querySelectorAll('div,span,button,a,img,canvas,figure,section')) {
      if (++n > 4000) break;
      const r = el.getBoundingClientRect();
      if (r.width < 160 || r.height < 90) continue;
      if (getComputedStyle(el).cursor === 'pointer') take(el, 400, 160, 90);
    }
  }
  if (!best) return JSON.stringify(out);
  try { best.scrollIntoView({block: 'center', inline: 'center'}); } catch (e) {}
  const r = best.getBoundingClientRect();
  out.x = Math.round(r.left + r.width / 2); out.y = Math.round(r.top + r.height / 2); out.tag = best.tagName;
  return JSON.stringify(out);
})()
"""

# 진짜 클릭이 안 먹을 때의 보조: 이미 재생 중이면 건드리지 않는다
_PLAY = r"""
(() => {
  const vids = Array.from(document.querySelectorAll('video, audio'));
  if (vids.some(v => !v.paused && !v.ended)) return 0;
  let n = 0;
  const sel = ['.vjs-big-play-button', '.jw-icon-display', '.plyr__control--overlaid', '.ytp-large-play-button',
    '.fp-play', '.mejs__overlay-button', '[aria-label*="play" i]', '[aria-label*="재생"]',
    'button[class*="play" i]', 'div[class*="play-button" i]', '.play', '#play'];
  for (const s of sel) for (const el of Array.from(document.querySelectorAll(s)).slice(0, 2)) { try { el.click(); n++; } catch (e) {} }
  for (const v of vids) { try { v.muted = true; const p = v.play(); if (p && p.catch) p.catch(() => {}); } catch (e) {} }
  return n;
})()
"""

_COLLECT = r"""
(() => {
  const out = {title: document.title || '', drm: window.__vdDRM || '', srcs: [], frames: []};
  for (const v of document.querySelectorAll('video, audio, source')) {
    for (const a of ['currentSrc', 'src']) {
      const u = v[a];
      if (u && typeof u === 'string' && /^https?:/i.test(u)) out.srcs.push(u);
    }
  }
  for (const f of document.querySelectorAll('iframe')) {
    if (f.src && /^https?:/i.test(f.src)) out.frames.push(f.src);
  }
  return JSON.stringify(out);
})()
"""


def hook_script(record=False, fast=False):
    return (_HOOK.replace("__REC__", "true" if record else "false").replace("__FAST__", "true" if fast else "false")
            .replace("__RATE__", str(RECORD_RATE)).replace("__BIND__", BIND))


# ---------- 브라우저 찾기 ----------
def find_browser():
    """Edge 또는 Chrome 실행 파일 경로(첫 후보). 없으면 None."""
    b = find_browsers()
    return b[0] if b else None


def find_browsers():
    """쓸 수 있는 Edge/Chrome 실행 파일들(앞에 있을수록 먼저 시도). VD_BROWSER 환경변수가 맨 앞,
    VD_NO_SNIFF=1이면 빈 목록(깊게 찾기 끄기, 테스트·문제 해결용)."""
    if os.environ.get("VD_NO_SNIFF"):
        return []
    cands = []
    env = os.environ.get("VD_BROWSER")
    if env:
        cands.append(env)
    if sys.platform.startswith("win"):
        for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"),
                     os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            cands += [os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                      os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")]
    elif sys.platform == "darwin":
        cands += ["/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    for name in ("msedge", "microsoft-edge", "google-chrome", "google-chrome-stable", "chromium",
                 "chromium-browser", "chrome"):
        p = shutil.which(name)
        if p:
            cands.append(p)
    out = []
    for c in cands:
        if c and os.path.isfile(c) and os.path.normcase(os.path.realpath(c)) not in \
                [os.path.normcase(os.path.realpath(x)) for x in out]:
            out.append(c)
    return out


# ---------- 최소 웹소켓 클라이언트 (localhost DevTools 전용, 표준 라이브러리만) ----------
class _WS:
    def __init__(self, port, path, timeout=10):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
               f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("DevTools 연결이 끊겼습니다")
            buf += chunk
        head, self._rest = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError("DevTools 웹소켓 연결을 거부했습니다")
        self.lock = threading.Lock()

    def send(self, obj):
        data = json.dumps(obj).encode()
        hdr = bytearray([0x81])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126); hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127); hdr += struct.pack(">Q", n)
        mask = os.urandom(4)
        hdr += mask
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        with self.lock:
            self.sock.sendall(bytes(hdr) + payload)

    def _read(self, n):
        out = bytearray()
        if self._rest:
            take = self._rest[:n]; self._rest = self._rest[len(take):]; out += take
        while len(out) < n:
            chunk = self.sock.recv(min(1 << 20, n - len(out)))
            if not chunk:
                raise ConnectionError("DevTools 연결이 끊겼습니다")
            out += chunk
        return bytes(out)

    def recv(self, timeout):
        """메시지 하나(dict). timeout 안에 없으면 None."""
        self.sock.settimeout(timeout)
        try:
            b1, b2 = self._read(2)
        except socket.timeout:
            return None
        # 첫 2바이트를 받은 뒤에는 메시지 끝까지 기다린다(중간에 끊으면 스트림이 어긋남)
        self.sock.settimeout(30)
        parts = []
        while True:
            op, fin = b1 & 0x0F, b1 & 0x80
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if n > 256 * 1024 * 1024:
                raise ConnectionError("DevTools 메시지가 너무 큽니다")
            data = self._read(n)
            if op == 0x8:
                raise ConnectionError("DevTools 연결이 닫혔습니다")
            if op in (0x1, 0x2, 0x0):
                parts.append(data)
                if fin:
                    break
            b1, b2 = self._read(2)  # ping(0x9)/pong 이나 다음 조각
        return json.loads(b"".join(parts).decode("utf-8", "replace"))

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class _CDP:
    def __init__(self, ws):
        self.ws, self.next_id, self.events, self.replies = ws, 0, [], {}

    def send(self, method, params=None, session=None):
        self.next_id += 1
        msg = {"id": self.next_id, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send(msg)
        return self.next_id

    def call(self, method, params=None, session=None, timeout=10):
        mid = self.send(method, params, session)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if mid in self.replies:
                return self.replies.pop(mid)
            self.pump(max(0.05, end - time.monotonic()), until_id=mid)
        raise TimeoutError(f"DevTools 응답 없음: {method}")

    def pump(self, timeout, until_id=None):
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return
            msg = self.ws.recv(min(left, 0.5))
            if msg is None:
                continue
            if "id" in msg:
                self.replies[msg["id"]] = msg
                if len(self.replies) > 5000:  # 아무도 안 찾아가는 응답이 쌓이지 않게
                    for k in sorted(self.replies)[:2500]:
                        self.replies.pop(k, None)
                if until_id is not None and msg["id"] == until_id:
                    return
            else:
                self.events.append(msg)
                if until_id is None and len(self.events) >= 200:
                    return


# ---------- 결과 정리 ----------
def _strip_range(u):
    return _RANGE_QUERY.sub(lambda m: m.group(1), u).replace("?&", "?").rstrip("?&")


def _strip_query(u):
    return u.split("#", 1)[0].split("?", 1)[0]


def _kind(url, mime):
    path = urlparse(url).path
    mime = (mime or "").lower().split(";")[0].strip()
    if mime in _MANIFEST_MIME or re.search(r"\.(m3u8|mpd)$", path, re.I):
        return "manifest"
    if _SEGMENT_EXT.search(path) or mime in ("video/mp2t", "video/iso.segment"):
        return "segment"
    if mime.startswith(("video/", "audio/")) or _MEDIA_EXT.search(path):
        return "file"
    return None


def clean_headers(h):
    """브라우저가 실제로 보낸 요청 헤더 중 다시 보내도 되는 것만 남긴다.
    연결·압축·Range·쿠키(쿠키는 쿠키 파일로 따로)·브라우저 내부(sec-*, :authority)는 뺀다."""
    out = {}
    for k, v in (h or {}).items():
        k, v = str(k), str(v)
        lk = k.lower()
        if lk.startswith((":", "sec-")) or lk in _DROP_HDR or not _HDR_NAME.match(k):
            continue
        if len(v) > 4096 or re.search(r"[\r\n\x00]", v):
            continue
        out["-".join(p[:1].upper() + p[1:] for p in lk.split("-"))] = v
        if len(out) >= 24:
            break
    return out


def _cookie_applies(domain, host):
    d = (domain or "").lstrip(".").lower()
    host = (host or "").lower()
    return bool(d) and (host == d or host.endswith("." + d))


def _host(u):
    try:
        return (urlparse(u).hostname or "").lower()
    except Exception:
        return ""


# ---------- 브라우저 실행 ----------
class _Browser:
    def __init__(self, exe, *, visible=False, profile=None, proxy="", user_agent=None, headless="new"):
        self.exe, self.visible, self.proxy, self.user_agent = exe, visible, proxy, user_agent
        self.headless = headless
        self.own_profile = profile is None
        self.profile = profile or tempfile.mkdtemp(prefix="vd-sniff-")
        self.proc = self.ws = self.cdp = None
        self.errlog = None

    def _err_tail(self):
        """브라우저가 남긴 마지막 출력(실패 원인 진단용, 600자)."""
        try:
            self.errlog.flush()
            self.errlog.seek(0, 2)
            n = self.errlog.tell()
            self.errlog.seek(max(0, n - 4000))
            t = self.errlog.read().decode("utf-8", "replace")
        except Exception:
            return ""
        lines = [x.strip() for x in t.splitlines() if x.strip()]
        return " / ".join(lines[-6:])[-600:]

    def _fail(self, msg):
        rc = self.proc.poll() if self.proc is not None else None
        name = os.path.basename(self.exe)
        mode = "창" if self.visible else f"headless={self.headless}"
        tail = self._err_tail()
        return f"{msg} ({name}, {mode}" + (f", 종료 코드 {rc}" if rc is not None else "") + \
            (f", 출력: {tail}" if tail else "") + ")"

    def start(self, cancel_flag=None, wait=20):
        if self.proxy and "@" in (urlparse(self.proxy).netloc or ""):
            return "아이디/비밀번호가 든 프록시는 브라우저 찾기에서 쓸 수 없습니다."
        os.makedirs(self.profile, exist_ok=True)
        port_file = os.path.join(self.profile, "DevToolsActivePort")
        try:
            os.remove(port_file)  # 지난 실행이 남긴 포트 번호를 잘못 읽지 않게
        except OSError:
            pass
        feats = "Translate,MediaRouter,OptimizationHints"
        args = [self.exe, "--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
                f"--user-data-dir={self.profile}", "--no-first-run", "--no-default-browser-check",
                "--disable-sync", "--disable-default-apps", "--disable-component-update",
                "--hide-crash-restore-bubble", "--disable-background-networking"]
        if self.visible:
            args += [f"--disable-features={feats}", "--window-size=1280,900", "--new-window"]
        else:
            args += ["--headless=new" if self.headless == "new" else "--headless", "--mute-audio",
                     "--disable-gpu", "--disable-extensions",
                     "--autoplay-policy=no-user-gesture-required", "--disable-site-isolation-trials",
                     f"--disable-features={feats},IsolateOrigins,site-per-process", "--window-size=1280,800"]
        if self.user_agent:
            args.append(f"--user-agent={self.user_agent}")
        if self.proxy:
            args += [f"--proxy-server={self.proxy}", "--proxy-bypass-list=<-loopback>"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            args.append("--no-sandbox")  # 리눅스 root(테스트 환경)에서만
        args.append("about:blank")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform.startswith("win") else 0
        self.errlog = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(args, stdout=self.errlog, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, creationflags=flags)
        deadline = time.monotonic() + wait
        port = wspath = None
        while time.monotonic() < deadline:
            if cancel_flag and cancel_flag():
                return "취소됨"
            if self.proc.poll() is not None:
                if self.visible and not self.own_profile:
                    return self._fail("브라우저 창이 이미 열려 있습니다. 그 창을 닫고 다시 시도하세요.")
                return self._fail("브라우저를 시작하지 못했습니다.")
            try:
                with open(port_file, encoding="utf-8") as f:
                    lines = f.read().split()
                if len(lines) >= 2:
                    port, wspath = int(lines[0]), lines[1]
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.1)
        if not port:
            return self._fail("브라우저 디버깅 연결을 열지 못했습니다.")
        self.ws = _WS(port, wspath)
        self.cdp = _CDP(self.ws)
        return ""

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def close(self):
        if self.cdp is not None:
            try:
                self.cdp.send("Browser.close")
            except Exception:
                pass
        if self.ws is not None:
            self.ws.close()
        if self.proc is not None:
            try:
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill(); self.proc.wait(timeout=5)
                except Exception:
                    pass
        if self.errlog is not None:
            try:
                self.errlog.close()
            except Exception:
                pass
        if self.own_profile:
            for _ in range(10):
                try:
                    shutil.rmtree(self.profile)
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    time.sleep(0.3)  # 윈도우: 브라우저가 파일을 잠깐 더 잡고 있다


# ---------- 페이지 지켜보기 ----------
class _Watch:
    """페이지·iframe·워커의 네트워크와 플레이어 활동을 모은다."""

    def __init__(self, br, mode, log=None):
        self.br, self.cdp, self.mode, self.log = br, br.cdp, mode, log
        self.inject = hook_script(record=(mode == "record"), fast=(mode == "sniff"))
        self.sessions = {}          # sessionId -> {"type", "tid", "url"}
        self.main_sid = self.main_tid = None
        self.pages = set()          # 열려 있는 페이지 target
        self.pages_seen = False
        self.reqs = {}              # (sid, requestId) -> {"url", "headers", "extra"}
        self.found = {}             # key -> item
        self.new_keys = []
        self.body_wait = {}         # (sid, rid) -> (url, mime)
        self.body_pending = {}      # message id -> (sid, rid, url, mime)
        self.body_checks = 0
        self.variants = set()       # 대표 재생목록(master)이 가리키는 화질별 재생목록 → 목록에서 숨김
        self.variant_of = {}        # 화질별 재생목록 → 대표 재생목록
        self.durations = {}         # 주소(쿼리 뺌) → 길이(초): 재생목록 내용·영상 요소에서
        self.ad_urls = set()        # VAST 광고 응답에 적힌 광고 영상 주소
        self.page_url = ""
        self.doc_urls = {}          # page sid -> 지금 문서 주소
        self.frames = set()
        self.drm = ""
        self.sbs = {}               # sb id -> {"ms", "mime", "bytes"}
        self.mse_bytes = 0
        self.mse_first = None
        self.eos = set()
        self.videos = {}            # 재생 상태 (frame:index) -> dict
        self.loaded = False
        self.on_data = None         # 녹화용
        self.on_data_err = None
        self.contexts = {}          # sessionId -> {기본 실행 컨텍스트 id}
        self.segments = 0

    # --- 연결 ---
    def setup(self, timeout=8):
        self.cdp.call("Target.setDiscoverTargets", {"discover": True})
        self.cdp.call("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True,
                                                "flatten": True})
        end = time.monotonic() + timeout
        while self.main_sid is None and time.monotonic() < end:
            self.step(0.2)
        if self.main_sid is None:
            raise ConnectionError("브라우저 페이지에 연결하지 못했습니다")

    def _on_attach(self, prm):
        sid = prm.get("sessionId")
        info = prm.get("targetInfo") or {}
        typ, tid = info.get("type"), info.get("targetId")
        if not sid:
            return
        s = lambda m, p=None: self.cdp.send(m, p or {}, session=sid)
        if typ == "page":
            if self.main_sid is None:
                self.main_sid, self.main_tid = sid, tid
            elif self.mode != "visible":
                # 클릭으로 뜬 광고 팝업은 닫는다(화면 없는 모드)
                self.cdp.send("Target.closeTarget", {"targetId": tid})
                return
            self.pages.add(tid)
            self.pages_seen = True
        self.sessions[sid] = {"type": typ, "tid": tid, "url": info.get("url", "")}
        if typ in ("page", "iframe"):
            s("Runtime.addBinding", {"name": BIND})
            s("Page.enable")
            s("Page.addScriptToEvaluateOnNewDocument", {"source": self.inject})
            s("Runtime.enable")
        if typ in ("page", "iframe", "worker", "service_worker", "shared_worker"):
            s("Network.enable", {"maxTotalBufferSize": 64 * 1024 * 1024, "maxResourceBufferSize": 4 * 1024 * 1024})
        if typ in ("page", "iframe", "worker"):
            s("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True})
        s("Runtime.runIfWaitingForDebugger")

    def navigate(self, url):
        self.page_url = url
        self.cdp.send("Page.navigate", {"url": url}, session=self.main_sid)

    def open_tab(self, url):
        """보이는 창: 새 탭으로 연다(주소창이 아니라 페이지에 입력 초점이 가도록). 처음 빈 탭은 닫는다."""
        old = self.main_tid
        self.page_url = url
        tid = ((self.cdp.call("Target.createTarget", {"url": url}).get("result") or {}).get("targetId"))
        end = time.monotonic() + 8
        while time.monotonic() < end:
            hit = [sid for sid, v in self.sessions.items() if v.get("tid") == tid]
            if hit:
                self.main_sid, self.main_tid = hit[0], tid
                break
            self.step(0.2)
        if old and self.main_tid != old:
            self.cdp.send("Target.closeTarget", {"targetId": old})
        else:
            self.navigate(url)

    # --- 이벤트 ---
    def step(self, t):
        self.cdp.pump(t)
        evs, self.cdp.events = self.cdp.events, []
        for ev in evs:
            try:
                self.handle(ev)
            except Exception as e:  # 이벤트 하나가 깨져도 전체는 계속
                if self.log:
                    self.log(f"sniff 이벤트 처리 오류: {type(e).__name__}: {e}")
        for mid in [m for m in self.body_pending if m in self.cdp.replies]:
            self._on_body(self.body_pending.pop(mid), self.cdp.replies.pop(mid))

    def handle(self, ev):
        m, p, sid = ev.get("method"), ev.get("params") or {}, ev.get("sessionId")
        if m == "Target.attachedToTarget":
            self._on_attach(p)
        elif m == "Target.detachedFromTarget":
            self.sessions.pop(p.get("sessionId"), None)
        elif m == "Target.targetDestroyed":
            self.pages.discard(p.get("targetId"))
        elif m == "Network.requestWillBeSent":
            rq = p.get("request") or {}
            r = self.reqs.setdefault((sid, p.get("requestId")), {})
            r["url"], r["headers"] = rq.get("url", ""), rq.get("headers") or {}
            if len(self.reqs) > 20000:
                for k in list(self.reqs)[:10000]:
                    self.reqs.pop(k, None)
        elif m == "Network.requestWillBeSentExtraInfo":
            self.reqs.setdefault((sid, p.get("requestId")), {})["extra"] = p.get("headers") or {}
        elif m == "Network.responseReceived":
            self._on_response(sid, p)
        elif m == "Network.loadingFinished":
            k = (sid, p.get("requestId"))
            if k in self.body_wait:
                u, mime = self.body_wait.pop(k)
                if (p.get("encodedDataLength") or 0) <= _BODY_MAX * 2 and self.body_checks < _BODY_CHECKS_MAX:
                    self.body_checks += 1
                    mid = self.cdp.send("Network.getResponseBody", {"requestId": k[1]}, session=sid)
                    self.body_pending[mid] = (sid, k[1], u, mime)
        elif m == "Network.loadingFailed":
            self.body_wait.pop((sid, p.get("requestId")), None)
        elif m == "Runtime.bindingCalled":
            if p.get("name") == BIND:
                self._on_bind(p.get("payload") or "")
        elif m == "Runtime.executionContextCreated":
            c = p.get("context") or {}
            if (c.get("auxData") or {}).get("isDefault"):
                self.contexts.setdefault(sid, set()).add(c.get("id"))
        elif m == "Runtime.executionContextDestroyed":
            self.contexts.get(sid, set()).discard(p.get("executionContextId"))
        elif m == "Runtime.executionContextsCleared":
            self.contexts.pop(sid, None)
        elif m == "Page.loadEventFired":
            if sid == self.main_sid:
                self.loaded = True
        elif m == "Page.javascriptDialogOpening":
            if self.mode != "visible":
                self.cdp.send("Page.handleJavaScriptDialog", {"accept": True}, session=sid)

    def _on_response(self, sid, p):
        rs = p.get("response") or {}
        u = rs.get("url") or ""
        if not u.startswith(("http://", "https://")):
            return
        st = self.sessions.get(sid) or {}
        typ, rid = p.get("type"), p.get("requestId")
        mime = (rs.get("mimeType") or "").lower().split(";")[0].strip()
        status = rs.get("status") or 0
        if typ == "Document":
            if st.get("type") == "page" and p.get("frameId") == st.get("tid"):
                self.doc_urls[sid] = u
                if sid == self.main_sid:
                    self.page_url = u
            else:
                self.frames.add(u)
            return
        kind = _kind(u, mime)
        if kind == "segment":
            self.segments += 1
            return
        if kind is None:
            if typ in ("XHR", "Fetch", "Other") and mime in _BODY_MIME and status < 400:
                self.body_wait[(sid, rid)] = (u, mime)
            return
        if status >= 400:
            return
        if kind == "manifest" and self.body_checks < _BODY_CHECKS_MAX and ".mpd" not in urlparse(u).path.lower() \
                and "dash" not in mime:
            self.body_wait[(sid, rid)] = (u, mime)
        size = None
        for k, v in (rs.get("headers") or {}).items():
            lk = str(k).lower()
            if lk == "content-range" and "/" in str(v):
                tail = str(v).rsplit("/", 1)[1]
                size = int(tail) if tail.isdigit() else size
            elif lk == "content-length" and size is None and str(v).isdigit():
                size = int(v)
        self._add(u, kind, mime, size, sid, rid, "network", status)

    def _add(self, u, kind, mime, size, sid, rid, source, status=None):
        key = _strip_range(u)
        it = self.found.get(key)
        if it is None:
            if len(self.found) >= 200:
                return
            self.found[key] = {"url": key if kind == "file" else u, "kind": kind, "mime": mime,
                               "size": size, "status": status, "source": source, "_req": (sid, rid)}
            self.new_keys.append(key)
        elif size and not it.get("size"):
            it["size"] = size

    def _on_body(self, ctx, rep):
        sid, rid, u, mime = ctx
        res = rep.get("result") or {}
        body = res.get("body") or ""
        if res.get("base64Encoded"):
            try:
                body = base64.b64decode(body[: _BODY_MAX * 2])[:_BODY_MAX].decode("utf-8", "replace")
            except Exception:
                return
        t = body[:_BODY_MAX].lstrip("\ufeff \r\n\t")
        if t.startswith("#EXTM3U"):
            self._add(u, "manifest", "application/vnd.apple.mpegurl", None, sid, rid,
                      "network" if _kind(u, mime) == "manifest" else "api")
            if "#EXTINF" in t:
                try:
                    secs = sum(float(x) for x in re.findall(r"#EXTINF:\s*([0-9.]+)", t[:_BODY_MAX]))
                    if secs > 0:
                        self.durations[_strip_query(u)] = secs
                except ValueError:
                    pass
            if "#EXT-X-STREAM-INF" in t or "#EXT-X-MEDIA:" in t:
                from urllib.parse import urljoin
                for line in t.splitlines():
                    line = line.strip()
                    uri = None
                    if line and not line.startswith("#"):
                        uri = line
                    elif line.startswith("#EXT-X-MEDIA:") and 'URI="' in line:
                        uri = line.split('URI="', 1)[1].split('"', 1)[0]
                    if uri and len(self.variants) < 500:
                        self.variants.add(_strip_query(urljoin(u, uri)))
                        self.variant_of[_strip_query(urljoin(u, uri))] = _strip_query(u)
        elif "<VAST" in t[:3000] or "<VMAP" in t[:3000]:
            for m in _VAST_MEDIA.findall(t)[:20]:
                self.ad_urls.add(_strip_query(m.strip()))
        elif "<MPD" in t[:3000]:
            self._add(u, "manifest", "application/dash+xml", None, sid, rid, "api")
        elif t[:1] in "{[":
            for cand in _URL_IN_TEXT.findall(t.replace("\\/", "/").replace("\\u0026", "&"))[:20]:
                k = _kind(cand, "")
                if k in ("manifest", "file"):
                    self._add(cand, k, "", None, sid, rid, "json")

    def _on_bind(self, payload):
        if len(payload) > 8 * 1024 * 1024:
            return
        try:
            o = json.loads(payload)
        except ValueError:
            return
        if not isinstance(o, dict):
            return
        t = o.get("t")
        if t == "d":
            if self.on_data and not self.drm:
                self.on_data(o)
        elif t == "derr":
            if self.on_data_err:
                self.on_data_err(o)
        elif t == "p":
            if len(self.videos) < 50 or o.get("v") in self.videos:
                o["at"] = time.monotonic()
                self.videos[str(o.get("v"))[:40]] = o
            src = o.get("src")
            dur = o.get("dur")
            if isinstance(src, str) and src.startswith(("http://", "https://")) and isinstance(dur, (int, float)) \
                    and dur > 0 and len(self.durations) < 500:
                self.durations[_strip_query(src)] = float(dur)
        elif t == "ab":
            sb = str(o.get("sb"))[:40]
            n = o.get("n") if isinstance(o.get("n"), (int, float)) else 0
            if sb in self.sbs or len(self.sbs) < 50:
                rec = self.sbs.setdefault(sb, {"ms": str(o.get("ms"))[:40], "mime": "", "bytes": 0})
                self.mse_bytes += max(0, n - rec["bytes"])
                rec["bytes"] = max(rec["bytes"], n)
                self.mse_first = self.mse_first or time.monotonic()
        elif t == "sb":
            sb = str(o.get("sb"))[:40]
            if len(self.sbs) < 50:
                self.sbs.setdefault(sb, {"ms": str(o.get("ms"))[:40], "mime": "", "bytes": 0})["mime"] = \
                    str(o.get("mime"))[:120]
        elif t == "eos":
            self.eos.add(str(o.get("ms"))[:40])
        elif t == "eme":
            self.drm = self.drm or (str(o.get("ks")) or "EME")[:80]

    # --- 재생 시키기 ---
    def evaluate(self, expr, timeout=5):
        rep = self.cdp.call("Runtime.evaluate", {"expression": expr, "returnByValue": True},
                            session=self.main_sid, timeout=timeout)
        return ((rep.get("result") or {}).get("result") or {}).get("value")

    def click_play(self, attempt):
        """진짜 마우스 클릭(isTrusted)으로 재생을 누른다. 두 번째부터는 스크립트 재생도 같이."""
        try:
            raw = self.evaluate(_CANDIDATE)
            c = json.loads(raw) if isinstance(raw, str) else {}
        except Exception:
            c = {}
        if c.get("playing"):
            return
        if attempt >= 2 and c.get("x") is None:
            c["x"], c["y"] = 640, 400  # 마지막: 화면 가운데
        if c.get("x") is not None:
            x, y = float(c["x"]), float(c["y"])
            for typ in ("mouseMoved", "mousePressed", "mouseReleased"):
                self.cdp.send("Input.dispatchMouseEvent",
                              {"type": typ, "x": x, "y": y, "button": "none" if typ == "mouseMoved" else "left",
                               "clickCount": 0 if typ == "mouseMoved" else 1}, session=self.main_sid)
        if attempt >= 1:
            self.cdp.send("Runtime.evaluate", {"expression": _PLAY}, session=self.main_sid)

    def everywhere(self, expr):
        """모든 프레임(교차 출처 iframe 포함)의 페이지 컨텍스트에서 실행한다(응답은 기다리지 않음)."""
        for sid, ids in list(self.contexts.items()):
            for cid in list(ids)[:20]:
                self.cdp.send("Runtime.evaluate", {"expression": expr, "contextId": cid}, session=sid)

    def duration_of(self, url):
        k = _strip_query(url)
        d = self.durations.get(k)
        if d is None:  # 대표 재생목록: 화질별 재생목록 중 가장 긴 것
            vs = [self.durations[v] for v, m in self.variant_of.items() if m == k and v in self.durations]
            d = max(vs) if vs else None
        return d

    def is_ad(self, url):
        return bool(_AD_URL.search(url)) or _strip_query(url) in self.ad_urls

    def has_main(self):
        """광고·짧은 영상이 아닌 본 영상 후보를 찾았는지."""
        for it in self.found.values():
            if it["kind"] not in ("manifest", "file") or self.is_ad(it["url"]):
                continue
            if it["kind"] == "manifest" and _strip_query(it["url"]) in self.variants:
                continue
            d = self.duration_of(it["url"])
            if d is None or d >= SHORT_SECONDS:
                return True
        return False

    def media_active(self):
        return self.has_main() or self.mse_bytes > 0

    def main_video(self, blob_only=False):
        """가장 긴(대표) 영상의 재생 상태."""
        best = None
        for v in self.videos.values():
            if blob_only and not v.get("blob"):
                continue
            if best is None or (v.get("dur") or 0) > (best.get("dur") or 0):
                best = v
        return best

    # --- 마무리 ---
    def cookies(self, hosts):
        try:
            rep = self.cdp.call("Storage.getCookies", {}, timeout=5)
        except Exception:
            return None
        out = []
        for c in (rep.get("result") or {}).get("cookies") or []:
            if any(_cookie_applies(c.get("domain"), h) for h in hosts):
                out.append({k: c.get(k) for k in ("name", "value", "domain", "path", "expires",
                                                    "secure", "httpOnly", "session")})
        return out[:300]

    def user_agent(self):
        for r in self.reqs.values():
            for h in (r.get("extra"), r.get("headers")):
                for k, v in (h or {}).items():
                    if str(k).lower() == "user-agent" and v:
                        return str(v)[:512]
        try:
            return str(((self.cdp.call("Browser.getVersion", {}, timeout=5).get("result") or {})
                        .get("userAgent")) or "")[:512]
        except Exception:
            return ""

    def take_new(self):
        out = [self.public(self.found[k]) for k in self.new_keys if k in self.found]
        self.new_keys = []
        return out

    def public(self, it):
        r = self.reqs.get(it.get("_req")) or {}
        hdr = dict(r.get("headers") or {})
        hdr.update(r.get("extra") or {})
        h = clean_headers(hdr)
        ref = h.get("Referer") or self.page_url
        d = self.duration_of(it["url"])
        return {"url": it["url"], "kind": it["kind"], "mime": it.get("mime") or "", "size": it.get("size"),
                "status": it.get("status"), "source": it.get("source"), "referer": ref, "headers": h,
                "duration": round(d, 1) if d else None, "ad": self.is_ad(it["url"])}

    def finish(self, result, cookie_snapshot=None):
        data = {}
        if self.main_sid and self.br.alive():
            try:
                raw = self.evaluate(_COLLECT)
                data = json.loads(raw) if isinstance(raw, str) else {}
            except Exception:
                data = {}
        result["title"] = str(data.get("title") or result.get("title") or "")[:300]
        result["drm"] = self.drm or str(data.get("drm") or "")
        self.frames.update(f for f in data.get("frames") or [] if isinstance(f, str))
        result["frames"] = sorted(self.frames)[:20]
        result["final_url"] = self.page_url or result.get("final_url")
        for u in data.get("srcs") or []:
            if isinstance(u, str) and u.startswith(("http://", "https://")) and _kind(u, "") in ("file", "manifest"):
                self._add(u, _kind(u, ""), "", None, self.main_sid, None, "element")
        items = [self.public(it) for it in self.found.values() if it["kind"] in ("manifest", "file")
                 and not (it["kind"] == "manifest" and _strip_query(it["url"]) in self.variants)]
        # 본 영상(긴 것)이 따로 있으면 짧은 영상·작은 파일은 광고로 본다
        longest = max([it["duration"] or 0 for it in items] or [0])
        biggest = max([it["size"] or 0 for it in items if it["kind"] == "file"] or [0])
        for it in items:
            if longest >= 60 and it["duration"] is not None and it["duration"] < SHORT_SECONDS:
                it["ad"] = True
            if it["kind"] == "file" and it["size"] and biggest >= 20 * 1024 * 1024 and it["size"] < 3 * 1024 * 1024:
                it["ad"] = True
        # 광고 아닌 것 → 긴 것(길이 모르면 긴 쪽으로) → 재생목록(부른 순서) → 큰 파일
        items.sort(key=lambda it: (it["ad"], it["duration"] is not None and it["duration"] < SHORT_SECONDS,
                                   0 if it["kind"] == "manifest" else 1, -(it["duration"] or 0),
                                   -(it.get("size") or 0)))
        result["items"] = items[:50]
        hosts = {_host(result["final_url"] or "")} | {_host(f) for f in self.frames} | \
                {_host(it["url"]) for it in items}
        hosts.discard("")
        ck = self.cookies(hosts) if self.br.alive() else None
        result["cookies"] = ck if ck is not None else (cookie_snapshot or [])
        result["user_agent"] = self.user_agent() if self.br.alive() else result.get("user_agent", "")
        main_ms = None
        if self.sbs:
            by_ms = {}
            for sb in self.sbs.values():
                by_ms[sb["ms"]] = by_ms.get(sb["ms"], 0) + sb["bytes"]
            main_ms = max(by_ms, key=by_ms.get)
        result["mse"] = {"bytes": self.mse_bytes, "buffers": len(self.sbs),
                         "mimes": sorted({v["mime"] for v in self.sbs.values() if v["mime"]})[:6],
                         "segments": self.segments, "main": main_ms}
        result["recordable"] = bool(self.mse_bytes) and not result["drm"]
        if result["drm"] and not result["items"] and not result.get("error"):
            result["error"] = "DRM으로 보호된 영상이라 받을 수 없습니다."
        if not result["items"] and not result.get("error"):
            if result["recordable"]:
                result["error"] = "영상 주소는 숨겨져 있지만 재생은 됩니다. 재생 녹화로 받을 수 있습니다."
            else:
                result["error"] = "브라우저로 열어 봤지만 재생되는 영상 주소를 찾지 못했습니다."


def _empty(url):
    return {"items": [], "title": "", "drm": "", "error": "", "frames": [], "final_url": url,
            "cookies": [], "user_agent": "", "mse": {}, "recordable": False}


def _launch(result, browser, cancel_flag=None, log=None, **kw):
    """브라우저를 띄운다. 첫 후보가 바로 꺼지면 다른 방식(예전 headless)·다른 브라우저(Edge↔Chrome)로
    다시 시도한다(최대 4번). 성공하면 _Browser, 모두 실패하면 None(이유는 result["error"])."""
    exes = [browser] if browser else find_browsers()
    if os.environ.get("VD_NO_SNIFF"):
        exes = []
    if not exes:
        result["error"] = "브라우저(Edge/Chrome)를 찾지 못해 깊게 찾기를 할 수 없습니다."
        return None
    modes = [None] if kw.get("visible") else ["new", "old"]
    tries, errs = 0, []
    for exe in exes:
        for mode in modes:
            if tries >= 4:
                break
            tries += 1
            br = _Browser(exe, headless=mode or "new", **kw)
            err = br.start(cancel_flag, wait=20 if tries == 1 else 12)
            if not err:
                if errs and log:
                    log("브라우저 시작: 앞의 시도 실패 → " + os.path.basename(exe)
                        + ("" if kw.get("visible") else f" (headless={mode})") + "로 성공. " + " | ".join(errs))
                return br
            br.close()
            errs.append(err)
            if log:
                log(f"브라우저 시작 실패: {err}")
            if err == "취소됨" or "프록시" in err or "이미 열려" in err:
                result["error"] = err
                return None
    result["error"] = " | ".join(errs)[:1500] or "브라우저를 시작하지 못했습니다."
    return None


def _drive_play(w, start, state):
    """재생 버튼 누르기 일정: 페이지가 뜨면 0.8초 뒤, 안 뜨면 8초 뒤부터 최대 3번(3.5초 간격)."""
    now = time.monotonic()
    if state.get("next") is None:
        if w.loaded:
            state["next"] = now + 0.8
        elif now - start > 8:
            state["next"] = now
    if state.get("next") is not None and now >= state["next"] and state.get("n", 0) < 3:
        if not w.media_active():
            w.click_play(state.get("n", 0))
        state["first"] = state.get("first") or now
        state["n"] = state.get("n", 0) + 1
        state["next"] = now + 3.5


def sniff(url, timeout=25, proxy="", user_agent=DEFAULT_UA, cancel_flag=None, browser=None, log=None, profile=None):
    """화면 없는 브라우저로 페이지를 열어 미디어 요청을 모은다.

    반환: {"items": [{"url", "kind", "mime", "size", "referer", "headers", "source"}], "title", "drm",
           "error", "frames", "final_url", "cookies", "user_agent", "mse", "recordable"}
    error가 있으면 찾지 못한 이유(사람용 문장). recordable이면 record()로 받을 수 있다."""
    result = _empty(url)
    br = _launch(result, browser, cancel_flag, log, proxy=proxy, user_agent=user_agent, profile=profile)
    if br is None:
        return result
    try:
        w = _Watch(br, "sniff", log)
        w.setup()
        w.navigate(url)
        start = time.monotonic()
        play = {}
        last_new, seen = start, 0
        while True:
            if cancel_flag and cancel_flag():
                result["error"] = "취소됨"
                break
            now = time.monotonic()
            if now - start > timeout:
                break
            w.step(0.25)
            _drive_play(w, start, play)
            if len(w.found) != seen:
                seen, last_new = len(w.found), now
            first = play.get("first")
            if first is None:
                continue
            # 본 영상 주소를 찾았고 4초 동안 새로 나온 게 없으면 끝. 광고·짧은 영상만 찾았으면
            # 광고가 끝나고 본 영상이 나올 때까지 더 기다린다(마지막 발견 뒤 12초, 전체 시간 안에서)
            if w.found and now - last_new > 4 and not w.body_pending:
                if w.has_main() or now - last_new > 12:
                    break
            # 주소는 못 찾았지만 플레이어가 데이터를 넣고 있으면(숨긴 주소) 6초 지켜보고 끝
            if not w.found and w.mse_first and now - w.mse_first > 6:
                break
            if not w.media_active() and now - first > 12:
                break
        w.finish(result)
        return result
    except Exception as e:
        result["error"] = f"깊게 찾기 중 오류: {type(e).__name__}: {str(e)[:120]}"
        if log:
            log(result["error"])
        return result
    finally:
        br.close()


def browse(url, profile, *, proxy="", on_found=None, on_status=None, stop_flag=None, browser=None,
           log=None, max_seconds=1800):
    """보이는 브라우저 창으로 페이지를 연다. 사용자가 사람 확인·로그인·재생을 직접 하는 동안
    영상 주소를 모은다. 창을 닫거나 stop_flag()가 참이면 끝난다. 반환 모양은 sniff()와 같고
    "profile"(record에 넘길 프로필)이 더 있다."""
    result = _empty(url)
    result["profile"] = profile
    br = _launch(result, browser, stop_flag, log, visible=True, profile=profile, proxy=proxy)
    snap = None
    if br is None:
        return result
    try:
        w = _Watch(br, "visible", log)
        w.setup()
        w.open_tab(url)
        if on_status:
            on_status("브라우저 창에서 영상을 재생하세요. 사람 확인이나 로그인이 나오면 직접 통과하면 됩니다.")
        start = last_snap = time.monotonic()
        while True:
            now = time.monotonic()
            if stop_flag and stop_flag():
                break
            if now - start > max_seconds:
                break
            if not br.alive() or (w.pages_seen and not w.pages):
                break
            try:
                w.step(0.3)
            except (ConnectionError, OSError):
                break  # 사용자가 창을 닫았다
            new = w.take_new()
            if new and on_found:
                for it in new:
                    on_found(it)
            if new or (now - last_snap > 3 and (w.found or w.mse_bytes)):
                last_snap = now
                hosts = {_host(w.page_url)} | {_host(f) for f in w.frames} | \
                        {_host(it["url"]) for it in w.found.values()}
                hosts.discard("")
                c = w.cookies(hosts)
                if c is not None:
                    snap = c
                    result["user_agent"] = result["user_agent"] or w.user_agent()
        w.finish(result, snap)
        return result
    except Exception as e:
        result["error"] = f"브라우저 창 찾기 중 오류: {type(e).__name__}: {str(e)[:120]}"
        if log:
            log(result["error"])
        return result
    finally:
        br.close()


# ---------- 재생 녹화 ----------
class _Recorder:
    """페이지가 SourceBuffer에 넣는 데이터를 순서대로 파일에 적는다."""

    def __init__(self, workdir):
        self.dir = workdir
        os.makedirs(workdir, exist_ok=True)
        self.sbs = {}
        self.last_data = 0.0
        self.total = 0
        self.overflow = False
        self.live = {}   # sb -> mserec.LiveTrack (MP4일 때)
        self.enc = False

    def _sb(self, key, ms=None, mime=None):
        st = self.sbs.get(key)
        if st is None:
            if len(self.sbs) >= 32:
                return None
            n = len(self.sbs) + 1
            path = os.path.join(self.dir, f"track{n}.bin")
            st = {"n": n, "ms": ms, "mime": mime or "", "path": path, "f": open(path, "wb"),
                  "next": 1, "hold": {}, "parts": {}, "index": [], "off": 0}
            self.sbs[key] = st
        if mime and not st["mime"]:
            st["mime"] = mime
        if ms and not st["ms"]:
            st["ms"] = ms
        return st

    def meta(self, sb, ms, mime):
        self._sb(str(sb)[:40], str(ms)[:40], str(mime)[:120])

    def feed(self, o):
        try:
            seq, part, parts = int(o.get("seq")), int(o.get("part")), int(o.get("parts"))
        except (TypeError, ValueError):
            return
        if seq < 1 or not (0 <= part < parts <= 4096):
            return
        st = self._sb(str(o.get("sb"))[:40], str(o.get("ms"))[:40])
        if st is None or seq < st["next"]:
            return
        buf = st["parts"].setdefault(seq, [None] * parts)
        if len(buf) != parts:
            return
        buf[part] = o.get("b64") or ""
        self.last_data = time.monotonic()
        if any(x is None for x in buf):
            return
        del st["parts"][seq]
        try:
            data = base64.b64decode("".join(buf))
        except Exception:
            data = b""
        tso = o.get("tso") if isinstance(o.get("tso"), (int, float)) else 0
        st["hold"][seq] = (data, float(tso))
        self._flush(st)

    def skip(self, o):
        try:
            seq = int(o.get("seq"))
        except (TypeError, ValueError):
            return
        st = self.sbs.get(str(o.get("sb"))[:40])
        if st and seq >= st["next"]:
            st["hold"][seq] = (b"", 0.0)
            self._flush(st)

    def _flush(self, st, force=False):
        while st["hold"]:
            if st["next"] not in st["hold"]:
                if not force:
                    return
                st["next"] = min(st["hold"])  # 끝낼 때: 빠진 조각은 건너뛴다
            data, tso = st["hold"].pop(st["next"])
            if data:
                if self.total + len(data) > MAX_RECORD_BYTES:
                    self.overflow = True
                    return
                st["f"].write(data)
                self._analyze(st, data, tso)
                st["index"].append([st["off"], len(data), tso])
                st["off"] += len(data)
                self.total += len(data)
            st["next"] += 1

    def _analyze(self, st, data, tso):
        if "mp4" not in st["mime"].lower() and data[4:8] not in (b"ftyp", b"moov", b"moof", b"styp"):
            return
        try:
            import mserec
        except Exception:
            return
        lt = self.live.get(st["n"])
        if lt is None:
            lt = self.live[st["n"]] = mserec.LiveTrack()
        lt.feed(data, tso, time.monotonic())
        self.enc = self.enc or lt.enc

    def low_ranges(self, ms, settle=1.5):
        """메인 MediaSource에서 '가장 좋은 화질이 아닌' 시간 구간. 화질이 오른 지 settle초 지나야 본다."""
        out = []
        now = time.monotonic()
        for st in self.sbs.values():
            lt = self.live.get(st["n"])
            if st["ms"] != ms or not lt or not lt.best_since or now - lt.best_since < settle:
                continue
            r = lt.low_range()
            if r:
                out.append(r)
        if not out:
            return None
        return min(a for a, _ in out), max(b for _, b in out)

    def pending(self):
        return sum(len(st["hold"]) + len(st["parts"]) for st in self.sbs.values())

    def close(self, keep=True):
        tracks = []
        for st in self.sbs.values():
            self._flush(st, force=True)
            st["f"].close()
            if not keep or not st["off"]:
                try:
                    os.remove(st["path"])
                except OSError:
                    pass
                continue
            tracks.append({"n": st["n"], "ms": st["ms"], "mime": st["mime"], "path": st["path"],
                           "index": st["index"], "bytes": st["off"]})
        return tracks


def record(url, workdir, *, profile=None, user_agent=None, proxy="", cancel_flag=None, on_progress=None,
           on_status=None, browser=None, log=None, max_seconds=6 * 3600, start_timeout=40):
    """페이지를 화면 없이 열어 재생시키고, 플레이어가 디코더에 넣는 데이터를 받아 적는다.

    반환: {"tracks": [{"n", "ms", "mime", "path", "index": [[offset, len, tso]], "bytes"}],
           "main_ms", "title", "duration", "complete", "drm", "error"}
    DRM(EME)을 쓰면 즉시 멈추고 적은 것을 지운다."""
    result = {"tracks": [], "main_ms": None, "title": "", "duration": None, "complete": False,
              "drm": "", "error": ""}
    br = _launch(result, browser, cancel_flag, log, profile=profile, proxy=proxy,
                 user_agent=user_agent or DEFAULT_UA)
    if br is None:
        return result
    rec = _Recorder(workdir)
    keep = False
    try:
        w = _Watch(br, "record", log)
        w.on_data = rec.feed
        w.on_data_err = rec.skip
        w.setup()
        w.navigate(url)
        start = time.monotonic()
        play = {}
        last_move = start
        last_cur = None
        ended_at = None
        patches, last_patch = 0, 0.0
        patch_pending = reached_end = False
        short_end, short_clicked = None, False

        def ms_main():
            return max(((st["ms"], st["off"]) for st in rec.sbs.values()), key=lambda x: x[1], default=(None, 0))[0]
        while True:
            now = time.monotonic()
            if cancel_flag and cancel_flag():
                result["error"] = "취소됨"
                break
            w.step(0.2)
            for sb, info in w.sbs.items():
                if info.get("mime"):
                    rec.meta(sb, info["ms"], info["mime"])
            if w.drm:
                result["drm"] = w.drm
                result["error"] = "DRM으로 보호된 영상이라 녹화할 수 없습니다."
                break
            if rec.enc:
                result["drm"] = "encrypted"
                result["error"] = "DRM으로 보호된 영상이라 녹화할 수 없습니다."
                break
            if rec.overflow:
                result["error"] = "녹화 용량이 너무 커서 멈췄습니다."
                break
            if not rec.total:
                _drive_play(w, start, play)
                if now - start > start_timeout:
                    result["error"] = "재생이 시작되지 않아 녹화하지 못했습니다."
                    break
                continue
            # 플레이어가 낮은 화질로 시작했다가 올렸으면, 재생 중일 때 낮은 화질 구간을 지금 화질로
            # 다시 받게 한다(되감기). 끝난 뒤에는 하지 않는다(플레이어마다 끝난 뒤 동작이 다름).
            v = w.main_video(blob_only=True)
            playing_end = bool(v and v.get("ended")) or (ms_main() in w.eos)
            if patch_pending and (not rec.low_ranges(ms_main(), settle=0) or now - last_patch > 12):
                if rec.low_ranges(ms_main(), settle=0):
                    patches = 99   # 이 플레이어에는 안 통한다: 더 하지 않고 나중에 다시 인코딩
                    if log:
                        log("재생 녹화: 다시 받기가 반영되지 않아 화질 맞추기는 인코딩으로 합니다")
                patch_pending = False
            if patches < 3 and not patch_pending and now - last_patch > 3 and not playing_end:
                ms = ms_main()
                lr = rec.low_ranges(ms, settle=0.5) if ms else None
                if lr:
                    patches += 1
                    last_patch = now
                    patch_pending = True
                    ended_at = None
                    w.eos.clear()          # 다시 받은 뒤 플레이어가 끝을 다시 알린다
                    w.videos.clear()       # 되감기 전의 '끝남' 상태를 쓰지 않게
                    if log:
                        log(f"재생 녹화: {lr[0]:.1f}~{lr[1]:.1f}초를 높은 화질로 다시 받기 ({patches})")
                    w.everywhere(f"window.__vdPatch && window.__vdPatch({json.dumps(ms)}, {lr[0]:.3f}, {lr[1]:.3f})")
                    continue
            if v:
                cur, dur = v.get("cur") or 0, v.get("dur") or 0
                if last_cur is None or abs(cur - last_cur) > 0.05:
                    last_cur, last_move = cur, now
                if dur and dur > 0:
                    result["duration"] = dur
                    if on_progress:
                        on_progress(min(cur, dur), dur)
                done = v.get("ended") or (dur > 0 and cur >= dur - 0.3) or (ms_main() in w.eos)
                if done and 0 < dur < SHORT_SECONDS:
                    # 광고일 수 있다: 끝나고 8초 안에 더 긴 영상이 나오면 그걸 녹화한다
                    short_end = short_end or now
                    if now - short_end < 8:
                        if now - short_end > 2 and not short_clicked:
                            short_clicked = True
                            w.click_play(1)
                        done = False
                if done:
                    reached_end = True
                if done and patch_pending:
                    done = False   # 되감은 구간이 다시 들어올 때까지 기다린다
                if done and ended_at is None:
                    ended_at = now
            elif ms_main() in w.eos and not patch_pending and ended_at is None:
                reached_end = True
                ended_at = now
            if reached_end and patches == 99 and not patch_pending and ended_at is None:
                ended_at = now     # 되감기가 안 통했지만 그 전에 끝까지 받았다
            if ended_at is not None and now - rec.last_data > 1.5 and not rec.pending() \
                    and not (v and v.get("pending")):
                result["complete"] = True
                break
            if ended_at is not None and now - ended_at > 30:
                result["complete"] = True  # 끝났는데 늦게 오는 데이터는 더 기다리지 않는다
                break
            if now - max(last_move, rec.last_data, last_patch) > 90:
                if reached_end:
                    result["complete"] = True
                else:
                    result["error"] = "재생이 90초 동안 멈춰 있어 받은 데까지만 저장합니다."
                break
            if now - start > max_seconds:
                result["error"] = "녹화 시간 상한에 걸려 받은 데까지만 저장합니다."
                break
        if w.drm and not result["drm"]:
            result["drm"] = w.drm
        try:
            if br.alive():
                raw = w.evaluate("document.title")
                result["title"] = str(raw or "")[:300]
        except Exception:
            pass
        by_ms = {}
        for st in rec.sbs.values():
            by_ms[st["ms"]] = by_ms.get(st["ms"], 0) + st["off"]
        result["main_ms"] = max(by_ms, key=by_ms.get) if by_ms else None
        keep = not result["drm"] and result["error"] != "취소됨"
        return result
    except Exception as e:
        result["error"] = f"재생 녹화 중 오류: {type(e).__name__}: {str(e)[:120]}"
        if log:
            log(result["error"])
        keep = rec.total > 0
        return result
    finally:
        result["tracks"] = rec.close(keep=keep)
        br.close()
