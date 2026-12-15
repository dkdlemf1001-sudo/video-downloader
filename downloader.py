"""영상 다운로드 CLI
사용법: python downloader.py [URL ...] [옵션]  (자세한 옵션은 --help)
URL을 안 주면 실행 후 붙여넣으면 됩니다. 파이프 입력도 됩니다.
GUI에서 저장한 설정을 이어받고, 이번 실행 옵션은 --save-settings일 때만 저장됩니다.
종료 코드: 0 성공, 1 실패/취소, 2 옵션 오류, 130 Ctrl+C 중단.
"""
import argparse, os, re, sys, time
from pathlib import Path
from core import (QUALITIES, VERSION, HostCooldown, _valid_proxy, backup_settings, check_ytdlp_update, download_one, has_ffmpeg,
                  canonical_url_key, host_of, is_rate_limited, load_settings_with_status, redact_url, reset_settings, preview_restore_settings, restore_settings, sync_cooldown, merge_file_cooldown, remove_from_saved_queue, load_settings,
                  sanitize_text, save_settings, split_urls, delete_history)

# 구버전 호환
from core import parse_page_media  # noqa
OUT_DIR = Path.home() / "Downloads" / "video-downloader"

def _non_negative_int(v):
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("숫자로 넣어주세요 (0 이상)") from None
    if n < 0:
        raise argparse.ArgumentTypeError("0 이상이어야 합니다")
    return n

class _KoreanParser(argparse.ArgumentParser):
    def error(self, message):
        msg = (message.replace("the following arguments are required:", "필요한 값이 빠졌습니다:")
               .replace("unrecognized arguments:", "알 수 없는 옵션입니다:")
               .replace("ambiguous option:", "줄여 쓴 옵션이라 어느 것인지 알 수 없습니다:")
               .replace("could match", "후보:")
               .replace("invalid choice:", "고를 수 없는 값입니다:")
               .replace("expected one argument", "값이 필요합니다")
               .replace("(choose from", "(고를 수 있는 값:")
               .replace("argument ", "옵션 ").replace(": ", ": ", 1))
        self.print_usage(sys.stderr)
        print(f"옵션 오류: {msg}", file=sys.stderr)
        raise SystemExit(2)

class _Once(argparse.Action):
    """값 옵션 중복 지정을 조용히 마지막 값으로 덮지 않는다 (60회차)."""
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error(f"{option_string} 옵션을 두 번 지정했습니다. 한 번만 넣어주세요.")
        setattr(namespace, self.dest, values)

def _choice(v):
    return str(v).strip().lower()

def _quality_choice(v):
    v = str(v).strip()
    return v if v == "최고화질" else v.lower()

def _build_parser():
    ap = _KoreanParser(allow_abbrev=False, description="영상 다운로드", epilog="GUI에서 저장한 설정을 이어받습니다. 이번 옵션은 --save-settings일 때만 저장됩니다. 쿠키 파일을 지정하면 브라우저 로그인 정보보다 우선합니다. 종료 코드: 0 성공, 1 실패, 2 옵션 오류, 130 중단.")
    ap.add_argument("urls", nargs="*")
    ap.add_argument("--quality", action=_Once, type=_quality_choice, choices=QUALITIES, help="화질")
    ap.add_argument("--audio", action="store_true", help="소리만 (파일 종류 mp3/m4a)")
    ap.add_argument("--cookies", action=_Once, type=_choice, choices=["chrome", "edge", "firefox", "none"], help="로그인 정보(브라우저 쿠키)")
    ap.add_argument("--playlist", action="store_true", help="재생목록 전체 (안전 상한까지, 기본 100개)")
    ap.add_argument("--playlist-limit", action=_Once, type=_non_negative_int, metavar="개수", help="재생목록 최대 개수 (0=100개)")
    ap.add_argument("--subs", action="store_true", help="자막 같이 저장")
    ap.add_argument("--format", action=_Once, type=_choice, choices=["mp4","webm","mkv","mp3","m4a"], help="파일 종류")
    ap.add_argument("--out", action=_Once, help="저장 폴더")
    ap.add_argument("--simulate", action="store_true", help="다운로드 없이 정보만 확인")
    ap.add_argument("--speed-limit", action=_Once, type=_non_negative_int, metavar="KB/s", help="속도 제한 (KB/s, 0=무제한)")
    ap.add_argument("--connections", action=_Once, type=_non_negative_int, metavar="개수",
                    help="동시 연결 수 (0=자동: 조각 8개·파일 4개, 1=끄기, 최대 16)")
    ap.add_argument("--proxy", action=_Once, help="프록시 주소 (예: http://127.0.0.1:8080). 빈 값(--proxy=)이면 해제")
    ap.add_argument("--cookie-file", action=_Once, help="쿠키 파일 경로 (Netscape 형식). 빈 값(--cookie-file=)이면 해제")
    ap.add_argument("--history", action=_Once, nargs="?", const="", metavar="검색어", help="다운로드 기록 보기/검색 (검색어는 따옴표로 묶기)")
    ap.add_argument("--clear-history", action=_Once, nargs="?", const="\x00ALL", metavar="검색어", help="다운로드 기록 삭제 (검색어 없으면 전체, 있으면 일치 항목만)")
    ap.add_argument("--save-settings", action="store_true", help="이번 옵션을 기본 설정으로 저장")
    ap.add_argument("--version", action="store_true", help="버전 표시")
    ap.add_argument("--check-update", action="store_true", help="yt-dlp 업데이트 확인")
    ap.add_argument("--diagnose", action="store_true", help="주요 사이트 공개 샘플로 정보 추출 검증, 결과 파일 저장")
    ap.add_argument("--diagnose-download", action="store_true", help="사이트 검증에 소량 다운로드까지 포함")
    ap.add_argument("--check-app-update", action="store_true", help="앱 자체 업데이트 확인 (yt-dlp와 별개)")
    ap.add_argument("--update-manifest", action=_Once, metavar="주소", help="앱 업데이트 매니페스트 주소 (https 또는 로컬 파일)")
    ap.add_argument("--apply-app-update", action="store_true", help="새 버전이 있으면 승인 없이 내려받아 검증 (교체는 exe에서 재시작 시)")
    ap.add_argument("--backup-settings", action="store_true", help="설정 백업")
    ap.add_argument("--reset-settings", action="store_true", help="설정 초기화 (자동 백업 후)")
    ap.add_argument("--restore-settings", action=_Once, metavar="파일", help="백업 파일에서 설정 복원")
    ap.add_argument("--thumbnail", action="store_true", help="썸네일 같이 저장/임베드")
    ap.add_argument("--chapters", action="store_true", help="챕터 임베드")
    ap.add_argument("--no-audio", action="store_true", help="소리만 끄기")
    ap.add_argument("--no-playlist", action="store_true", help="재생목록 끄기")
    ap.add_argument("--no-subs", action="store_true", help="자막 끄기")
    ap.add_argument("--no-thumbnail", action="store_true", help="썸네일 끄기")
    ap.add_argument("--no-chapters", action="store_true", help="챕터 끄기")
    return ap

def _run_utility(args):
    """다운로드와 무관한 단독 명령. 처리했으면 종료 코드, 아니면 None."""
    if args.version:
        try:
            from importlib.metadata import version as _pkg_version; yv = _pkg_version("yt-dlp")
        except Exception:
            try:
                import yt_dlp; yv = yt_dlp.version.__version__
            except Exception:
                yv = "미설치"
        print(f"영상 다운로드 로더 v{VERSION} (yt-dlp {yv})"); return 0
    if args.check_update:
        _loaded, _state = load_settings_with_status()
        if _state == "transient":
            # 프록시 설정을 확인하지 못한 채 직접 접속하지 않는다 (66회차 A)
            print("설정 파일을 지금 읽을 수 없습니다. 잠시 뒤 다시 시도하세요."); return 1
        cur, latest, need = check_ytdlp_update(proxy=_loaded.get("proxy", ""))
        if latest is None:
            print(f"yt-dlp {cur or '미설치'} (최신 버전 확인 실패 - 인터넷 연결 확인)"); return 1
        print(f"yt-dlp 현재 {cur or '미설치'} / 최신 {latest}" + (" - 업데이트가 있습니다. 로더실행.bat으로 실행하면 주 1회 자동 업데이트를 확인합니다 (바로 안 되면 pip install -U yt-dlp)." if need else " - 최신입니다."))
        return 0
    if args.diagnose or args.diagnose_download:
        import diagnostics
        _loaded, _state = load_settings_with_status()
        if _state == "transient":
            print("설정 파일을 지금 읽을 수 없습니다. 잠시 뒤 다시 시도하세요."); return 1
        lines, path = diagnostics.run_diagnostics(
            settings=_loaded, download=args.diagnose_download,
            progress=lambda m: print(m))
        for line in lines:
            print(line)
        print(f"\n결과 파일: {path}")
        print("이 파일을 보내 주시면 사이트별 상태를 확정할 수 있습니다.")
        return 0
    if args.check_app_update:
        import updater
        _loaded, _state = load_settings_with_status()
        if _state == "transient":
            print("설정 파일을 지금 읽을 수 없습니다. 잠시 뒤 다시 시도하세요."); return 1
        source = (args.update_manifest or _loaded.get("update_manifest_url") or "").strip()
        try:
            manifest, need = updater.check_for_update(source)
        except updater.UpdateError as e:
            print(str(e)); return 1
        if not need:
            print(f"앱 최신 버전입니다 (v{VERSION})."); return 0
        print(f"새 버전 v{manifest['version']}이 있습니다. (현재 v{VERSION})")
        if manifest.get("notes"):
            print(manifest["notes"])
        if not args.apply_app_update:
            print("내려받으려면 --apply-app-update를 함께 넣으세요.")
            return 0
        try:
            path = updater.download_update(manifest, allow_local=updater._is_local_source(source))
        except updater.UpdateError as e:
            print(str(e)); return 1
        print(f"새 버전을 내려받아 해시를 검증했습니다: {path}")
        print("exe 빌드본에서는 GUI의 [앱 업데이트 확인]으로 재시작 교체까지 할 수 있습니다.")
        return 0

    if args.backup_settings:
        bak = backup_settings(); print(f"백업: {bak}" if bak else "백업 실패"); return 0 if bak else 1
    if args.reset_settings:
        if reset_settings() is None:
            print("초기화 실패: 다른 프로그램이 설정을 쓰고 있거나 백업에 실패했습니다."); return 1
        print("설정을 초기화했습니다 (기존 설정은 자동 백업됨)."); return 0
    if args.clear_history is not None:
        if args.clear_history != "\x00ALL" and not args.clear_history.strip():
            print("옵션이 서로 맞지 않습니다: --clear-history 검색어가 비어 있습니다 (전부 지우려면 검색어 없이 쓰세요).", file=sys.stderr); return 2
        kw = None if args.clear_history == "\x00ALL" else args.clear_history.strip()
        if sys.stdin.isatty():
            try:
                ans = input(("검색어와 일치하는 기록을 지울까요? [y/N] " if kw else "기록을 전부 지울까요? [y/N] ")).strip().lower()
            except (EOFError, KeyboardInterrupt):
                ans = ""
            if ans not in ("y", "yes"):
                print("기록 삭제를 취소했습니다."); return 1
        n = delete_history(kw)
        if n is None:
            print("기록 삭제 실패: 다른 프로그램이 기록을 쓰고 있습니다."); return 1
        print(f"기록 {n}개를 지웠습니다."); return 0
    if args.restore_settings is not None:
        _cur_at_preview = load_settings()
        if not str(args.restore_settings).strip():
            print("옵션이 서로 맞지 않습니다: --restore-settings 파일 경로가 비어 있습니다.", file=sys.stderr); return 2
        preview = preview_restore_settings(args.restore_settings, current=_cur_at_preview)
        if preview:
            _new, diff = preview
            print("바뀌는 설정:" if diff else "현재 설정과 같습니다.")
            for line in diff:
                print(" ", sanitize_text(line))
        if preview and sys.stdin.isatty():
            try:
                answer = input("위 설정으로 복원할까요? [y/N] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = ""
            if answer not in ("y", "yes"):
                print("복원을 취소했습니다."); return 1
        r = restore_settings(args.restore_settings, expected=preview[0],
                             expected_current=_cur_at_preview) if preview else None
        print("복원했습니다." if r else "복원 실패: 파일이 없거나, 미리보기 뒤 설정이 바뀌었습니다. 다시 시도하세요."); return 0 if r else 1
    return None

# (인자 이름, 설정 키, 켜기 전용 플래그인지) - 값 옵션은 None이 아닐 때만 반영
_ARG_MAP = [
    ("quality", "quality", False), ("audio", "audio_only", True),
    ("cookies", "cookies", False), ("playlist", "playlist", True),
    ("subs", "subtitles", True), ("out", "out_dir", False),
    ("format", "format", False), ("speed_limit", "speed_limit_kbps", False),
    ("connections", "connections", False),
    ("proxy", "proxy", False), ("cookie_file", "cookie_file", False),
    ("thumbnail", "thumbnail", True), ("chapters", "embed_chapters", True),
    ("playlist_limit", "playlist_limit", False),
]
_ARG_OFF_MAP = [("no_audio", "audio_only"), ("no_playlist", "playlist"), ("no_subs", "subtitles"),
                ("no_thumbnail", "thumbnail"), ("no_chapters", "embed_chapters")]

def _apply_args(settings, args):
    """명령줄 옵션을 설정에 반영 (저장은 --save-settings일 때만 호출 쪽에서)."""
    for attr, key, flag in _ARG_MAP:
        value = getattr(args, attr)
        if flag:
            if value:
                settings[key] = True
        elif value is not None and value != "":  # 빈 문자열은 미지정으로 취급 (기존 동작)
            settings[key] = value
    for attr, key in _ARG_OFF_MAP:
        if getattr(args, attr):
            settings[key] = False
    if args.out:
        settings["out_dir"] = str(Path(args.out.strip().strip('"')).expanduser())
        if not Path(settings["out_dir"]).is_absolute():
            settings["out_dir"] = str(Path.cwd() / settings["out_dir"])
    if args.proxy == "":
        settings["proxy"] = ""
    if args.cookie_file == "":
        settings["cookie_file"] = ""
    if args.format in ("mp4", "webm", "mkv") and not args.audio:
        settings["audio_only"] = False  # 명시한 영상 포맷이 저장된 소리만 설정을 이긴다
    if args.format in ("mp3", "m4a"):
        settings["audio_only"] = True
    if settings.get("audio_only") and settings.get("format") not in ("mp3", "m4a"):
        settings["format"] = "mp3"
    if not settings.get("audio_only") and settings.get("format") in ("mp3", "m4a") and args.format is None:
        settings["format"] = "mp4"  # 저장된 mp3 + --no-audio면 영상(mp4)으로
    return settings

def _show_history(keyword):
    from core import search_history
    items = search_history(keyword)
    if not items: print("기록이 없습니다.")
    else: print("(토큰이 든 주소는 가려져 있어 기록에서 재사용이 안 될 수 있습니다)")
    if len(items) > 50:
        print(f"(기록이 많아 최근 50개만 표시합니다. 찾은 기록 {len(items)}개" + (" 이상" if len(items) >= 500 else "") + ", 검색어를 넣어 좁히세요)")
    for i in items[:50]:
        print(sanitize_text(f"{'✓' if i.get('ok') else '✗'} {str(i.get('time',''))[:16].replace('T',' ')}  {i.get('title','')}  {i.get('url','')}"))
    return 0

_INVALID_URL_COUNT = 0
_DUPLICATE_URL_COUNT = 0
def _collect_urls(args):
    """인자/입력에서 URL 수집. 취소하면 None. 무효/중복 수는 전역에 기록."""
    global _INVALID_URL_COUNT, _DUPLICATE_URL_COUNT
    _INVALID_URL_COUNT = 0; _DUPLICATE_URL_COUNT = 0
    urls = []
    for u in args.urls:
        found = split_urls(u)
        if not found:
            _INVALID_URL_COUNT += 1
            print(f"URL 형식이 아닙니다: {sanitize_text(u)}")
        else:
            # 한 인자 안에 같은 주소가 두 번 있어도 split_urls가 합치므로
            # 원문 속 주소 시작 횟수로 중복을 센다 (64회차).
            starts = len(re.findall(r"https?://|www\.", u, re.I))
            if starts > len(found):
                _DUPLICATE_URL_COUNT += starts - len(found)
        seen = {canonical_url_key(x) for x in urls}
        for x in found:  # 인자 간 중복 제거 (youtu.be/watch 등 같은 영상 포함)
            if canonical_url_key(x) in seen:
                _DUPLICATE_URL_COUNT += 1
            else:
                seen.add(canonical_url_key(x)); urls.append(x)
    if not urls and not args.urls:
        try:
            print("영상 URL을 붙여넣으세요 (여러 줄 가능, 끝나면 빈 줄):")
            lines = []
            while True:
                try:
                    line = input()
                except EOFError:
                    break  # 파이프 입력 끝 = 입력 완료 (버리지 않는다)
                if not line.strip():
                    if sys.stdin.isatty():
                        break  # 대화형만 빈 줄 종료. 파이프는 EOF까지 (67회차 A)
                    continue
                lines.append(line)
            joined = "\n".join(lines)
            urls = split_urls(joined)
            starts = len(re.findall(r"https?://|www\.", joined, re.I))
            if starts > len(urls):
                _DUPLICATE_URL_COUNT += starts - len(urls)
        except KeyboardInterrupt:
            print("\n취소했습니다."); return None
    return urls

def _run_simulate(urls, settings, cooldown=None):
    try:
        return _run_simulate_inner(urls, settings, cooldown)
    except KeyboardInterrupt:
        print("\n사용자가 중단했습니다.")
        return 130

def _run_simulate_inner(urls, settings, cooldown=None):
    from core import fetch_metadata
    cooldown = cooldown or HostCooldown()
    sync_cooldown(cooldown)  # GUI/이전 실행의 429 쿨다운 공유
    ok = 0
    for url in urls:
        merge_file_cooldown(cooldown)  # 다른 프로그램의 429를 시작 전에 반영
        wait = cooldown.wait_seconds(url)
        if wait > 0:
            print(f"실패: 요청 과다(429)로 쉬는 중입니다. {wait}초 뒤 다시 시도하세요.")
            continue
        meta, err = fetch_metadata(url, settings)
        if (not meta and is_rate_limited(err)) or (meta and meta.get("rate_limited")):
            cooldown.record_rate_limited(url, None if meta else err, retry_after=(meta or {}).get("retry_after")); sync_cooldown(cooldown)
        if meta:
            dur = meta.get('duration')
            from core import human_size
            size = meta.get('filesize_approx')
            live = " (라이브 방송 중)" if meta.get("is_live") else (f" ({dur}초)" if dur else "")
            if meta.get("playlist_count") is not None:
                live += f" (재생목록 {meta['playlist_count']}개"
                if meta.get("playlist_failed"):
                    live += f", 실패 {meta['playlist_failed']}개"
                live += ")"
            print(f"확인: {sanitize_text(meta.get('title') or '')}" + live + (f" 약 {human_size(size)}" if size else ""))
            ok += 1
        else:
            print(f"실패: {err}")
    return 0 if ok == len(urls) else 1

def _progress_hook(d):
    if not isinstance(d, dict):
        return
    if d.get("status") == "downloading":
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        done = d.get("downloaded_bytes")
        if total and isinstance(done, (int, float)):
            print(f"\r  {done/total*100:5.1f}%  {d.get('_speed_str','')}  {d.get('_eta_str','')}", end="")
    elif d.get("status") == "finished":
        print("\r  다운로드 완료, 마무리 중...        ")

def _run_downloads(urls, settings, sleep=time.sleep, cooldown=None):
    """호스트별 쿨다운: 막힌 사이트만 쉬고 다른 사이트 항목을 먼저 받는다."""
    success = 0
    cooldown = cooldown or HostCooldown()
    sync_cooldown(cooldown)  # GUI/이전 실행의 429 쿨다운 공유
    remaining = list(enumerate(urls, 1))
    try:
        while remaining:
            merge_file_cooldown(cooldown)  # 항목 선택/대기 기상 직전 재동기화
            ready = [(i, u) for i, u in remaining if cooldown.wait_seconds(u) == 0]
            if not ready:
                wait = min(cooldown.wait_seconds(u) for _, u in remaining)
                print(f"요청 과다(429): {wait}초 쉬었다 이어받습니다. (Ctrl+C로 중단 가능)")
                sleep(wait)
                continue
            i, url = ready[0]
            remaining.remove((i, url))
            print(f"[{i}/{len(urls)}] {redact_url(url)}")  # 토큰 주소가 터미널 기록에 남지 않게
            result = download_one(url, settings, on_status=lambda m: print(" ", m),
                                  progress_hook=_progress_hook)
            ok, msg = result
            partial = bool(getattr(result, "partial", False))
            if msg:
                print(("부분 완료: " if ok and partial else "완료: " if ok else "실패: ") + sanitize_text(msg))
                if not ok and getattr(result, "log_file", ""):
                    print(f"  실패 기록 파일: {result.log_file}")
            success += 1 if ok and not partial else 0
            rate = result.rate_limited if hasattr(result, "rate_limited") else is_rate_limited(msg)
            if ok and not rate and not partial:
                cooldown.record_success(url); remove_from_saved_queue(url); sync_cooldown(cooldown)
            elif ok and partial:
                print("안내: 부분 완료라 저장 대기열에 남겨 둡니다. GUI에서 다시 받을 수 있습니다.")
            elif rate:
                wait = cooldown.record_rate_limited(
                    url, None if hasattr(result, "retry_after") else msg,
                    retry_after=getattr(result, "retry_after", None)); sync_cooldown(cooldown)
                print(f"요청 과다(429): {host_of(url)}는 {wait}초 쉬었다 받습니다. "
                      "다른 사이트 항목은 바로 이어받습니다.")
    except KeyboardInterrupt:
        print("\n사용자가 중단했습니다.")
        return 130
    print(f"\n{success}/{len(urls)}개 완료. 저장 위치: {settings['out_dir']}")
    return 0 if success == len(urls) else 1

def main(argv=None):
    for _s in (sys.stdout, sys.stderr):  # 한글을 못 쓰는 콘솔에서 출력하다 멈추지 않게
        try:
            _s.reconfigure(errors="replace")
        except Exception:
            pass
    try:
        import ytdlp_update as _ytu
        _ytu.activate()  # 받아 둔 새 yt-dlp를 yt_dlp import 전에 연결
    except Exception:
        pass
    return _main(argv)


def _main(argv=None):
    try:
        return _main_inner(argv)
    except BrokenPipeError:
        # --history | head 처럼 파이프가 먼저 닫혀도 트레이스백 없이 종료
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except Exception:
            pass
        return 0
    except KeyboardInterrupt:
        print("\n사용자가 중단했습니다.")
        return 130

def _main_inner(argv=None):
    args = _build_parser().parse_intermixed_args(argv)  # URL 사이 옵션 허용 (60회차)
    utilities = [args.version, args.check_update, args.backup_settings, args.reset_settings,
                 args.restore_settings is not None, args.clear_history is not None,
                 args.diagnose or args.diagnose_download, args.check_app_update]
    if sum(bool(u) for u in utilities) > 1:
        print("설정/버전 명령은 한 번에 하나만 실행하세요.", file=sys.stderr)
        return 2
    _dl_opts = [args.quality, args.audio, args.cookies, args.playlist, args.playlist_limit is not None,
                args.subs, args.format, args.out, args.speed_limit is not None, args.connections is not None,
                args.proxy is not None,
                args.cookie_file is not None, args.thumbnail, args.chapters, args.no_audio,
                args.no_playlist, args.no_subs, args.no_thumbnail, args.no_chapters]
    if any(utilities) and (args.urls or args.simulate or args.save_settings or args.history is not None or any(_dl_opts)):
        print("설정/버전 명령은 다운로드 옵션과 같이 쓸 수 없습니다.", file=sys.stderr)
        return 2
    if args.history is not None and any(_dl_opts):
        print("옵션이 서로 맞지 않습니다: --history는 다운로드 옵션과 같이 쓸 수 없습니다.", file=sys.stderr)
        return 2
    utility = _run_utility(args)
    if utility is not None:
        return utility
    contradictions = [
        (args.audio and args.format in ("mp4", "webm", "mkv"),
         "--audio와 함께 쓸 수 있는 파일 종류는 mp3/m4a입니다."),
        (args.audio and args.no_audio, "--audio와 --no-audio를 같이 쓸 수 없습니다."),
        ((args.audio or args.format in ("mp3", "m4a")) and args.quality,
         "소리만 받을 때는 화질 옵션을 쓸 수 없습니다."),
        (args.playlist and args.no_playlist, "--playlist와 --no-playlist를 같이 쓸 수 없습니다."),
        (args.subs and args.no_subs, "--subs와 --no-subs를 같이 쓸 수 없습니다."),
        (args.thumbnail and args.no_thumbnail, "--thumbnail과 --no-thumbnail을 같이 쓸 수 없습니다."),
        (args.chapters and args.no_chapters, "--chapters와 --no-chapters를 같이 쓸 수 없습니다."),
        (args.no_audio and args.format in ("mp3", "m4a"),
         "mp3/m4a는 소리만 파일이라 --no-audio와 함께 쓸 수 없습니다."),
        (args.history is not None and (args.urls or args.simulate or args.save_settings),
         "--history는 다운로드/설정 저장 옵션과 같이 쓸 수 없습니다."),
    ]
    for bad, msg in contradictions:
        if bad:
            print(f"옵션이 서로 맞지 않습니다: {msg}", file=sys.stderr)
            return 2
    loaded, load_state = load_settings_with_status()
    if load_state == "transient":
        print("설정 파일을 지금 읽을 수 없습니다. 잠시 뒤 다시 실행하세요 (기본값으로 실행하면 프록시 등이 꺼질 수 있어 중단합니다).")
        return 1
    # 저장된 소리만 설정과 화질 옵션이 만나면 조용히 무시하지 않는다
    if args.quality and loaded.get("audio_only") and not args.no_audio \
            and args.format not in ("mp4", "webm", "mkv"):
        print("옵션이 서로 맞지 않습니다: 저장된 설정이 '소리만'이라 화질 옵션을 쓸 수 없습니다. "
              "영상으로 받으려면 --no-audio를 같이 넣으세요.", file=sys.stderr)
        return 2
    if args.playlist_limit is not None and args.no_playlist:
        print("옵션이 서로 맞지 않습니다: --playlist-limit와 --no-playlist를 같이 쓸 수 없습니다.", file=sys.stderr)
        return 2
    # 잘못된 값을 --save-settings로 기본 설정에 오염시키지 않게 먼저 검증
    if args.proxy and not _valid_proxy(args.proxy):
        print("옵션이 서로 맞지 않습니다: 프록시 주소 형식이 올바르지 않습니다 (http 프록시만 지원).", file=sys.stderr)
        return 2
    if args.cookie_file and not Path(os.path.expandvars(args.cookie_file.strip().strip('"'))).expanduser().is_file():
        print("옵션이 서로 맞지 않습니다: 쿠키 파일을 찾을 수 없습니다. 경로를 확인하세요.", file=sys.stderr)
        return 2
    if args.out is not None and not args.out.strip():
        print("옵션이 서로 맞지 않습니다: --out 저장 폴더가 비어 있습니다.", file=sys.stderr)
        return 2
    if args.speed_limit is not None and args.speed_limit > 10**7:
        print("옵션이 서로 맞지 않습니다: --speed-limit가 너무 큽니다.", file=sys.stderr)
        return 2
    if args.connections is not None and args.connections > 16:
        print("옵션이 서로 맞지 않습니다: --connections는 16 이하여야 합니다.", file=sys.stderr)
        return 2
    if args.playlist_limit is not None and args.playlist_limit > 1000:
        print("옵션이 서로 맞지 않습니다: --playlist-limit는 1000 이하여야 합니다.", file=sys.stderr)
        return 2
    if args.out and Path(args.out).is_file():
        print("옵션이 서로 맞지 않습니다: 저장 위치가 폴더가 아니라 파일입니다.", file=sys.stderr)
        return 2
    settings = _apply_args(dict(loaded), args)
    if args.playlist_limit is not None and not settings.get("playlist"):
        settings["playlist"] = True  # 개수만 지정한 의도는 재생목록 켜기
        print("안내: --playlist-limit를 지정해 재생목록 받기를 켰습니다.")
    if args.history is not None:
        return _show_history(args.history)
    urls = _collect_urls(args)
    if urls and _DUPLICATE_URL_COUNT:
        print(f"안내: 중복 주소 {_DUPLICATE_URL_COUNT}개를 합쳤습니다.")
    if urls is None:
        return 130  # 입력 프롬프트 Ctrl+C도 다운로드 중단과 같은 코드
    if not urls:
        print("URL이 비어 있거나 형식이 아닙니다. http로 시작하는 주소를 넣어주세요.")
        return 1
    _derived = [k for k in ("format", "audio_only", "playlist")
                if settings.get(k) != loaded.get(k)
                and not any(getattr(args, a, None) for a in
                            {"format": ("format",), "audio_only": ("audio", "no_audio"),
                             "playlist": ("playlist", "no_playlist")}[k])]
    if args.save_settings and _derived:
        print("안내: 함께 저장되는 설정 변경: " + ", ".join(
            f"{k}={settings.get(k)}" for k in _derived))
    _save_failed = []
    def _do_save():
        if not args.save_settings:
            return True
        if save_settings(settings, base=loaded, reason=_save_failed):
            print("이번 옵션을 기본 설정으로 저장했습니다."); return True
        print(f"설정 저장 실패: {_save_failed[0] if _save_failed else '알 수 없는 이유'}")
        return False
    _audio = settings.get("audio_only") or settings.get("format") in ("mp3", "m4a")
    _bits = [] if _audio else [settings.get("quality", "")]
    _bits.append("소리만" if _audio else settings.get("format", ""))
    if settings.get("playlist"):
        _bits.append(f"재생목록 최대 {settings.get('playlist_limit') or 100}개")
    if not args.simulate and settings.get("subtitles"):
        _bits.append("자막")
    if not args.simulate and settings.get("thumbnail"):
        _bits.append("썸네일")
    if not args.simulate and settings.get("embed_chapters"):
        _bits.append("챕터")
    if not args.simulate and settings.get("speed_limit_kbps"):
        _bits.append(f"속도 제한 {settings['speed_limit_kbps']}KB/s")
    _bits.append(f"로그인 정보 {settings.get('cookies', 'chrome')}")
    if settings.get("proxy"):
        _bits.append("프록시 사용")
    if settings.get("cookie_file"):
        from pathlib import Path as _P
        _bits.append("쿠키 파일 사용" if _P(str(settings["cookie_file"]).strip().strip('"')).expanduser().is_file()
                     else "쿠키 파일 없음(확인 필요)")
    print("적용 설정: " + " · ".join(str(b) for b in _bits if b)
          + f" · 저장 폴더 {settings.get('out_dir', '')}")
    if args.simulate:
        print("안내: 정보 확인에서는 저장 폴더·ffmpeg·자막·썸네일·속도 제한은 확인하지 않습니다.")
        rc = _run_simulate(urls, settings)
        rc = 1 if _INVALID_URL_COUNT and rc == 0 else rc
        if rc == 0 and not _do_save():
            return 1
        if rc != 0 and args.save_settings:
            print("안내: 확인이 실패해 설정을 저장하지 않았습니다.")
        return rc
    if not has_ffmpeg():
        print("안내: ffmpeg가 없어 단일 파일 화질로 받습니다. 최고화질 합치기/mp3 변환은 'ffmpeg설치.bat' 실행 후 가능합니다.")
    rc = _run_downloads(urls, settings)
    if _INVALID_URL_COUNT:
        print(f"주소 형식이 아닌 항목 {_INVALID_URL_COUNT}개는 받지 못했습니다.")
        rc = 1 if rc == 0 else rc
    if rc == 0 and not _do_save():
        return 1
    if rc != 0 and args.save_settings:
        print("안내: 다운로드가 실패해 설정을 저장하지 않았습니다.")
    return rc

if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        with __import__("contextlib").suppress(Exception):
            _stream.reconfigure(encoding="utf-8", errors="replace")  # cp949 콘솔에서 ✓/이모지 크래시 방지
    sys.exit(main())
