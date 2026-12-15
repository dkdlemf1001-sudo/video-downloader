"""여러 연결로 나눠 받는 HTTP 다운로더 (v2.1 속도 최적화).

yt-dlp의 HttpFD는 파일 하나를 연결 하나로 받는다. 연결마다 속도를 제한하는
CDN(대부분의 영상 사이트)에서는 연결 수만큼 빨라진다. 이 모듈은 HttpFD를
상속해, 조건이 맞을 때만 파일을 조각으로 나눠 여러 연결로 동시에 받고
아니면 원래 HttpFD 동작으로 돌아간다.

안전 규칙
- 서버가 Range(206)와 전체 크기를 정확히 돌려줄 때만 나눠 받는다. 아니면 원래 방식.
- 속도 제한(ratelimit)이 켜져 있거나 기존 단일 연결 .part가 있으면 원래 방식.
  (단일 연결 .part는 앞에서부터 이어진 데이터라 그대로 이어받는 게 맞다)
- 나눠 받는 중인 파일은 .part가 아니라 .vdpar에 쓰고, 어떤 조각을 받았는지는
  .vdpar.json에 기록한다. 구멍이 있는 파일을 HttpFD가 이어진 데이터로 오인해
  이어받는 일이 생기지 않게 이름을 분리한다.
- 취소·오류로 멈추면 .vdpar와 기록을 남겨 다음에 받은 조각부터 이어받는다.
  원격 파일 크기·ETag·Last-Modified가 바뀌었으면 처음부터 다시 받는다.
- 403/429처럼 연결 수 때문일 수 있는 거부는 받은 조각을 버리고 단일 연결로 다시 받는다.
- 진행 훅(취소 포함)은 다운로더 스레드에서만 부른다. 일꾼 스레드는 훅을 부르지 않는다.
"""
import json
import os
import queue
import threading
import time

try:
    from yt_dlp.downloader.http import HttpFD
    from yt_dlp.networking import Request
    from yt_dlp.networking.exceptions import HTTPError
    from yt_dlp.utils import parse_http_range
    from yt_dlp.utils.networking import HTTPHeaderDict
except Exception:  # yt-dlp가 없으면 이 모듈은 쓰이지 않는다 (core가 폴백만 쓴다)
    HttpFD = None

PARAM = "vd_http_connections"  # YoutubeDL params에 넣는 연결 수 (없거나 1이면 원래 HttpFD)
MIN_SPLIT_SIZE = 8 * 1024 * 1024  # 이보다 작은 파일은 나눠 받아도 이득이 없다
MAX_CHUNK = 10 * 1024 * 1024  # 요청 하나의 상한 (유튜브 등은 큰 Range를 느리게 준다)
MIN_CHUNK = 1024 * 1024
STATE_VERSION = 1


class _Fallback(Exception):
    """나눠 받기를 포기하고 원래 HttpFD로 받는다."""


class _Stop(Exception):
    pass


def _chunk_size(total, conns, hint=0):
    """조각 크기: 연결마다 일감이 4개쯤 돌아가게, 1~10MB 사이."""
    size = total // max(1, conns * 4)
    if hint:
        size = min(size, int(hint))
    return int(max(MIN_CHUNK, min(MAX_CHUNK, size)))


if HttpFD is not None:
    class ParallelHttpFD(HttpFD):
        """조건이 맞으면 여러 연결로 나눠 받는 HttpFD."""

        def real_download(self, filename, info_dict):
            conns = int(self.params.get(PARAM) or 1)
            if conns <= 1 or not self._can_split(filename, info_dict):
                return super().real_download(filename, info_dict)
            try:
                return self._split_download(filename, info_dict, min(conns, 16))
            except _Fallback as why:
                if str(why):
                    self.to_screen(f"[download] 여러 연결로 받지 않고 한 연결로 받습니다: {why}")
                return super().real_download(filename, info_dict)

        # ---------- 조건 ----------
        def _can_split(self, filename, info_dict):
            if self.params.get("ratelimit") or self.params.get("test") or filename == "-":
                return False
            if info_dict.get("request_data") or info_dict.get("is_live"):
                return False
            if info_dict.get("protocol") not in (None, "http", "https"):
                return False
            hdrs = info_dict.get("http_headers") or {}
            if any(str(k).lower() == "range" for k in hdrs):
                return False
            tmp = self.temp_name(filename)
            if tmp == filename:
                return False  # nopart: 임시 이름이 없으면 구멍 있는 파일이 완성본처럼 보인다
            if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                return False  # 단일 연결로 받던 .part는 그대로 이어받는다
            size = info_dict.get("filesize") or info_dict.get("filesize_approx")
            if isinstance(size, (int, float)) and 0 < size < MIN_SPLIT_SIZE:
                return False
            return True

        # ---------- 상태 파일 ----------
        @staticmethod
        def _load_state(path, ident):
            try:
                with open(path, encoding="utf-8") as f:
                    st = json.load(f)
                if (isinstance(st, dict) and st.get("v") == STATE_VERSION and st.get("ident") == ident
                        and isinstance(st.get("done"), list)):
                    return {int(i) for i in st["done"] if isinstance(i, int)}
            except (OSError, ValueError, TypeError):
                pass
            return None

        @staticmethod
        def _save_state(path, ident, done):
            tmp = path + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"v": STATE_VERSION, "ident": ident, "done": sorted(done)}, f)
                os.replace(tmp, path)
            except OSError:
                pass

        # ---------- 본체 ----------
        def _open(self, url, headers, ext, start, end):
            h = HTTPHeaderDict(headers)
            h["Range"] = f"bytes={start}-{end}"
            return self.ydl.urlopen(Request(url, None, h, extensions=ext))

        def _split_download(self, filename, info_dict, conns):
            url = info_dict["url"]
            headers = HTTPHeaderDict({"Accept-Encoding": "identity"}, info_dict.get("http_headers"))
            ext = {}
            target = self._get_impersonate_target(info_dict)
            if target is not None:
                ext["impersonate"] = target
            hint = (info_dict.get("downloader_options") or {}).get("http_chunk_size") or 0
            started = time.time()

            # 1) 1바이트 요청으로 Range 지원·전체 크기·식별자(ETag 등) 확인
            try:
                resp = self._open(url, headers, ext, 0, 0)
            except HTTPError as e:
                raise _Fallback(f"HTTP {e.status}") from None
            except Exception as e:  # 연결 오류는 원래 방식(재시도 포함)에 맡긴다
                raise _Fallback(type(e).__name__) from None
            try:
                rs, _re, total = parse_http_range(resp.headers.get("Content-Range"))
                ident = [total, resp.headers.get("ETag") or "", resp.headers.get("Last-Modified") or ""]
                last_modified = resp.headers.get("Last-Modified")
                ok = resp.status == 206 and rs == 0 and total
            finally:
                resp.close()
            if not ok or total < MIN_SPLIT_SIZE:
                raise _Fallback("")  # Range 미지원이거나 작은 파일: 조용히 원래 방식
            chunk = _chunk_size(total, conns, hint)
            nchunks = -(-total // chunk)
            ident.append(chunk)

            tmp = self.temp_name(filename) + ".vdpar"
            state_path = tmp + ".json"
            done = self._load_state(state_path, ident) if os.path.isfile(tmp) else None
            if done is None or os.path.getsize(tmp) != total:
                done = set()
                with open(tmp, "wb") as f:  # 크기를 미리 잡아 조각을 제자리에 쓴다
                    f.truncate(total)
            self._save_state(state_path, ident, done)
            self.report_destination(filename)
            if done:
                self.to_screen(f"[download] 받은 조각 {len(done)}/{nchunks}개부터 이어받습니다")

            # 2) 일감: 아직 안 받은 조각
            todo = queue.Queue()
            for i in range(nchunks):
                if i not in done:
                    todo.put(i)
            lock = threading.Lock()
            stop = threading.Event()
            errors = []
            got = [sum(min(chunk, total - i * chunk) for i in done)]
            base_bytes = got[0]
            _r = self.params.get("retries")
            retries = 10 if isinstance(_r, float) else int(_r or 0)  # yt-dlp는 무한을 inf로 둔다

            def fetch(i):
                s = i * chunk
                e = min(total, s + chunk) - 1
                written = 0
                r = self._open(url, headers, ext, s, e)
                try:
                    crs, cre, ctot = parse_http_range(r.headers.get("Content-Range"))
                    if r.status != 206 or crs != s or cre != e or (ctot and ctot != total):
                        raise _Fallback("서버가 요청한 구간과 다른 구간을 보냈습니다")
                    with open(tmp, "r+b") as f:
                        f.seek(s)
                        left = e - s + 1
                        while left > 0:
                            if stop.is_set():
                                raise _Stop()
                            buf = r.read(min(256 * 1024, left))
                            if not buf:
                                break
                            f.write(buf)
                            left -= len(buf)
                            written += len(buf)
                            with lock:
                                got[0] += len(buf)
                    if left:
                        raise OSError(f"조각 {i}이 {left}바이트 모자랍니다")
                except BaseException:
                    with lock:
                        got[0] -= written
                    raise
                finally:
                    r.close()

            def worker():
                while not stop.is_set():
                    try:
                        i = todo.get_nowait()
                    except queue.Empty:
                        return
                    for attempt in range(retries + 1):
                        try:
                            fetch(i)
                            with lock:
                                done.add(i)
                            break
                        except _Stop:
                            return
                        except _Fallback as e:
                            errors.append(e); stop.set(); return
                        except HTTPError as e:
                            if e.status in (401, 403, 404, 410, 416, 429):
                                errors.append(_Fallback(f"HTTP {e.status}")); stop.set(); return
                            if attempt >= retries:
                                errors.append(e); stop.set(); return
                        except Exception as e:
                            if attempt >= retries:
                                errors.append(e); stop.set(); return
                        if stop.wait(min(30, 2 ** attempt)):
                            return

            threads = [threading.Thread(target=worker, daemon=True, name=f"vd-part-{k}")
                       for k in range(max(1, min(conns, todo.qsize())))]
            for t in threads:
                t.start()

            # 3) 진행 보고(취소 확인 포함)는 이 스레드에서만
            last_save = time.monotonic()
            speed_window = [(time.monotonic(), got[0])]
            try:
                while any(t.is_alive() for t in threads):
                    time.sleep(0.25)
                    now = time.monotonic()
                    cur = got[0]
                    speed_window.append((now, cur))
                    while len(speed_window) > 2 and now - speed_window[0][0] > 5:
                        speed_window.pop(0)
                    t0, b0 = speed_window[0]
                    speed = (cur - b0) / (now - t0) if now - t0 > 0.2 and cur > b0 else None
                    self._hook_progress({
                        "status": "downloading",
                        "downloaded_bytes": cur,
                        "total_bytes": total,
                        "tmpfilename": tmp,
                        "filename": filename,
                        "eta": int((total - cur) / speed) if speed else None,
                        "speed": speed,
                        "elapsed": time.time() - started,
                        "ctx_id": info_dict.get("ctx_id"),
                    }, info_dict)
                    if now - last_save > 2:
                        with lock:
                            snapshot = set(done)
                        self._save_state(state_path, ident, snapshot)
                        last_save = now
            except BaseException:
                stop.set()
                for t in threads:
                    t.join(timeout=10)
                with lock:
                    snapshot = set(done)
                self._save_state(state_path, ident, snapshot)  # 취소: 받은 조각은 남겨 이어받는다
                raise
            for t in threads:
                t.join()

            if errors:
                with lock:
                    snapshot = set(done)
                fb = next((e for e in errors if isinstance(e, _Fallback)), None)
                if fb is not None:
                    # 연결 수 때문일 수 있는 거부: 구멍 난 파일을 지우고 한 연결로
                    for p in (tmp, state_path):
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                    raise fb
                self._save_state(state_path, ident, snapshot)
                raise errors[0]
            if len(done) != nchunks or os.path.getsize(tmp) != total:
                self._save_state(state_path, ident, set(done))
                raise OSError("일부 조각을 받지 못했습니다. 다시 시도하면 이어받습니다.")

            # 4) 완성: 이름 바꾸고 상태 파일 삭제
            self.try_rename(tmp, filename)
            try:
                os.remove(state_path)
            except OSError:
                pass
            if self.params.get("updatetime"):
                info_dict["filetime"] = self.try_utime(filename, last_modified)
            self._hook_progress({
                "downloaded_bytes": total,
                "total_bytes": total,
                "filename": filename,
                "status": "finished",
                "elapsed": time.time() - started,
                "ctx_id": info_dict.get("ctx_id"),
            }, info_dict)
            self.to_screen(f"[download] {conns}개 연결로 받았습니다 ({total / 1048576:.1f}MB, "
                           f"이어받은 양 {base_bytes / 1048576:.1f}MB)")
            return True


def install():
    """yt-dlp가 http/https 직접 파일을 이 다운로더로 받게 한다. 여러 번 불러도 된다.
    PARAM이 없는 YoutubeDL은 원래 HttpFD와 똑같이 동작한다."""
    if HttpFD is None:
        return False
    try:
        from yt_dlp import downloader as _d
        for proto in ("http", "https"):
            _d.PROTOCOL_MAP[proto] = ParallelHttpFD
        return True
    except Exception:
        return False
