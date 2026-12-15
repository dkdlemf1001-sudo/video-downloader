"""재생 녹화(sniff.record)로 받은 SourceBuffer 데이터를 영상 파일로 조립한다.

플레이어(MSE)는 보통 '조각 MP4(fMP4)'를 넣는다: [ftyp][moov] 초기화 조각 뒤에 [moof][mdat]
미디어 조각이 이어진다. 화질이 바뀌면 새 초기화 조각이 들어온다. 이 모듈은
1. 상자(box) 구조를 읽어 조각마다 시간(tfdt)·길이·화질(초기화 조각)을 알아내고,
2. MSE 규칙대로 같은 시간대에 나중에 들어온 조각이 앞의 것을 덮어쓰게 정리하고,
3. 화질이 하나면 다시 인코딩 없이 그대로(복사) 묶고, 섞여 있으면 가장 높은 해상도로 맞춰
   다시 인코딩한다(녹화 중에 낮은 화질 구간을 다시 받게 해서 대부분 복사로 끝난다).
4. 영상·음성 트랙을 ffmpeg로 합친다(시작 시각 차이 보정).
WebM·MP3·AAC·TS는 넣은 순서대로 이어 붙인다.
암호화(encv/enca, pssh, senc) 조각이면 DRM으로 보고 거부한다.
"""
import bisect
import hashlib
import os
import shutil
import struct
import subprocess
import sys


class DRMError(Exception):
    pass


def _u16(b, i):
    return struct.unpack_from(">H", b, i)[0]


def _u32(b, i):
    return struct.unpack_from(">I", b, i)[0]


def _u64(b, i):
    return struct.unpack_from(">Q", b, i)[0]


def _children(b, s, e):
    i = s
    while i + 8 <= e:
        sz, typ, hl = _u32(b, i), bytes(b[i + 4:i + 8]), 8
        if sz == 1:
            if i + 16 > e:
                return
            sz, hl = _u64(b, i + 8), 16
        elif sz == 0:
            sz = e - i
        if sz < hl or i + sz > e:
            return
        yield typ, i, sz, hl
        i += sz


def _child(b, s, e, typ):
    for t, i, sz, hl in _children(b, s, e):
        if t == typ:
            return i, sz, hl
    return None


class Init:
    """초기화 조각(moov) 정보."""

    def __init__(self):
        self.tracks = {}   # track_id -> {"timescale", "handler", "stsd_hash", "w", "h", "ddur", "codec"}
        self.raw = b""
        self.key = ()
        self.enc = False

    @property
    def area(self):
        return max([t["w"] * t["h"] for t in self.tracks.values() if t["handler"] == b"vide"] or [0])

    @property
    def main(self):
        vids = [t for t in self.tracks.values() if t["handler"] == b"vide"]
        return (vids or list(self.tracks.values()) or [None])[0]


def parse_init(b, s=0, e=None):
    """b[s:e]에서 ftyp/moov를 읽는다. moov가 없으면 None."""
    e = len(b) if e is None else e
    ftyp = b""
    for typ, i, sz, hl in _children(b, s, e):
        if typ == b"ftyp":
            ftyp = bytes(b[i:i + sz])
        elif typ == b"moov":
            ini = Init()
            ini.raw = ftyp + bytes(b[i:i + sz])
            ddur = {}
            for t2, i2, s2, h2 in _children(b, i + hl, i + sz):
                if t2 == b"pssh":
                    ini.enc = True
                elif t2 == b"mvex":
                    for t3, i3, s3, h3 in _children(b, i2 + h2, i2 + s2):
                        if t3 == b"trex" and s3 >= h3 + 16:
                            ddur[_u32(b, i3 + h3 + 4)] = _u32(b, i3 + h3 + 12)
                elif t2 == b"trak":
                    tr = _parse_trak(b, i2 + h2, i2 + s2)
                    if tr:
                        if tr.pop("enc"):
                            ini.enc = True
                        ini.tracks[tr["id"]] = tr
            for tid, tr in ini.tracks.items():
                tr["ddur"] = ddur.get(tid, 0)
            ini.key = tuple(sorted((tid, t["timescale"], t["stsd_hash"]) for tid, t in ini.tracks.items()))
            return ini
    return None


def _parse_trak(b, s, e):
    tk = _child(b, s, e, b"tkhd")
    md = _child(b, s, e, b"mdia")
    if not tk or not md:
        return None
    i, sz, hl = tk
    v = b[i + hl]
    tid = _u32(b, i + hl + (12 if v == 0 else 20))
    mi, ms_, mh = md
    mdhd = _child(b, mi + mh, mi + ms_, b"mdhd")
    hdlr = _child(b, mi + mh, mi + ms_, b"hdlr")
    if not mdhd or not hdlr:
        return None
    j, _, jh = mdhd
    ts = _u32(b, j + jh + (12 if b[j + jh] == 0 else 20))
    k, _, kh = hdlr
    handler = bytes(b[k + kh + 8:k + kh + 12])
    out = {"id": tid, "timescale": ts or 1, "handler": handler, "stsd_hash": "", "w": 0, "h": 0,
           "codec": "", "enc": False}
    minf = _child(b, mi + mh, mi + ms_, b"minf")
    if minf:
        stbl = _child(b, minf[0] + minf[2], minf[0] + minf[1], b"stbl")
        if stbl:
            stsd = _child(b, stbl[0] + stbl[2], stbl[0] + stbl[1], b"stsd")
            if stsd:
                si, ssz, sh = stsd
                out["stsd_hash"] = hashlib.sha1(bytes(b[si:si + ssz])).hexdigest()
                ent = si + sh + 8
                if ent + 8 <= si + ssz:
                    out["codec"] = bytes(b[ent + 4:ent + 8]).decode("latin1")
                    if out["codec"] in ("encv", "enca", "enct", "encs"):
                        out["enc"] = True
                    if handler == b"vide" and ent + 36 <= si + ssz:
                        out["w"], out["h"] = _u16(b, ent + 32), _u16(b, ent + 34)
    return out


def parse_moof(b, s, e, ini):
    """moof 하나 → (track_id, 시작 tick, 길이 tick, 암호화 여부). 영상 트랙을 우선한다."""
    found = []
    enc = False
    for typ, i, sz, hl in _children(b, s, e):
        if typ != b"traf":
            continue
        tid = t0 = None
        dur = 0
        ddur = 0
        for t2, i2, s2, h2 in _children(b, i + hl, i + sz):
            p = i2 + h2
            if t2 == b"tfhd" and s2 >= h2 + 8:
                fl = _u32(b, p) & 0xFFFFFF
                tid = _u32(b, p + 4)
                q = p + 8
                if fl & 0x1:
                    q += 8
                if fl & 0x2:
                    q += 4
                if fl & 0x8 and q + 4 <= i2 + s2:
                    ddur = _u32(b, q)
            elif t2 == b"tfdt" and s2 >= h2 + 8:
                t0 = _u64(b, p + 4) if b[p] == 1 else _u32(b, p + 4)
            elif t2 == b"trun" and s2 >= h2 + 8:
                fl = _u32(b, p) & 0xFFFFFF
                cnt = _u32(b, p + 4)
                q = p + 8 + (4 if fl & 0x1 else 0) + (4 if fl & 0x4 else 0)
                rec = 4 * sum(1 for bit in (0x100, 0x200, 0x400, 0x800) if fl & bit)
                if fl & 0x100 and rec and q + cnt * rec <= i2 + s2:
                    dur += sum(_u32(b, q + k * rec) for k in range(cnt))
                else:
                    dur += cnt * (ddur or ((ini.tracks.get(tid) or {}).get("ddur") if ini else 0) or 0)
            elif t2 in (b"senc", b"saiz", b"saio"):
                enc = True
        if tid is not None:
            found.append((tid, t0, dur))
    if not found:
        return None
    if ini:
        for f in found:
            tr = ini.tracks.get(f[0])
            if tr and tr["handler"] == b"vide":
                return f + (enc,)
    return found[0] + (enc,)


class Frag:
    __slots__ = ("start", "end", "t0", "t1", "key", "order")

    def __init__(self, start, end, t0, t1, key, order):
        self.start, self.end, self.t0, self.t1, self.key, self.order = start, end, t0, t1, key, order


def overwrite(kept, f, eps=0.02):
    """MSE 규칙: 새 조각이 덮는 시간대에서 시작하는 예전 조각은 지운다."""
    if f.t0 is None:
        kept.append(f)
        return
    kept[:] = [k for k in kept if k.t0 is None or not (f.t0 - eps <= k.t0 < f.t1 - eps)]
    kept.append(f)


class LiveTrack:
    """녹화 중 실시간 분석(조각 하나가 append 하나에 통째로 들어온다고 가정, 아니면 분석만 건너뜀)."""

    def __init__(self):
        self.ini = None
        self.inits = {}       # key -> Init
        self.kept = []
        self.best_key = None
        self.best_since = None
        self.order = 0
        self.enc = False

    def feed(self, data, tso, now):
        try:
            tops = list(_children(data, 0, len(data)))
        except Exception:
            return
        for typ, i, sz, hl in tops:
            if typ == b"moov":
                ini = parse_init(data, 0, i + sz)
                if ini:
                    self.ini = ini
                    self.inits.setdefault(ini.key, ini)
                    self.enc = self.enc or ini.enc
            elif typ == b"moof" and self.ini:
                r = parse_moof(data, i + hl, i + sz, self.ini)
                if not r or r[1] is None:
                    continue
                tid, t0, dur, enc = r
                self.enc = self.enc or enc
                ts = (self.ini.tracks.get(tid) or {}).get("timescale") or 1
                self.order += 1
                f = Frag(0, 0, t0 / ts + tso, (t0 + dur) / ts + tso, self.ini.key, self.order)
                overwrite(self.kept, f)
                if self.best_key is None or self.ini.area > self.inits[self.best_key].area:
                    self.best_key, self.best_since = self.ini.key, now

    def low_range(self):
        """가장 좋은 화질이 아닌 조각들이 차지하는 시간 범위(없으면 None)."""
        if not self.best_key:
            return None
        best = self.inits[self.best_key].area
        lows = [f for f in self.kept if f.t0 is not None and self.inits[f.key].area < best]
        if not lows:
            return None
        return min(f.t0 for f in lows), max(f.t1 for f in lows)


# ---------- 파일 전체 분석 ----------
def _read_at(f, off, n):
    f.seek(off)
    return f.read(n)


def scan_file(path, index):
    """녹화 파일 하나를 읽어 (inits, frags)를 돌려준다. frags는 append 순서."""
    starts = [x[0] for x in index]
    tsos = [x[2] for x in index]

    def tso_at(off):
        k = bisect.bisect_right(starts, off) - 1
        return float(tsos[k]) if k >= 0 else 0.0

    size = os.path.getsize(path)
    inits, frags = {}, []
    cur = None
    enc = False
    order = 0
    pending = None  # moof 뒤에 mdat이 붙기를 기다리는 조각
    with open(path, "rb") as f:
        off = 0
        ftyp = b""
        while off + 8 <= size:
            h = _read_at(f, off, 16)
            sz, typ, hl = _u32(h, 0), h[4:8], 8
            if sz == 1:
                sz, hl = _u64(h, 8), 16
            elif sz == 0:
                sz = size - off
            if sz < hl or off + sz > size:
                break  # 잘린 끝
            if typ == b"ftyp":
                ftyp = _read_at(f, off, sz)
            elif typ == b"moov":
                if sz > 64 * 1024 * 1024:
                    break
                buf = ftyp + _read_at(f, off, sz)
                cur = parse_init(buf)
                ftyp = b""
                if cur:
                    enc = enc or cur.enc
                    inits.setdefault(cur.key, cur)
            elif typ == b"moof" and cur is not None:
                if sz > 64 * 1024 * 1024:
                    break
                buf = _read_at(f, off, sz)
                r = parse_moof(buf, hl, sz, cur)
                pending = None
                if r:
                    tid, t0, dur, e2 = r
                    enc = enc or e2
                    ts = (cur.tracks.get(tid) or {}).get("timescale") or 1
                    tso = tso_at(off)
                    order += 1
                    a = None if t0 is None else t0 / ts + tso
                    b = None if t0 is None else (t0 + dur) / ts + tso
                    pending = Frag(off, off + sz, a, b, cur.key, order)
                    frags.append(pending)
            elif typ == b"mdat" and pending is not None:
                pending.end = off + sz
            elif typ not in (b"mdat", b"styp", b"sidx", b"prft", b"emsg", b"free", b"skip", b"uuid"):
                pending = None
            off += sz
    if enc:
        raise DRMError("암호화된(DRM) 영상입니다.")
    # mdat이 없는 moof는 버린다
    frags = [fr for fr in frags if fr.end > fr.start]
    return inits, frags


def plan(frags):
    kept = []
    t = 0.0
    for fr in frags:
        if fr.t0 is None:  # tfdt 없는 옛 형식: 순서대로 이어 붙인다
            fr.t0, fr.t1 = t, t
        overwrite(kept, fr)
        t = max(t, fr.t1 or t)
    kept.sort(key=lambda x: (x.t0, x.order))
    return kept


def _runs(kept):
    runs = []
    for fr in kept:
        if runs and runs[-1][0] == fr.key:
            runs[-1][1].append(fr)
        else:
            runs.append((fr.key, [fr]))
    return runs


def _write_part(src, ini, frs, out):
    with open(src, "rb") as f, open(out, "wb") as o:
        o.write(ini.raw)
        for fr in frs:
            f.seek(fr.start)
            left = fr.end - fr.start
            while left > 0:
                chunk = f.read(min(left, 4 * 1024 * 1024))
                if not chunk:
                    break
                o.write(chunk)
                left -= len(chunk)


def _sniff_kind(path, mime):
    mime = (mime or "").lower()
    head = b""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
    except OSError:
        pass
    if head[4:8] in (b"ftyp", b"moov", b"styp", b"moof") or "mp4" in mime:
        return "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3" or "webm" in mime:
        return "webm"
    if "mp2t" in mime or head[:1] == b"\x47":
        return "ts"
    if "aac" in mime:
        return "aac"
    if "mpeg" in mime:
        return "mp3"
    return "bin"


def _no_window():
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if sys.platform.startswith("win") else {}


def _ff(ffmpeg, args, log=None, timeout=None):
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"] + args
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, **_no_window())
    if r.returncode != 0:
        msg = r.stderr.decode("utf-8", "replace")[-400:]
        if log:
            log(f"ffmpeg 실패: {msg}")
        raise RuntimeError(f"ffmpeg 실패: {msg.strip()[:200]}")


def _reencode(ffmpeg, parts, kind, out, dims, log=None):
    """화질이 섞인 조각들을 한 해상도로 맞춰 다시 인코딩해 잇는다."""
    args = []
    for p in parts:
        args += ["-i", p]
    fl = []
    if kind == "video":
        w, h = dims
        w, h = max(2, w - w % 2), max(2, h - h % 2)
        for k in range(len(parts)):
            fl.append(f"[{k}:v:0]setpts=PTS-STARTPTS,scale={w}:{h}:force_original_aspect_ratio=decrease,"
                      f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{k}]")
        fl.append("".join(f"[v{k}]" for k in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0[v]")
        args += ["-filter_complex", ";".join(fl), "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast",
                 "-crf", "18", out]
    else:
        for k in range(len(parts)):
            fl.append(f"[{k}:a:0]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo[a{k}]")
        fl.append("".join(f"[a{k}]" for k in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1[a]")
        args += ["-filter_complex", ";".join(fl), "-map", "[a]", "-c:a", "aac", "-b:a", "192k", out]
    _ff(ffmpeg, args, log)


def assemble(rec, out_base, ffmpeg, log=None, on_status=None):
    """rec = sniff.record() 결과. out_base = 확장자 없는 저장 경로.
    반환: (최종 파일 경로, {"reencoded": bool, "width", "height", "tracks"})"""
    tracks = [t for t in rec.get("tracks") or [] if t.get("ms") == rec.get("main_ms")] or list(rec.get("tracks") or [])
    if not tracks:
        raise RuntimeError("녹화된 데이터가 없습니다.")
    if not ffmpeg:
        raise RuntimeError("재생 녹화를 영상 파일로 만들려면 ffmpeg가 필요합니다.")
    work = os.path.dirname(tracks[0]["path"])
    inputs = []   # {"path", "kind", "start_target", "start_actual", "ext"}
    info = {"reencoded": False, "width": 0, "height": 0, "tracks": len(tracks)}
    for t in tracks:
        mime = (t.get("mime") or "").lower()
        kind = "audio" if mime.startswith("audio/") else "video"
        fmt = _sniff_kind(t["path"], mime)
        if fmt == "mp4":
            inits, frags = scan_file(t["path"], t.get("index") or [[0, 0, 0]])
            kept = plan(frags)
            if not kept:
                continue
            runs = _runs(kept)
            keys = {k for k, _ in runs}
            if len(keys) == 1:
                out = os.path.join(work, f"t{t['n']}.mp4")
                _write_part(t["path"], inits[runs[0][0]], [fr for _, frs in runs for fr in frs], out)
                first = kept[0]
                ini = inits[runs[0][0]]
                tr = ini.main or {}
                ts = tr.get("timescale") or 1
                # 파일 안의 시작 시각(tfdt) = 보정 전 시각
                start_actual = first.t0 - _tso_of(t, first.start)
                inputs.append({"path": out, "kind": kind, "target": first.t0, "actual": start_actual})
                if kind == "video":
                    info["width"], info["height"] = tr.get("w", 0), tr.get("h", 0)
            else:
                best = max(keys, key=lambda k: inits[k].area)
                bw, bh = (inits[best].main or {}).get("w", 0), (inits[best].main or {}).get("h", 0)
                if on_status:
                    on_status("재생 중 화질이 바뀐 구간이 있어 한 화질로 맞추는 중입니다(다시 인코딩)...")
                if log:
                    log(f"재생 녹화: 화질 {len(keys)}종 섞임 → {bw}x{bh}로 다시 인코딩")
                parts = []
                for n, (k, frs) in enumerate(runs):
                    p = os.path.join(work, f"t{t['n']}_part{n}.mp4")
                    _write_part(t["path"], inits[k], frs, p)
                    parts.append(p)
                out = os.path.join(work, f"t{t['n']}_mixed.mp4")
                _reencode(ffmpeg, parts, kind, out, (bw or 1280, bh or 720), log)
                info["reencoded"] = True
                inputs.append({"path": out, "kind": kind, "target": kept[0].t0, "actual": 0.0})
                if kind == "video":
                    info["width"], info["height"] = bw, bh
        else:
            ext = {"webm": ".webm", "ts": ".ts", "aac": ".aac", "mp3": ".mp3"}.get(fmt, ".bin")
            out = os.path.join(work, f"t{t['n']}{ext}")
            shutil.copyfile(t["path"], out)
            inputs.append({"path": out, "kind": kind, "target": None, "actual": None, "fmt": fmt})
    if not inputs:
        raise RuntimeError("녹화된 데이터에서 영상 조각을 찾지 못했습니다.")
    targets = [x["target"] for x in inputs if x["target"] is not None]
    t_min = min(targets) if targets else 0.0
    webm = [x for x in inputs if x["path"].endswith(".webm")]
    ext = ".webm" if webm and len(webm) == len(inputs) else (".mkv" if webm or any(x["path"].endswith(".ts") for x in inputs) else ".mp4")
    final = out_base + ext
    args = []
    for x in inputs:
        if x["target"] is not None:
            # ffmpeg는 입력마다 첫 시각을 0으로 맞추므로, 트랙 사이의 원래 간격만 되살린다
            off = x["target"] - t_min
            if abs(off) > 0.001:
                args += ["-itsoffset", f"{off:.6f}"]
        args += ["-i", x["path"]]
    for k in range(len(inputs)):
        args += ["-map", str(k)]
    args += ["-c", "copy"]
    if ext == ".mp4":
        args += ["-movflags", "+faststart"]
    tmp = out_base + ".vdrec" + ext
    args.append(tmp)
    _ff(ffmpeg, args, log)
    os.replace(tmp, final)
    return final, info


def _tso_of(t, off):
    idx = t.get("index") or []
    starts = [x[0] for x in idx]
    k = bisect.bisect_right(starts, off) - 1
    return float(idx[k][2]) if k >= 0 else 0.0
