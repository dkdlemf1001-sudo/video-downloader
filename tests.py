import os as _os_env
_os_env.environ.setdefault("VD_NO_SNIFF", "1")  # 실제 브라우저 깊게 찾기는 TestDeepFind에서만
_os_env.environ.setdefault("VD_NO_BRIDGE", "1")  # 앱 창 테스트가 실제 브라우저 연동 포트를 잡지 않게 (연동은 TestV25*에서)
import json, shutil, subprocess, tempfile, time, unittest
from pathlib import Path
import core

class TestCore(unittest.TestCase):
    def test_parse_page_media(self):
        html = ('<video src="https://media.example.com/a/b.mp4"></video>'
                '<iframe src="https://www.youtube.com/embed/wjUFQ0_Wfas?x=1"></iframe>'
                '<source src="/files/movie.webm">'
                '<a href="https://cdn.example.com/s.m3u8?token=1">x</a>')
        media = core.parse_page_media(html, "https://example.com/post/1")
        self.assertEqual(len(media), 4)
        self.assertIn("https://www.youtube.com/watch?v=wjUFQ0_Wfas", media)
        self.assertIn("https://example.com/files/movie.webm", media)

    def test_format_selector(self):
        self.assertNotIn("height<=", core.format_selector("720p"))  # 상한은 format_sort res 담당
        self.assertNotIn("+", core.format_selector("720p", ffmpeg=False))
        self.assertEqual(core.format_selector("최고화질", audio_only=True), "bestaudio/best")

    def test_split_urls(self):
        self.assertEqual(core.split_urls("https://a.com/1  https://b.com/2 텍스트"),
                         ["https://a.com/1", "https://b.com/2"])
        self.assertFalse(core.is_url("그냥텍스트"))

    def test_unique_path(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "a.mp4"; p.touch()
            self.assertEqual(core.unique_path(p).name, "a (1).mp4")

    def test_translate_error(self):
        self.assertIn("삭제", core.translate_error(Exception("HTTP Error 410: Gone")))
        self.assertIn("로그인 정보", core.translate_error(Exception("failed to load cookies")))
        self.assertIn("ffmpeg", core.translate_error(Exception("ffmpeg not found")))

    def test_settings_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            core.SETTINGS_FILE = Path(d) / "settings.json"
            core.APP_DIR = Path(d)
            s = core.load_settings(); s["quality"] = "480p"
            core.save_settings(s)
            self.assertEqual(core.load_settings()["quality"], "480p")

    def test_human(self):
        self.assertEqual(core.human_size(1536), "1.5KB")
        self.assertIn("분", core.human_eta(125))


class TestCore2(unittest.TestCase):
    def test_error_accuracy(self):
        self.assertIn("로그인", core.translate_error(Exception("The web client only works when logged-in. Use --cookies")))
        self.assertIn("구독·멤버십", core.translate_error(Exception("This VOD is for subscribers only")))
        self.assertIn("차단", core.translate_error(Exception("Your IP address is blocked from accessing this post")))
    def test_safe_filename(self):
        self.assertEqual(core.safe_filename('a/b:c*d?e"f'), "a_b_c_d_e_f")
        self.assertTrue(core.safe_filename("CON").startswith("_"))
        self.assertEqual(core.safe_filename("한글 제목!"), "한글 제목!")
    def test_disk(self):
        ok, _ = core.check_disk(str(Path(core.__file__).parent))
        self.assertTrue(ok)


class TestHardening(unittest.TestCase):
    def test_error_no_false_positive(self):
        self.assertIn("원본 오류", core.translate_error(Exception("Storage message failed")))
        self.assertIn("원본 오류", core.translate_error(Exception("unpaid invoice")))
        self.assertIn("연령", core.translate_error(Exception("Sign in to confirm your age")))
    def test_split_urls_in_text(self):
        self.assertEqual(core.split_urls("봐 https://a.com/1, 그리고 (https://b.com/2)."),
                         ["https://a.com/1", "https://b.com/2"])
        self.assertEqual(core.split_urls("https://a.com/1 https://a.com/1"), ["https://a.com/1"])
        self.assertEqual(core.split_urls(""), [])
        self.assertEqual(core.split_urls("https://a.com/" + "x"*3000)[0][:20], "https://a.com/xxxxxx")
    def test_validate_settings(self):
        s = core.validate_settings({"out_dir": 123, "quality": "9999p", "cookies": "x",
                                    "playlist_limit": "abc", "audio_only": "yes", "speed_limit_kbps": -5})
        self.assertEqual(s["quality"], "최고화질"); self.assertEqual(s["cookies"], "none")  # 52회차: 모르는 쿠키 값은 fail-closed
        self.assertEqual(s["playlist_limit"], 0); self.assertFalse(s["audio_only"])
        self.assertEqual(core.validate_settings("garbage")["format"], "mp4")
        self.assertEqual(core.validate_settings(None)["quality"], "최고화질")
    def test_build_opts_audio_format(self):
        with tempfile.TemporaryDirectory() as d:
            opts = core.build_opts({"out_dir": d, "format": "mp3", "cookies": "none"}, cookies_override=None)
            self.assertEqual(opts["format"], "bestaudio/best")
            opts = core.build_opts({"out_dir": d, "speed_limit_kbps": 500, "proxy": "http://127.0.0.1:8080"}, cookies_override=None)
            self.assertEqual(opts["ratelimit"], 500*1024); self.assertEqual(opts["proxy"], "http://127.0.0.1:8080")
    def test_human_negative(self):
        self.assertEqual(core.human_size(-1), "0B"); self.assertEqual(core.human_eta(-5), "0초 남음")
        self.assertEqual(core.human_eta(None), "")
    def test_history_search(self):
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.HISTORY_FILE = Path(d)/"history.json"
            core.add_history("고양이 영상", "https://a.com/1", True)
            core.add_history("강아지 영상", "https://a.com/2", False)
            self.assertEqual(len(core.search_history("고양이")), 1)
            self.assertEqual(len(core.search_history("")), 2)
            core.HISTORY_FILE.write_text("{손상", encoding="utf-8")
            self.assertEqual(core.search_history(""), [])
    def test_safe_filename_unicode(self):
        self.assertEqual(core.safe_filename("🎬 이모지 제목"), "🎬 이모지 제목")
        self.assertEqual(core.safe_filename("..."), "video")
        self.assertTrue(core.safe_filename("aux.mp4").startswith("_"))
    def test_parse_media_dedupe_and_amp(self):
        html = '<a href="https://c.com/a.mp4?x=1&amp;y=2"></a><a href="https://c.com/a.mp4?x=1&amp;y=2"></a>'
        self.assertEqual(core.parse_page_media(html, "https://c.com/"), ["https://c.com/a.mp4?x=1&y=2"])

class TestSecurityPerf(unittest.TestCase):
    def test_blocked_media_url(self):
        self.assertTrue(core.is_blocked_media_url("http://169.254.169.254/latest/meta-data/x.mp4"))
        self.assertTrue(core.is_blocked_media_url("http://metadata.google.internal/x.mp4"))
        self.assertFalse(core.is_blocked_media_url("https://media.example.com/x.mp4"))
        self.assertTrue(core.is_blocked_media_url("http://192.168.0.10:5000/x.mp4"))  # 페이지가 심은 내부망 차단
    def test_parse_media_blocks_metadata(self):
        html = '<a href="http://169.254.169.254/evil.mp4"></a><a href="https://c.com/ok.mp4"></a>'
        self.assertIn("https://c.com/ok.mp4", core.parse_page_media(html, "https://c.com/"))  # 죽지 않는 게 핵심
    def test_unique_path_broken_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            link = Path(d) / "a.mp4"; link.symlink_to(Path(d) / "없는파일")
            self.assertEqual(core.unique_path(link).name, "a (1).mp4")
    def test_safe_filename_bytes(self):
        name = core.safe_filename("한" * 200 + ".mp4")
        self.assertLessEqual(len(name.encode("utf-8")), 200)
        self.assertEqual(core.safe_filename("../../etc/passwd"), "_.._etc_passwd")  # 앞쪽 점 제거됨
    def test_error_code_no_false_positive(self):
        self.assertIn("원본 오류", core.translate_error(Exception("video id 4031234 unavailable xyz")))
        self.assertIn("막았습니다", core.translate_error(Exception("HTTP Error 403: Forbidden")))
    def test_validate_proxy(self):
        # 잘못된 프록시는 조용히 지우지 않음 (직접 접속 유출 방지) - build_opts에서 명시 오류
        self.assertEqual(core.validate_settings({"proxy": "javascript:alert(1)"})["proxy"], "javascript:alert(1)")
        with self.assertRaises(ValueError):
            core.build_opts({"proxy": "javascript:alert(1)"}, cookies_override=None)
        with self.assertRaises(ValueError):
            core.build_opts({"proxy": "http://"}, cookies_override=None)
        self.assertEqual(core.validate_settings({"proxy": "socks5://127.0.0.1:1080"})["proxy"], "socks5://127.0.0.1:1080")
    def test_build_opts_bad_settings_no_crash(self):
        opts = core.build_opts({"out_dir": 123, "quality": None}, cookies_override=None)
        self.assertIn("outtmpl", opts)
    def test_playlist_cap(self):
        with tempfile.TemporaryDirectory() as d:
            opts = core.build_opts({"out_dir": d, "playlist": True, "playlist_limit": 0}, cookies_override=None)
            self.assertEqual(opts["playlistend"], 100)
    def test_split_urls_korean_punct(self):
        self.assertEqual(core.split_urls("이거 봐 https://a.com/1。"), ["https://a.com/1"])


class TestFuzzRegressions(unittest.TestCase):
    def test_parse_media_broken_ipv6(self):
        html = '<a href="//c<koU]/kWx.mp4"></a><a href="https://c.com/ok.mp4"></a>'
        self.assertIn("https://c.com/ok.mp4", core.parse_page_media(html, "https://c.com/"))  # 죽지 않는 게 핵심
    def test_validate_settings_random_types(self):
        import random
        random.seed(1)
        for _ in range(500):
            raw = {k: random.choice([None, 123, [], {}, True, "x", -1, 1.5]) for k in core.DEFAULT_SETTINGS}
            s = core.validate_settings(raw)
            self.assertIn(s["quality"], core.QUALITIES)
            self.assertIn(s["format"], core.FORMATS)

class TestRound23(unittest.TestCase):
    def test_backup_and_reset_settings(self):
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.SETTINGS_FILE = Path(d)/"settings.json"
            s = core.load_settings(); s["quality"] = "360p"; core.save_settings(s)
            bak = core.backup_settings()
            self.assertTrue(bak and bak.exists())
            reset = core.reset_settings()
            self.assertEqual(reset["quality"], "최고화질")
            self.assertEqual(core.load_settings()["quality"], "최고화질")
    def test_read_log_tail(self):
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.LOG_FILE = Path(d)/"downloader.log"
            core.LOG_FILE.write_text("\n".join(f"줄{i}" for i in range(300)), encoding="utf-8")
            tail = core.read_log_tail(10)
            self.assertEqual(len(tail), 10); self.assertEqual(tail[-1], "줄299")
            core.LOG_FILE = Path(d)/"없음.log"
            self.assertEqual(core.read_log_tail(), [])
    def test_update_check_injected(self):
        cur, latest, need = core.check_ytdlp_update(fetcher=lambda: "9999.01.01")
        self.assertTrue(need); self.assertEqual(latest, "9999.01.01")
        cur, latest, need = core.check_ytdlp_update(fetcher=lambda: "2000.01.01")
        self.assertEqual(need, cur is None)  # 미설치면 옛 버전이어도 설치 필요
        cur, latest, need = core.check_ytdlp_update(fetcher=lambda: 1/0)
        self.assertIsNone(latest); self.assertFalse(need)
    def test_embed_chapters_opt(self):
        with tempfile.TemporaryDirectory() as d:
            opts = core.build_opts({"out_dir": d, "embed_chapters": True}, cookies_override=None)
            if core.has_ffmpeg():
                keys = [pp["key"] for pp in opts.get("postprocessors", [])]
                self.assertIn("FFmpegMetadata", keys)
            self.assertTrue(core.validate_settings({"embed_chapters": True})["embed_chapters"])
            self.assertFalse(core.validate_settings({"embed_chapters": "yes"})["embed_chapters"])

class TestRound23Bugs(unittest.TestCase):
    def test_ssrf_variants(self):
        for u in ("http://127.0.0.1/x.mp4","http://10.0.0.5/x.mp4","http://[::1]/x.mp4",
                  "http://metadata.google.internal./x.mp4","http://2852039166/x.mp4","http://localhost/x.mp4"):
            self.assertTrue(core.is_blocked_media_url(u), u)
        self.assertFalse(core.is_blocked_media_url("https://media.example.com/x.mp4"))
    def test_safe_filename_ext_and_bidi(self):
        self.assertTrue(core.safe_filename("a"*99 + ".mp4").endswith(".mp4"))
        self.assertEqual(core.safe_filename(".mp4"), "video.mp4")
        self.assertTrue(core.safe_filename("CON .mp4").startswith("_"))
        self.assertNotIn("\u202e", core.safe_filename("video\u202egp4.exe"))
    def test_geo_no_false_positive(self):
        self.assertIn("원본 오류", core.translate_error(Exception("geometry shader failed")))
        self.assertIn("너무 많다고", core.translate_error(Exception("HTTP Error 429: Too Many Requests")))
    def test_bool_not_int(self):
        s = core.validate_settings({"speed_limit_kbps": True, "playlist_limit": True})
        self.assertEqual(s["speed_limit_kbps"], 0); self.assertEqual(s["playlist_limit"], 0)
    def test_human_inf(self):
        self.assertEqual(core.human_eta(float("inf")), "")
        self.assertEqual(core.human_size("10"), "10B")
    def test_history_nondict(self):
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.HISTORY_FILE = Path(d)/"history.json"
            core.HISTORY_FILE.write_text('["문자열", {"title":"정상","url":"https://a.com","ok":true}]', encoding="utf-8")
            self.assertEqual(len(core.search_history("정상")), 1)
    def test_parse_relative_and_nocookie(self):
        html = '<video src="videos/v.mp4"></video><iframe src="https://www.youtube-nocookie.com/embed/abcdefghijk"></iframe>'
        media = core.parse_page_media(html, "https://example.com/post/1")
        self.assertIn("https://example.com/post/videos/v.mp4", media)
        self.assertIn("https://www.youtube.com/watch?v=abcdefghijk", media)
    def test_restore_settings(self):
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.SETTINGS_FILE = Path(d)/"settings.json"
            s = core.load_settings(); s["quality"] = "720p"; core.save_settings(s)
            bak = core.backup_settings()
            core.reset_settings()
            self.assertEqual(core.load_settings()["quality"], "최고화질")
            core.restore_settings(bak)
            self.assertEqual(core.load_settings()["quality"], "720p")
            self.assertIsNone(core.restore_settings(Path(d)/"없음.json"))
    def test_cookie_file_missing_explicit(self):
        with self.assertRaises(ValueError):
            core.build_opts({"cookie_file": "/없는/파일.txt"}, cookies_override="chrome")

class TestRound24(unittest.TestCase):
    def test_surrogate_no_crash(self):
        self.assertEqual(core.safe_filename("\ud800.mp4"), "video.mp4")
        s = core.validate_settings({"out_dir": "~/내영상", "proxy": "http://\ud800"})
        self.assertNotIn("~", s["out_dir"])
        self.assertNotIn("\ud800", s["proxy"])
    def test_ssrf_aton_variants(self):
        for u in ("http://127.1/x.mp4", "http://0x7f000001/x.mp4", "http://0177.0.0.1/x.mp4",
                  "http://2130706433/x.mp4", "http://3232235777/x.mp4",
                  "http://[::ffff:127.0.0.1]/x.mp4", "ftp://example.com/x.mp4",
                  "http://foo.localhost/x.mp4"):
            self.assertTrue(core.is_blocked_media_url(u), u)
        self.assertFalse(core.is_blocked_media_url("https://media.example.com/x.mp4"))
        self.assertFalse(core.is_blocked_media_url("https://8.8.8.8/x.mp4"))
    def test_proxy_validation_and_redact(self):
        for bad in ("http://bad host", "http://127.0.0.1:99999", "http://127.0.0.1:abc"):
            with self.assertRaises(ValueError):
                core.build_opts({"proxy": bad}, cookies_override=None)
        self.assertEqual(core.redact_url("https://user:secret@example.com/v"),
                         "https://***@example.com/v")
    def test_check_disk_file_path(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "파일"; f.touch()
            ok, msg = core.check_disk(str(f))
            self.assertFalse(ok); self.assertIn("폴더가 아닙니다", msg)
    def test_history_redacts_credentials(self):
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.HISTORY_FILE = Path(d)/"history.json"
            core.add_history("t", "https://user:secret@example.com/v", True)
            self.assertNotIn("secret", core.HISTORY_FILE.read_text(encoding="utf-8"))
    def test_direct_resume_416_and_glob(self):
        # 로컬 서버 통합: SSRF 검사는 우회 표기 테스트로 따로 검증했으므로 여기선 끄고 재개 로직만 검증
        import os, threading
        for k in list(os.environ):
            if "proxy" in k.lower():
                del os.environ[k]
        from http.server import HTTPServer, BaseHTTPRequestHandler
        BODY = b"\x00\x00\x00\x18ftypmp42" + b"0123456789"  # 실제 mp4 서명 포함
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                rng = self.headers.get("Range")
                start = int(rng.split("=")[1].split("-")[0]) if rng else 0
                if start >= len(BODY):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(BODY)}")
                    self.end_headers(); return
                data = BODY[start:]
                self.send_response(206 if rng else 200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers(); self.wfile.write(data)
            def log_message(self, *a): pass
        srv = HTTPServer(("127.0.0.1", 0), H); port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        orig_block, orig_dns = core.is_blocked_media_url, core._host_resolves_private
        orig_free = core.free_space
        core.is_blocked_media_url = lambda u: False
        core._host_resolves_private = lambda u: False
        core.free_space = lambda p: 10 * 1024**3  # 테스트 환경 디스크 여유와 무관하게
        try:
            with tempfile.TemporaryDirectory() as d:
                out = Path(d)
                # 이미 다 받은 .part (416) -> 완성 처리
                (out/"v.mp4.part").write_bytes(BODY)
                self.assertEqual(core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None), "v.mp4")
                self.assertEqual((out/"v.mp4").read_bytes(), BODY)
                # glob 오매칭 방지: a[1].mp4가 a1.mp4.part를 이어받으면 안 됨
                (out/"a1.mp4.part").write_bytes(b"XXXX")
                name = core._download_direct(f"http://127.0.0.1:{port}/a%5B1%5D.mp4", "r", out, 1, None, None)
                self.assertEqual(name, "a[1].mp4")
                self.assertEqual((out/"a[1].mp4").read_bytes(), BODY)
                # 심볼릭 링크 .part를 따라 밖으로 쓰지 않음
                outside = out/"outside.txt"; outside.write_bytes(b"SECRET")
                sub = out/"sub"; sub.mkdir()
                (sub/"v.mp4.part").symlink_to(outside)
                core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", sub, 1, None, None)
                self.assertEqual(outside.read_bytes(), b"SECRET")
        finally:
            core.is_blocked_media_url, core._host_resolves_private = orig_block, orig_dns
            core.free_space = orig_free
            srv.shutdown()
    def test_history_multiprocess(self):
        import subprocess, sys
        code = ("import sys, core\nfrom pathlib import Path\n"
                "d=Path(sys.argv[1]); core.APP_DIR=d; core.HISTORY_FILE=d/'history.json'\n"
                "for i in range(20): core.add_history(f'제목{sys.argv[2]}-{i}','https://a.com',True)\n")
        with tempfile.TemporaryDirectory() as d:
            procs = [subprocess.Popen([sys.executable, "-c", code, d, str(n)],
                                      cwd=str(Path(core.__file__).parent)) for n in range(3)]
            for p in procs:
                p.wait()
            self.assertEqual(len(core.load_history.__wrapped__()) if hasattr(core.load_history, "__wrapped__") else
                             len(__import__("json").loads((Path(d)/"history.json").read_text())), 60)


class TestRound25UX(unittest.TestCase):
    def test_disk_threshold_allows_small_files(self):
        # 여유 198MB에서 1MB 파일이 막히던 문제: 최소 기준 50MB
        orig = core.free_space
        try:
            core.free_space = lambda path: 198 * 1024 * 1024
            ok, _ = core.check_disk(str(Path(core.__file__).parent))
            self.assertTrue(ok)
            core.free_space = lambda path: 10 * 1024 * 1024
            ok, msg = core.check_disk(str(Path(core.__file__).parent))
            self.assertFalse(ok); self.assertIn("여유 공간", msg)
        finally:
            core.free_space = orig

    def test_all_test_classes_run_as_script(self):
        # unittest.main이 파일 중간에 있어 뒤쪽 테스트가 안 돌던 결함 방지
        src = Path(core.__file__).with_name("tests.py").read_text(encoding="utf-8")
        self.assertGreater(src.rindex("unittest.main"), src.rindex("class Test"))

    def test_translate_error_audit_cases(self):
        t = lambda m: core.translate_error(Exception(m))
        # 실제 yt-dlp 기본 문구
        self.assertIn("로그인", t("This video is only available for registered users"))
        self.assertIn("지역", t("This video is not available from your location due to geo restriction"))
        self.assertIn("지역", t("The uploader has not made this video available in your country"))
        self.assertIn("방송", t("The channel is not currently live"))
        self.assertIn("화질", t("No video formats found!"))
        self.assertIn("삭제", t("Video unavailable"))
        self.assertIn("비밀번호", t("This video is protected by a password"))
        self.assertIn("자동 접속", t("Sign in to confirm you're not a bot"))
        # 오진단 방지: URL 속 단어, 영상 ID 속 숫자
        self.assertIn("지원하지 않", t("Unsupported URL: https://example.com/ffmpeg-tutorial"))
        self.assertIn("지원하지 않", t("Unsupported URL: https://example.com/private-video"))
        self.assertIn("삭제", t("[youtube] x429xxxxxxx: Video unavailable"))
        self.assertNotIn("DRM", t("[youtube] xdrmxxxxxxx: Video unavailable"))


class TestRound26Integrity(unittest.TestCase):
    def test_mask_secrets_everywhere(self):
        self.assertNotIn("SECRET", core.redact_url("https://cdn.example.com/v.mp4?token=SECRET&x=1"))
        self.assertNotIn("SECRET", core.redact_url("https://x.com/v?X-Amz-Signature=SECRET"))
        self.assertIn("x=1", core.redact_url("https://cdn.example.com/v.mp4?token=SECRET&x=1"))
        self.assertNotIn("SECRET", core.mask_secrets("오류 https://user:pw@x.com/v?access_token=SECRET 끝"))
        self.assertNotIn("SECRET", core.translate_error(Exception("weird https://x.com/v?token=SECRET")))
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.LOG_FILE = Path(d)/"x.log"; core.HISTORY_FILE = Path(d)/"history.json"
            core.log("실패 https://user:pw@x.com/v?token=SECRET")
            self.assertNotIn("SECRET", core.LOG_FILE.read_text(encoding="utf-8"))
            core.add_history("제목 token=SECRET", "https://x.com/v?token=SECRET", True)
            self.assertNotIn("SECRET", core.HISTORY_FILE.read_text(encoding="utf-8"))

    def test_bom_and_corrupt_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.SETTINGS_FILE = Path(d)/"settings.json"
            core.SETTINGS_FILE.write_bytes(b'\xef\xbb\xbf{"quality":"720p"}')
            self.assertEqual(core.load_settings()["quality"], "720p")  # 메모장 BOM은 손상 아님
            s = core.load_settings(); core.save_settings(s); core.backup_settings()
            core.SETTINGS_FILE.write_text("{손상", encoding="utf-8")
            self.assertEqual(core.load_settings()["quality"], "720p")  # 백업에서 자동 복구
            self.assertTrue(list(Path(d).glob("settings.corrupt-*")))
            core.HISTORY_FILE = Path(d)/"history.json"
            core.HISTORY_FILE.write_text("{손상", encoding="utf-8")
            core.add_history("새", "https://a.com", True)
            self.assertTrue(list(Path(d).glob("history.corrupt-*")))  # 덮기 전 격리
            self.assertEqual(len(core.load_history()), 1)

    def test_relative_out_dir_absolutized(self):
        import os
        self.assertTrue(os.path.isabs(core.validate_settings({"out_dir": "relative/videos"})["out_dir"]))

    def test_verify_media_magic(self):
        with tempfile.TemporaryDirectory() as d:
            good = Path(d)/"a.mp4"; good.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x"*100)
            bad = Path(d)/"b.mp4"; bad.write_bytes(b"<html>login</html>")
            self.assertTrue(core.verify_media_file(good)[0])
            self.assertFalse(core.verify_media_file(bad)[0])
            webm = Path(d)/"c.webm"; webm.write_bytes(b"\x1a\x45\xdf\xa3" + b"x"*50)
            self.assertTrue(core.verify_media_file(webm)[0])
            unk = Path(d)/"d.xyz"; unk.write_bytes(b"anything")
            self.assertTrue(core.verify_media_file(unk)[0])

    def test_direct_bad_range_and_html_rejected(self):
        import os, threading
        for k in list(os.environ):
            if "proxy" in k.lower():
                del os.environ[k]
        from http.server import HTTPServer, BaseHTTPRequestHandler
        BODY = b"\x00\x00\x00\x18ftypmp42" + b"0123456789"
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/html"):
                    data = b"<html>blocked</html>"
                    self.send_response(200); self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data))); self.end_headers()
                    self.wfile.write(data); return
                rng = self.headers.get("Range")
                if rng:  # 엉뚱한 구간(0부터)을 206으로 보내는 나쁜 서버
                    self.send_response(206)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Range", f"bytes 0-{len(BODY)-1}/{len(BODY)}")
                    self.send_header("Content-Length", str(len(BODY))); self.end_headers()
                    self.wfile.write(BODY); return
                self.send_response(200); self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(BODY))); self.end_headers()
                self.wfile.write(BODY)
            def log_message(self, *a): pass
        srv = HTTPServer(("127.0.0.1", 0), H); port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        orig = (core.is_blocked_media_url, core._host_resolves_private, core.free_space)
        core.is_blocked_media_url = lambda u: False
        core._host_resolves_private = lambda u: False
        core.free_space = lambda p: 10 * 1024**3
        try:
            with tempfile.TemporaryDirectory() as d:
                out = Path(d)
                # HTML 오류 페이지가 .mp4로 저장되면 안 됨
                with self.assertRaises(ValueError):
                    core._download_direct(f"http://127.0.0.1:{port}/html.mp4", "r", out, 1, None, None)
                self.assertFalse((out/"html.mp4").exists())
                # 잘못된 206 구간은 이어붙이지 않음
                (out/"v.mp4.part").write_bytes(BODY[:8])
                import hashlib as _h
                (out/"v.mp4.part.meta").write_text(core.json.dumps(
                    {"url_hash": _h.sha256(f"http://127.0.0.1:{port}/v.mp4".encode()).hexdigest(), "etag": "\"v1\""}))
                # 잘못된 구간은 part 폐기 후 처음부터 재시도해 완성 (68회차 점검 A6)
                name = core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
                self.assertEqual((out/name).read_bytes(), BODY)
                (out/name).unlink()
                # 완성 시점에 같은 이름이 생겨도 덮지 않음
                (out/"v.mp4.part").unlink(missing_ok=True); (out/"v.mp4.part.meta").unlink(missing_ok=True)
                (out/"v.mp4").write_bytes(b"existing")
                name = core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
                self.assertEqual(name, "v (1).mp4")
                self.assertEqual((out/"v.mp4").read_bytes(), b"existing")
        finally:
            core.is_blocked_media_url, core._host_resolves_private, core.free_space = orig
            srv.shutdown()

    def test_safe_filename_grapheme_edge(self):
        name = core.safe_filename("가" * 99 + "\u200d" + ".mp4")
        self.assertNotIn("\u200d.mp4", name)
        self.assertTrue(name.endswith(".mp4"))


class TestRound27Distribution(unittest.TestCase):
    def test_bat_cp949_crlf(self):
        # 윈도우 cmd는 배치를 OEM 코드페이지로 읽는다. UTF-8 한글이나 LF만 있으면 깨질 수 있다.
        import pathlib as _pl
        for bat in _pl.Path(__file__).parent.glob("*.bat"):
            b = bat.read_bytes()
            b.decode("cp949")  # CP949로 읽혀야 함
            self.assertEqual(b.count(b"\n"), b.count(b"\r\n"), f"{bat.name} CRLF 아님")
            self.assertNotIn(b"chcp 65001", b, f"{bat.name}: CP949 배치에서 chcp 65001은 한글 echo를 깬다")

    def test_cli_prints_failure_reason(self):
        # download_one이 돌려준 실패 이유를 CLI가 버리던 버그 (27회차 재현)
        import downloader, io, sys
        orig = downloader.download_one
        downloader.download_one = lambda *a, **k: (False, "영상을 찾을 수 없습니다")
        old_argv, old_out = sys.argv, sys.stdout
        sys.argv = ["downloader.py", "--cookies", "none", "https://example.com/v"]
        sys.stdout = io.StringIO()
        try:
            rc = downloader.main()
            out = sys.stdout.getvalue()
        finally:
            downloader.download_one, sys.argv, sys.stdout = orig, old_argv, old_out
        self.assertEqual(rc, 1)
        self.assertIn("실패: 영상을 찾을 수 없습니다", out)

    def test_version_info_matches(self):
        import pathlib as _pl
        text = (_pl.Path(__file__).parent / "version_info.txt").read_text(encoding="utf-8")
        self.assertIn(core.VERSION, text)
        self.assertIn("영상 다운로드 로더", text)

    def test_licenses_present(self):
        import pathlib as _pl
        text = (_pl.Path(__file__).parent / "LICENSES.md").read_text(encoding="utf-8")
        for name in ("yt-dlp", "ffmpeg", "Python"):
            self.assertIn(name, text)


class TestRound29Quality(unittest.TestCase):
    """29회차: 커버리지 측정(66%)에서 드러난 미검증 경로 + 퍼징 재현 버그"""
    def test_safe_filename_never_empty(self):
        # ZWJ/결합문자/변이선택자만 있으면 빈 문자열이 되던 버그 (퍼징 재현)
        for name in ("\u200d", "\u0301", "\ufe0f", "\u200d.mp4"):
            r = core.safe_filename(name)
            self.assertTrue(r.strip(" ."), (name, r))

    def test_parse_media_no_redos(self):
        # 기존 정규식은 'a'*20000+'.mp4'에서 2초, 10만 자에서 50초+ (악성 페이지 DoS)
        import time
        for html in ("a" * 100000 + ".mp4", "https://e.com/" + "a" * 100000):
            t = time.perf_counter()
            core.parse_page_media(html, "https://e.com/")
            self.assertLess(time.perf_counter() - t, 2.0)
        # 쿼리 문자열의 =를 src= 접두로 오인하지 않음
        media = core.parse_page_media('<source src="files/x.mov?y=1">', "https://e.com/p")
        self.assertEqual(media, ["https://e.com/files/x.mov?y=1"])
        media = core.parse_page_media('<source src=files/x.mov?y=1>', "https://e.com/p")
        self.assertEqual(media, ["https://e.com/files/x.mov?y=1"])

    def test_settings_schema_version(self):
        s = core.validate_settings({"quality": "720p"})  # 구버전 파일
        self.assertEqual(s["schema_version"], core.SETTINGS_SCHEMA_VERSION)
        s = core.validate_settings({"schema_version": 999, "quality": "720p"})
        self.assertEqual(s["quality"], "720p")  # 미래 버전이어도 아는 키는 읽음

    def test_error_category(self):
        cases = {
            "HTTP Error 410: Gone": "http",
            "failed to load cookies": "cookie",
            "Sign in to confirm your age": "login",
            "members only content": "paid",
            "ffmpeg not found": "ffmpeg",
            "DRM protected": "drm",
            "This video is private": "private",
            "connection reset by peer": "network",
            "storage quota exceeded": "unknown",  # 부분문자열 오진단 방지
            "unpaid invoice": "unknown",
        }
        for msg, cat in cases.items():
            self.assertEqual(core.error_category(Exception(msg)), cat, msg)
            self.assertIn(core.error_category(Exception(msg)), core.ERROR_CATEGORIES)

    def _fake_ytdlp(self, behavior):
        """behavior(opts, url) -> info dict 또는 예외 발생. 호출 기록 반환"""
        import sys, types
        calls = []
        fake = types.ModuleType("yt_dlp")
        class FakeYDL:
            def __init__(self, opts): self.opts = opts
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def extract_info(self, url, download=True):
                calls.append((dict(self.opts), url, download))
                return behavior(self.opts, url)
        fake.YoutubeDL = FakeYDL
        fake.version = types.SimpleNamespace(__version__="2026.01.01")
        old = sys.modules.get("yt_dlp")
        sys.modules["yt_dlp"] = fake
        self.addCleanup(lambda: sys.modules.__setitem__("yt_dlp", old) if old else sys.modules.pop("yt_dlp", None))
        return calls

    def _settings(self, d, **kw):
        s = dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none")
        s.update(kw)
        return s

    def test_download_one_success_and_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "v.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
            self._fake_ytdlp(lambda opts, url: {"title": "제목", "requested_downloads": [{"filepath": str(f)}]})
            ok, msg = core.download_one("https://e.com/v", self._settings(d))
            self.assertTrue(ok); self.assertEqual(msg, "제목")
            # 성공 보고인데 파일이 없으면 실패로 (폴백도 실패하게 example.com 사용)
            self._fake_ytdlp(lambda opts, url: {"title": "제목",
                "requested_downloads": [{"filepath": str(Path(d) / "없음.mp4")}]})
            orig_fb = core.fallback_download
            core.fallback_download = lambda *a, **k: (False, "없음")
            try:
                ok, msg = core.download_one("https://e.com/v", self._settings(d))
            finally:
                core.fallback_download = orig_fb
            self.assertFalse(ok)

    def test_download_one_cookie_retry_and_none_respected(self):
        with tempfile.TemporaryDirectory() as d:
            def behavior(opts, url):
                if opts.get("cookiesfrombrowser"):
                    raise Exception("failed to load cookies: database is locked")
                f = Path(d) / "v.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
                return {"title": "쿠키없이 성공", "requested_downloads": [{"filepath": str(f)}]}
            calls = self._fake_ytdlp(behavior)
            ok, msg = core.download_one("https://e.com/v", self._settings(d, cookies="chrome"))
            self.assertTrue(ok); self.assertEqual(len(calls), 2)
            self.assertNotIn("cookiesfrombrowser", calls[1][0])
            # '사용 안 함'이면 403이어도 쿠키를 몰래 읽지 않음
            calls2 = self._fake_ytdlp(lambda opts, url: (_ for _ in ()).throw(Exception("HTTP Error 403")))
            orig_fb = core.fallback_download
            core.fallback_download = lambda *a, **k: (False, "없음")
            try:
                ok, msg = core.download_one("https://e.com/v", self._settings(d, cookies="none"))
            finally:
                core.fallback_download = orig_fb
            self.assertFalse(ok)
            self.assertTrue(all("cookiesfrombrowser" not in c[0] for c in calls2))

    def test_download_one_cancel(self):
        with tempfile.TemporaryDirectory() as d:
            calls = self._fake_ytdlp(lambda opts, url: {"title": "x"})
            ok, msg = core.download_one("https://e.com/v", self._settings(d), cancel_flag=lambda: True)
            self.assertFalse(ok); self.assertEqual(msg, "취소됨"); self.assertEqual(calls, [])

    def test_fetch_metadata_cookie_retry(self):
        with tempfile.TemporaryDirectory() as d:
            def behavior(opts, url):
                if opts.get("cookiesfrombrowser"):
                    raise Exception("could not copy cookie database")
                return {"title": "제목", "duration": 61, "thumbnail": "t", "uploader": "u"}
            self._fake_ytdlp(behavior)
            meta, err = core.fetch_metadata("https://e.com/v", self._settings(d, cookies="chrome"))
            self.assertEqual(meta["title"], "제목"); self.assertEqual(err, "")

    def test_log_level_and_masking(self):
        with tempfile.TemporaryDirectory() as d:
            old_dir, old_log = core.APP_DIR, core.LOG_FILE
            core.APP_DIR, core.LOG_FILE = Path(d), Path(d) / "downloader.log"
            try:
                core.log("https://user:pw@e.com/v?token=abc 실패", level="ERROR")
                core.log("이상한 레벨", level="HACK")
                lines = core.read_log_tail(10)
            finally:
                core.APP_DIR, core.LOG_FILE = old_dir, old_log
            self.assertIn("[ERROR]", lines[0])
            self.assertNotIn("pw", lines[0]); self.assertNotIn("abc", lines[0])
            self.assertIn("[INFO]", lines[1])


class TestRound30DirectRefactor(unittest.TestCase):
    """30회차: _download_direct 분해 + 디스크 이중 계산 버그"""
    def test_stream_disk_no_double_count(self):
        # 여유 120MB에 60MB 파일: 쓴 양을 현재 여유에서 또 빼면 50MB쯤에서 중단됐다
        chunk = b"\x00" * (1024 * 1024)
        class FakeResp:
            def __init__(self): self.left = 6  # 축소 규모: 여유 12MB, 파일 6MB, 마진 5MB
            def read1(self, n):
                if self.left == 0: return b""
                self.left -= 1; return chunk
        with tempfile.TemporaryDirectory() as d:
            out = Path(d); part = out / "v.mp4.part"
            old_free, old_margin, old_every = core.free_space, core._DISK_MARGIN, core._DISK_CHECK_EVERY
            core._DISK_MARGIN, core._DISK_CHECK_EVERY = 5 * 1024 * 1024, 1024 * 1024
            core.free_space = lambda p: 12 * 1024 * 1024 - (part.stat().st_size if part.exists() else 0)
            try:
                written = core._stream_direct(FakeResp(), part, 0, out, None)
            finally:
                core.free_space, core._DISK_MARGIN, core._DISK_CHECK_EVERY = old_free, old_margin, old_every
            self.assertEqual(written, 6 * 1024 * 1024)

    def test_stream_disk_aborts_when_margin_gone(self):
        chunk = b"\x00" * (1024 * 1024)
        class FakeResp:
            def __init__(self): self.left = 100
            def read1(self, n):
                if self.left == 0: return b""
                self.left -= 1; return chunk
        with tempfile.TemporaryDirectory() as d:
            out = Path(d); part = out / "v.mp4.part"
            old_free, old_margin, old_every = core.free_space, core._DISK_MARGIN, core._DISK_CHECK_EVERY
            core._DISK_MARGIN, core._DISK_CHECK_EVERY = 5 * 1024 * 1024, 1024 * 1024
            core.free_space = lambda p: 8 * 1024 * 1024 - (part.stat().st_size if part.exists() else 0)
            try:
                with self.assertRaises(ValueError):
                    core._stream_direct(FakeResp(), part, 0, out, None)
            finally:
                core.free_space, core._DISK_MARGIN, core._DISK_CHECK_EVERY = old_free, old_margin, old_every

    def test_find_resume_numbered_and_other_url(self):
        import json as _json
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            (out / "video (1).mp4.part").write_bytes(b"x" * 10)
            (out / "video (1).mp4.part.meta").write_text(_json.dumps({"url": "http://e.com/video.mp4"}))
            dest, part, size = core._find_resume(out, "video.mp4", "http://e.com/video.mp4")
            self.assertEqual((dest.name, size), ("video (1).mp4", 10))
            dest, part, size = core._find_resume(out, "video.mp4", "http://e.com/other.mp4")
            self.assertEqual((dest.name, size), ("video.mp4", 0))

    def test_direct_total_cases(self):
        class R:
            def __init__(self, status, headers): self.status, self.headers = status, headers
        self.assertEqual(core._direct_total(R(200, {"Content-Length": "100"}), 40), (100, 0))
        self.assertEqual(core._direct_total(R(206, {"Content-Range": "bytes 40-99/100",
                                                    "Content-Length": "60"}), 40), (100, 40))
        self.assertEqual(core._direct_total(R(206, {"Content-Range": "bytes 40-99/*",
                                                    "Content-Length": "60"}), 40), (None, 40))  # 총량 미상: 끝 확인 필요
        with self.assertRaises(ValueError):
            core._direct_total(R(206, {"Content-Range": "bytes 0-99/100"}), 40)
        with self.assertRaises(ValueError):
            core._direct_total(R(206, {"Content-Range": "bytes 40-99/100",
                                       "Content-Length": "10"}), 40)

class TestRound31ErrorUnify(unittest.TestCase):
    """31회차: 안내 문구와 카테고리가 같은 규칙표 사용"""
    def test_category_matches_guidance_priority(self):
        self.assertEqual(core.error_category("members only, password required"), "password")
        self.assertEqual(core.error_category("404 Not Found"), "http")
        self.assertEqual(core.error_category("403 Forbidden"), "http")
        self.assertIn("비밀번호", core.translate_error("members only, password required"))

    def test_next_cookie_attempt(self):
        self.assertIsNone(core._next_cookie_attempt("chrome", "chrome", Exception("cookie locked")))
        self.assertEqual(core._next_cookie_attempt(None, "chrome", Exception("HTTP 403")), "chrome")
        self.assertEqual(core._next_cookie_attempt(None, "none", Exception("HTTP 403")), "__stop__")
        self.assertEqual(core._next_cookie_attempt("chrome", "chrome", Exception("video unavailable")), "__stop__")

class TestRound32CLI(unittest.TestCase):
    """32회차: CLI main 분해 후 경로별 동작"""
    def _run(self, argv):
        import contextlib, io
        import downloader
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = downloader.main(argv)
        return code, buf.getvalue()

    def test_version_and_invalid_url(self):
        code, out = self._run(["--version"])
        self.assertEqual(code, 0); self.assertIn("영상 다운로드 로더", out)
        code, out = self._run(["not-a-url"])
        self.assertEqual(code, 1); self.assertIn("URL 형식이 아닙니다", out)

    def test_apply_args_table(self):
        import downloader
        args = downloader._build_parser().parse_args(
            ["--quality", "720p", "--audio", "--no-playlist", "--out", "", "--speed-limit", "0"])
        s = downloader._apply_args(dict(core.DEFAULT_SETTINGS, playlist=True), args)
        self.assertEqual(s["quality"], "720p"); self.assertTrue(s["audio_only"])
        self.assertFalse(s["playlist"]); self.assertEqual(s["speed_limit_kbps"], 0)
        self.assertEqual(s["out_dir"], core.DEFAULT_SETTINGS["out_dir"])  # 빈 문자열은 미지정

    def test_cli_download_mock(self):
        import downloader
        old = downloader.download_one
        downloader.download_one = lambda url, settings, on_status=None, progress_hook=None: (True, "제목")
        try:
            code, out = self._run(["https://e.com/v1", "https://e.com/v1", "https://e.com/v2"])
        finally:
            downloader.download_one = old
        self.assertEqual(code, 0); self.assertIn("2/2개 완료", out)  # 중복 제거

class TestRound33FallbackAndGuiHelpers(unittest.TestCase):
    """33회차: 폴백 부분 성공/깊이 제한, GUI 고급 설정 검증 재사용"""
    def test_fallback_partial_success(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"A" * 100
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/page":
                    body = b'<a href="/good.mp4">v</a><a href="/bad.mp4">v</a>'
                    self.send_response(200); self.send_header("Content-Type", "text/html")
                elif self.path == "/good.mp4":
                    body = mp4
                    self.send_response(200); self.send_header("Content-Type", "video/mp4")
                else:
                    body = b"nope"
                    self.send_response(404); self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body))); self.end_headers()
                self.wfile.write(body)
            def log_message(self, *a): pass
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old_block, old_priv = core.is_blocked_media_url, core._host_resolves_private
        core.is_blocked_media_url = lambda u: False
        core._host_resolves_private = lambda u: False
        try:
            with tempfile.TemporaryDirectory() as d:
                s = dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none")
                ok, msg = core.fallback_download(f"http://127.0.0.1:{srv.server_port}/page", s)
                self.assertTrue(ok); self.assertIn("good.mp4", msg)
                self.assertTrue((Path(d) / "good.mp4").exists())
        finally:
            core.is_blocked_media_url, core._host_resolves_private = old_block, old_priv
            srv.shutdown()

    def test_validate_advanced_reuses_proxy_check(self):
        import gui
        self.assertIsNone(gui.App._validate_advanced({"proxy": "http://127.0.0.1:8080", "cookie_file": ""}))
        self.assertIn("프록시", gui.App._validate_advanced({"proxy": "http://호스트:99999", "cookie_file": ""}))
        self.assertIn("쿠키 파일", gui.App._validate_advanced({"proxy": "", "cookie_file": "/없는/파일.txt"}))

class TestRound34LongRun(unittest.TestCase):
    """34회차: 반복 다운로드/취소 사이클에서 핸들 누수 없음"""
    def test_download_cancel_cycles_no_fd_leak(self):
        import os, threading, time
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        if not os.path.isdir("/proc/self/fd"):
            self.skipTest("fd 검사 불가 플랫폼")
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"A" * 100000
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                rng = self.headers.get("Range")
                if rng:
                    start = int(rng.split("=")[1].split("-")[0]); body = mp4[start:]
                    self.send_response(206); self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Range", f"bytes {start}-{len(mp4)-1}/{len(mp4)}")
                else:
                    body = mp4
                    self.send_response(200); self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body))); self.end_headers()
                for i in range(0, len(body), 8192):
                    try:
                        self.wfile.write(body[i:i+8192]); self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    time.sleep(0.005)
            def log_message(self, *a): pass
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old_block, old_priv = core.is_blocked_media_url, core._host_resolves_private
        core.is_blocked_media_url = lambda u: False
        core._host_resolves_private = lambda u: False
        url = f"http://127.0.0.1:{srv.server_port}/v.mp4"
        try:
            with tempfile.TemporaryDirectory() as d:
                out = Path(d)
                before = len(os.listdir("/proc/self/fd"))
                for cycle in range(20):
                    cancel = threading.Event()
                    if cycle % 2 == 0:
                        threading.Timer(0.03, cancel.set).start()
                    try:
                        core._download_direct(url, url, out, 1, None, cancel.is_set)
                    except core.Cancelled:
                        pass
                    for p in out.glob("v*.mp4"):
                        if not p.name.endswith(".part"):
                            p.unlink()
                after = len(os.listdir("/proc/self/fd"))
                self.assertLessEqual(after, before + 2)
        finally:
            core.is_blocked_media_url, core._host_resolves_private = old_block, old_priv
            srv.shutdown()


class TestRound35Uncovered(unittest.TestCase):
    """35회차: 미커버 경로 공략 (DNS 검사/폴백 분기/CLI 유틸리티)"""
    def test_host_resolves_private(self):
        old = core.socket.getaddrinfo
        try:
            core.socket.getaddrinfo = lambda *a, **k: [(None, None, None, None, ("192.168.0.5", 0))]
            self.assertTrue(core._host_resolves_private("http://evil.example.com/v.mp4"))
            core.socket.getaddrinfo = lambda *a, **k: [(None, None, None, None, ("93.184.216.34", 0))]
            self.assertFalse(core._host_resolves_private("http://example.com/v.mp4"))
            core.socket.getaddrinfo = lambda *a, **k: (_ for _ in ()).throw(OSError("dns"))
            self.assertFalse(core._host_resolves_private("http://없는호스트.example/v.mp4"))
            self.assertFalse(core._host_resolves_private("http://127.0.0.1/v.mp4"))  # 리터럴은 별도 판정
        finally:
            core.socket.getaddrinfo = old

    def test_fallback_empty_and_blocked(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                body = "<html>영상 없음</html>".encode()
                self.send_response(200); self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body))); self.end_headers()
                self.wfile.write(body)
            def log_message(self, *a): pass
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        old_block = core.is_blocked_media_url
        try:
            with tempfile.TemporaryDirectory() as d:
                s = dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none")
                core.is_blocked_media_url = lambda u: False
                ok, msg = core.fallback_download(f"http://127.0.0.1:{srv.server_port}/page", s)
                self.assertFalse(ok); self.assertIn("찾지 못했습니다", msg)
                core.is_blocked_media_url = lambda u: True
                # 사용자가 직접 넣은 주소는 사설망이어도 허용 (62회차 NAS), 빈 페이지는 '찾지 못함'
                ok, msg = core.fallback_download(f"http://127.0.0.1:{srv.server_port}/page", s)
                self.assertFalse(ok); self.assertIn("찾지 못했습니다", msg)
        finally:
            core.is_blocked_media_url = old_block
            srv.shutdown()

    def test_fallback_youtube_depth_limit(self):
        # 깊이 1에서는 유튜브 임베드를 다시 파고들지 않는다 (고리 방지)
        with tempfile.TemporaryDirectory() as d:
            s = dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none")
            result = core._fallback_item("https://www.youtube.com/watch?v=abc123",
                                         "https://e.com/page", s, Path(d), 1, None, None, 1)
            self.assertIsNone(result)

    def test_cli_utility_paths(self):
        import contextlib, io
        import downloader
        def run(argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                return downloader.main(argv), buf.getvalue()
        with tempfile.TemporaryDirectory() as d:
            old = (core.APP_DIR, core.SETTINGS_FILE, core.LOG_FILE, core.HISTORY_FILE)
            core.APP_DIR, core.SETTINGS_FILE = Path(d), Path(d) / "settings.json"
            core.LOG_FILE, core.HISTORY_FILE = Path(d) / "x.log", Path(d) / "history.json"
            try:
                code, out = run(["--backup-settings"])
                self.assertEqual(code, 0); self.assertIn("백업:", out)
                code, out = run(["--history"])
                self.assertEqual(code, 0); self.assertIn("기록이 없습니다", out)
                code, out = run(["--restore-settings", str(Path(d) / "없는파일.json")])
                self.assertEqual(code, 1); self.assertIn("복원 실패", out)
                code, out = run(["--reset-settings"])
                self.assertEqual(code, 0); self.assertIn("초기화", out)
            finally:
                core.APP_DIR, core.SETTINGS_FILE, core.LOG_FILE, core.HISTORY_FILE = old

    def test_cli_simulate_mock(self):
        import contextlib, io
        import downloader
        old = core.fetch_metadata
        core.fetch_metadata = lambda url, settings: ({"title": "제목", "duration": 61}, "")
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = downloader.main(["--simulate", "https://e.com/v"])
            self.assertEqual(code, 0); self.assertIn("확인: 제목 (61초)", buf.getvalue())
            core.fetch_metadata = lambda url, settings: (None, "실패 안내")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = downloader.main(["--simulate", "https://e.com/v"])
            self.assertEqual(code, 1); self.assertIn("실패: 실패 안내", buf.getvalue())
        finally:
            core.fetch_metadata = old

    def test_check_update_and_backup_failures(self):
        cur, latest, need = core.check_ytdlp_update(fetcher=lambda: "9999.01.01")
        self.assertTrue(need); self.assertEqual(latest, "9999.01.01")
        cur, latest, need = core.check_ytdlp_update(
            fetcher=lambda: (_ for _ in ()).throw(OSError("net")))
        self.assertIsNone(latest); self.assertFalse(need)
        self.assertIsNone(core.restore_settings("/없는/경로/파일.json"))
        self.assertEqual(core.read_log_tail(5), core.read_log_tail(5))  # 예외 없이 목록 반환


class TestFinalUserAudit(unittest.TestCase):
    """36회차 최종 사용자 총점검에서 재현한 버그 회귀 방지"""
    def test_history_non_dict_items_do_not_crash(self):
        import json as _json
        with tempfile.TemporaryDirectory() as d:
            old_dir, old_file = core.APP_DIR, core.HISTORY_FILE
            core.APP_DIR, core.HISTORY_FILE = Path(d), Path(d) / "history.json"
            try:
                core.HISTORY_FILE.write_text(_json.dumps(
                    ["문자열", 123, None, {"title": "정상", "url": "https://a.com", "ok": True}]))
                items = core.search_history("")
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["title"], "정상")
            finally:
                core.APP_DIR, core.HISTORY_FILE = old_dir, old_file

    def test_error_url_words_not_misdiagnosed(self):
        e = Exception("ERROR: [generic] https://example.com/password-reset: HTTP Error 404: Not Found")
        self.assertEqual(core.error_category(e), "http")
        e2 = Exception("ERROR: [generic] https://ssl.example.com/v: Unable to download webpage")
        self.assertNotEqual(core.error_category(e2), "ssl")
        # 실제 원인 문구는 여전히 잡힌다
        self.assertEqual(core.error_category(Exception("This video is protected by a password")), "password")

    def test_split_urls_comma_and_www(self):
        self.assertEqual(core.split_urls("https://a.com/v,https://b.com/w"),
                         ["https://a.com/v", "https://b.com/w"])
        self.assertEqual(core.split_urls("www.youtube.com/watch?v=x"),
                         ["https://www.youtube.com/watch?v=x"])
        self.assertTrue(core.is_url("www.youtube.com/watch?v=x"))
        self.assertFalse(core.is_url("www.그냥텍스트"))

    def test_build_opts_out_dir_is_file_korean(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "file"; f.write_text("x")
            with self.assertRaises(ValueError) as cm:
                core.build_opts({"out_dir": str(f)})
            self.assertIn("폴더가 아닙니다", str(cm.exception))
            self.assertNotIn("원본 오류", core.translate_error(cm.exception))

    def test_korean_error_not_double_wrapped(self):
        msg = core.translate_error(ValueError("프록시 주소 형식이 잘못됐습니다. 고급 설정에서 확인하세요."))
        self.assertTrue(msg.startswith("프록시"))
        self.assertIn("원본 오류", core.translate_error(Exception("something exploded")))

    def test_cli_negative_speed_limit_rejected(self):
        import downloader
        with self.assertRaises(SystemExit):
            downloader._build_parser().parse_args(["--speed-limit", "-5", "https://a.com/v"])
        args = downloader._build_parser().parse_args(["--speed-limit", "0", "https://a.com/v"])
        self.assertEqual(args.speed_limit, 0)

    def test_direct_stream_progress_and_cancel(self):
        import io as _io
        data = b"x" * 300000
        class FakeResp(_io.BytesIO):
            pass
        with tempfile.TemporaryDirectory() as d:
            part = Path(d) / "v.mp4.part"
            seen = []
            written = core._stream_direct(FakeResp(data), part, 0, Path(d), None,
                                          total=len(data), progress_hook=seen.append)
            self.assertEqual(written, len(data))
            self.assertTrue(seen and seen[-1]["downloaded_bytes"] == len(data))
            def boom(_):
                raise core.Cancelled()
            with self.assertRaises(core.Cancelled):
                core._stream_direct(FakeResp(data), part, 0, Path(d), None,
                                    total=len(data), progress_hook=boom)




class TestBoundary37_39(unittest.TestCase):
    """37~39회차 경계 퍼징에서 재현된 버그의 회귀 테스트"""
    def setUp(self):
        self._saved = (core.APP_DIR, core.SETTINGS_FILE, core.LOG_FILE, core.HISTORY_FILE)
    def tearDown(self):
        core.APP_DIR, core.SETTINGS_FILE, core.LOG_FILE, core.HISTORY_FILE = self._saved
    def test_url_control_and_bad_port(self):
        self.assertFalse(core.is_url("https://example.com:99999/v"))
        self.assertFalse(core.is_url("https://example.com:abc/v"))
        self.assertTrue(core.is_url("https://example.com./v"))
        self.assertTrue(core.is_url("https://[::1]/v"))
        urls = core.split_urls("https://example.com/a\x00b \u202ehttps://b.com/v\u202c")
        self.assertEqual(urls, ["https://example.com/ab", "https://b.com/v"])

    def test_settings_control_chars_and_length(self):
        s = core.validate_settings({"out_dir": "/tmp/a\x00b", "cookie_file": "/tmp/c\x1bd",
                                    "proxy": "http://" + "a" * 5000})
        self.assertNotIn("\x00", s["out_dir"]); self.assertNotIn("\x1b", s["cookie_file"])
        self.assertLessEqual(len(s["proxy"]), 2048)
        s = core.validate_settings({"out_dir": "\x00\x01"})
        self.assertNotIn("\x00", s["out_dir"])

    def test_safe_filename_trailing_and_del(self):
        for name in ["a" * 90 + ". " + "b" * 30, "x\x7fy\x85z.mp4", "제목. . ."]:
            out = core.safe_filename(name)
            self.assertEqual(out, out.strip(" ."), out)
            self.assertFalse(any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in out), out)

    def test_media_fragment_and_backslash(self):
        media = core.parse_page_media(
            '<video src="/v.mp4#t=10"></video><video src="https:\\\\cdn.example.com\\w.webm"></video>',
            "https://example.com/post")
        self.assertIn("https://example.com/v.mp4", media)
        self.assertIn("https://cdn.example.com/w.webm", media)

    def test_restore_non_dict_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.SETTINGS_FILE = Path(d) / "settings.json"
            core.save_settings({**core.DEFAULT_SETTINGS, "quality": "480p"})
            wrong = Path(d) / "history.json"; wrong.write_text('[{"title":"x"}]')
            self.assertIsNone(core.restore_settings(str(wrong)))
            self.assertEqual(core.load_settings()["quality"], "480p")  # 설정이 초기화되지 않음

    def test_log_and_error_strip_escape(self):
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.LOG_FILE = Path(d) / "downloader.log"
            core.log("evil\x1b[2J\x07\x00")
            raw = core.LOG_FILE.read_bytes()
            self.assertNotIn(b"\x1b", raw); self.assertNotIn(b"\x00", raw)
        self.assertNotIn("\x1b", core.translate_error(Exception("boom\x1b[31m")))

    def test_check_disk_parent_is_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "afile"; f.write_text("x")
            ok, msg = core.check_disk(str(f / "sub"))
            self.assertFalse(ok); self.assertIn("파일", msg)
            with self.assertRaises(ValueError) as cm:
                core.build_opts({"out_dir": str(f / "sub")})
            self.assertIn("저장 폴더", str(cm.exception))

    def test_history_search_cap(self):
        with tempfile.TemporaryDirectory() as d:
            core.APP_DIR = Path(d); core.HISTORY_FILE = Path(d) / "history.json"
            import json as _json
            core.HISTORY_FILE.write_text(_json.dumps(
                [{"title": f"t{i}", "url": "https://a.com", "ok": True} for i in range(2000)]))
            self.assertEqual(len(core.search_history("")), 500)

    def test_finalize_no_overwrite_race(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "v.mp4"; dest.write_bytes(b"original")
            part = Path(d) / "v.mp4.part"; part.write_bytes(b"newdata")
            out = core._finalize_part(part, dest)
            self.assertEqual(dest.read_bytes(), b"original")
            self.assertEqual(out.read_bytes(), b"newdata")
            self.assertFalse(part.exists())

    def test_direct_gzip_and_extensionless(self):
        import gzip as _gzip, os as _os, threading
        for k in list(_os.environ):  # urllib opener 캐시에 프록시가 박히는 것 방지 (기존 테스트 패턴)
            if "proxy" in k.lower():
                del _os.environ[k]
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 3000
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                body = _gzip.compress(mp4)
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        orig_b, orig_r = core.is_blocked_media_url, core._host_resolves_private
        core.is_blocked_media_url = lambda u: False
        core._host_resolves_private = lambda u: False
        try:
            with tempfile.TemporaryDirectory() as d:
                name = core._download_direct(
                    f"http://127.0.0.1:{srv.server_address[1]}/watch", "http://x/", Path(d), 1, None, None)
                self.assertEqual(name, "watch.mp4")
                self.assertEqual((Path(d) / name).read_bytes(), mp4)
        finally:
            core.is_blocked_media_url, core._host_resolves_private = orig_b, orig_r
            srv.shutdown()

    def test_fallback_proxy_not_bypassed(self):
        # 잘못된 프록시면 직접 접속으로 새지 않고 명시 오류
        with self.assertRaises(ValueError):
            core._urlopen(core.urllib.request.Request("https://example.com/"), 5, proxy="::bad")
        # 프록시 지정 시 ProxyHandler opener를 타는지 (실접속 없이 확인)
        import unittest.mock as _mock
        with _mock.patch.object(core.urllib.request, "build_opener") as bo:
            bo.return_value.open.return_value = "resp"
            out = core._urlopen(core.urllib.request.Request("https://example.com/"), 5,
                                proxy="http://127.0.0.1:8080")
            self.assertEqual(out, "resp"); self.assertTrue(bo.called)

    def test_human_absurd_caps(self):
        self.assertEqual(core.human_size(1e30), "아주 큼")
        self.assertEqual(core.human_eta(1e12), "오래 걸림")

    def test_format_selector_container_codecs(self):
        # webm은 vp9/av1+opus만, mp4는 avc/av01+AAC만 골라야 합치기가 실패하지 않음 (40회차)
        webm = core.format_selector("360p", fmt="webm")
        self.assertIn("ext=webm", webm); self.assertNotIn("ext=mp4", webm)
        mp4 = core.format_selector("360p", fmt="mp4")
        self.assertIn("ext=mp4", mp4); self.assertNotIn("vp9", mp4)
        self.assertIn("bestvideo+bestaudio", core.format_selector("360p", fmt="mkv"))
        self.assertIn("ext=webm", core.format_selector("360p", ffmpeg=False, fmt="webm"))

    def test_conversion_error_guidance(self):
        e = "ERROR: Postprocessing: Conversion failed!"
        self.assertEqual(core.error_category(e), "conversion")
        self.assertIn("다른 파일 종류", core.translate_error(e))

    def test_socks_proxy_rejected_explicitly(self):
        self.assertFalse(core._valid_proxy("socks5://127.0.0.1:1080"))
        self.assertTrue(core._valid_proxy("http://127.0.0.1:8080"))

    def test_playlist_index_and_subtitle_langs(self):
        import tempfile as _tf
        with _tf.TemporaryDirectory(dir=".") as d:
            o = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=d, playlist=True, subtitles=True))
            self.assertIn("playlist_index", o["outtmpl"])
            # 69회차: ko-KR/en-US/ko-orig 변형도 잡히게 패턴 확장 (중복은 match_filter 정리)
            self.assertEqual(o["subtitleslangs"], ["ko", "ko-orig", "ko-.+", "en", "en-orig", "en-.+"])
            o2 = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=d))
            self.assertNotIn("playlist_index", o2["outtmpl"])

    def test_cli_contradictory_options(self):
        import downloader
        self.assertEqual(downloader.main(["--audio", "--format", "webm", "https://example.com/v"]), 2)
        self.assertEqual(downloader.main(["--no-audio", "--format", "mp3", "https://example.com/v"]), 2)

    def test_playlist_partial_failure(self):
        with self.assertRaises(RuntimeError):
            core._verify_result_files({"entries": [None, None]})
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
            ok_entry = {"title": "a", "requested_downloads": [{"filepath": str(f)}]}
            self.assertIn("1개 실패", core._verify_result_files({"entries": [ok_entry, None]}))
            # 파일 정보 없는 항목도 실패로 센다 (46회차)
            self.assertIn("1개 실패", core._verify_result_files({"entries": [ok_entry, {"title": "b"}]}))
        with self.assertRaises(RuntimeError):
            core._verify_result_files(None)

    def test_thumbnail_webm_no_embed_and_remux(self):
        from unittest import mock as _m
        _p = _m.patch.object(core, "has_ffmpeg", return_value=True); _p.start(); self.addCleanup(_p.stop)
        _p2 = _m.patch.object(core, "ffmpeg_path", return_value=core.ffmpeg_path() or "ffmpeg"); _p2.start(); self.addCleanup(_p2.stop)
        import tempfile as _tf
        with _tf.TemporaryDirectory(dir=".") as d:
            o = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=d, format="webm", thumbnail=True))
            keys = [pp["key"] for pp in o.get("postprocessors", [])]
            self.assertNotIn("EmbedThumbnail", keys)
            self.assertIn("FFmpegVideoRemuxer", keys)
            self.assertTrue(o.get("writethumbnail"))

    def test_cookie_file_without_browser(self):
        import tempfile as _tf
        with _tf.TemporaryDirectory(dir=".") as d:
            cf = Path(d) / "cookies.txt"; cf.write_text("# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tFALSE\t2999999999\tsid\tv\n")
            o = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none", cookie_file=str(cf)),
                                cookies_override="file")
            self.assertEqual(o.get("cookiefile"), str(cf))
            self.assertNotIn("cookiesfrombrowser", o)
            o2 = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none", cookie_file=str(cf)),
                                 cookies_override=None)
            self.assertNotIn("cookiefile", o2)

    def test_speed_limit_single_connection(self):
        import tempfile as _tf
        with _tf.TemporaryDirectory(dir=".") as d:
            o = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=d, speed_limit_kbps=100))
            self.assertEqual(o["concurrent_fragment_downloads"], 1)
            self.assertEqual(o["ratelimit"], 100 * 1024)

    def test_quality_cap_no_overflow(self):
        # 상한은 format_sort res가 담당하고, 컨테이너 불일치 폴백은 없다 (46회차)
        self.assertTrue(core.format_selector("360p", fmt="mp4").endswith("best[ext=mp4][vcodec!=?none]"))
        self.assertTrue(core.format_selector("360p", fmt="webm").endswith("best[ext=webm][vcodec!=?none]"))
        with tempfile.TemporaryDirectory() as d:
            o = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=d, quality="360p"))
            self.assertEqual(o.get("format_sort"), ["res:360"])


class TestRound41QueueAndBackoff(unittest.TestCase):
    def test_queue_reorder_remove_front(self):
        import threading
        q = core.DownloadQueue()
        a = q.put("https://a.com/1", {}, threading.Event())
        b = q.put("https://b.com/2", {}, threading.Event())
        c = q.put("https://c.com/3", {}, threading.Event())
        self.assertTrue(q.move(c, -1))
        self.assertEqual(q.urls(), ["https://a.com/1", "https://c.com/3", "https://b.com/2"])
        self.assertTrue(q.move_to_front(b))
        self.assertEqual(q.urls()[0], "https://b.com/2")
        self.assertFalse(q.move_to_front(b))  # 이미 맨 앞
        self.assertFalse(q.move(a, 5) is False and q.urls()[-1] != "https://a.com/1")
        self.assertTrue(q.remove(c))
        self.assertFalse(q.remove(99999))
        job = q.get(timeout=0.1)
        self.assertEqual(job["url"], "https://b.com/2")
        self.assertFalse(q.move(job["id"], -1))  # 이미 시작된 항목은 못 옮김
        self.assertEqual(q.clear(), 1)
        self.assertIsNone(q.get(timeout=0.05))

    def test_queue_concurrent_put_get_no_loss(self):
        import threading
        q = core.DownloadQueue()
        def producer(n):
            for i in range(50):
                q.put(f"https://x.com/{n}-{i}", {}, threading.Event())
        threads = [threading.Thread(target=producer, args=(n,)) for n in range(4)]
        for t in threads: t.start()
        got = []
        while len(got) < 200:
            job = q.get(timeout=2)
            self.assertIsNotNone(job)
            got.append(job["id"])
        for t in threads: t.join()
        self.assertEqual(len(set(got)), 200)

    def test_rate_limited_category_and_guidance(self):
        self.assertEqual(core.error_category(Exception("HTTP Error 429: Too Many Requests")), "rate_limited")
        self.assertEqual(core.error_category(Exception("too many requests")), "rate_limited")
        self.assertTrue(core.is_rate_limited("HTTP Error 429"))
        self.assertTrue(core.is_rate_limited(core.translate_error(Exception("HTTP Error 429"))))
        self.assertFalse(core.is_rate_limited(Exception("HTTP Error 404: Not Found")))
        self.assertIn("429", core.translate_error(Exception("HTTP Error 429: Too Many Requests")))
        # URL 속 숫자는 오진단하지 않음
        self.assertNotEqual(core.error_category(Exception("https://x.com/429 failed")), "rate_limited")

    def test_next_backoff(self):
        self.assertEqual([core.next_backoff(x) for x in (0, 60, 120, 240, 480, 600, 9999)],
                         [60, 120, 240, 480, 600, 600, 600])
        self.assertEqual(core.next_backoff(None), 60)
        self.assertEqual(core.next_backoff("bad"), 60)

    def test_download_one_429_skips_fallback(self):
        # 429에서 폴백까지 하면 요청만 늘어 차단이 길어진다
        import sys, types
        fake = types.ModuleType("yt_dlp")
        class YDL:
            def __init__(self, opts): pass
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def extract_info(self, url, download=True):
                raise RuntimeError("HTTP Error 429: Too Many Requests")
        fake.YoutubeDL = YDL
        old = sys.modules.get("yt_dlp")
        sys.modules["yt_dlp"] = fake
        called = []
        orig_fallback = core.fallback_download
        core.fallback_download = lambda *a, **k: called.append(1) or (True, "폴백")
        try:
            with tempfile.TemporaryDirectory(dir=".") as d:
                ok, msg = core.download_one("https://x.com/v",
                                            dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none"))
        finally:
            core.fallback_download = orig_fallback
            if old is None:
                del sys.modules["yt_dlp"]
            else:
                sys.modules["yt_dlp"] = old
        self.assertFalse(ok)
        self.assertIn("429", msg)
        self.assertEqual(called, [])

    def test_cli_backoff_between_urls(self):
        # 43회차: 호스트별 쿨다운. 다른 사이트는 쉬지 않고, 같은 사이트만 쉰다.
        import downloader
        sleeps = []
        now = [0.0]
        def fake_sleep(sec):
            sleeps.append(sec); now[0] += sec
        orig = downloader.download_one
        results = [(False, "사이트가 요청이 너무 많다고 막았습니다(429)."),
                   (False, "사이트가 요청이 너무 많다고 막았습니다(429)."),
                   (True, "제목")]
        downloader.download_one = lambda url, settings, **k: results.pop(0)
        _old = (core.APP_DIR, core.QUEUE_FILE, core.LOG_FILE)
        _td = tempfile.TemporaryDirectory(dir=".")
        core.APP_DIR = Path(_td.name); core.QUEUE_FILE = Path(_td.name) / "queue.json"
        core.LOG_FILE = Path(_td.name) / "downloader.log"
        try:
            rc = downloader._run_downloads(["https://a.com/1", "https://b.com/2", "https://c.com/3"],
                                           {"out_dir": "."}, sleep=fake_sleep,
                                           cooldown=core.HostCooldown(clock=lambda: now[0]))
            self.assertEqual(sleeps, [])  # 전부 다른 호스트라 대기 없음
            core.QUEUE_FILE.unlink(missing_ok=True)  # 공유 쿨다운 초기화 후 같은 호스트 시나리오
            results = [(False, "사이트가 요청이 너무 많다고 막았습니다(429)."),
                       (False, "사이트가 요청이 너무 많다고 막았습니다(429)."),
                       (True, "제목")]
            rc = downloader._run_downloads(["https://a.com/1", "https://a.com/2", "https://a.com/3"],
                                           {"out_dir": "."}, sleep=fake_sleep,
                                           cooldown=core.HostCooldown(clock=lambda: now[0]))
        finally:
            downloader.download_one = orig
            core.APP_DIR, core.QUEUE_FILE, core.LOG_FILE = _old
            _td.cleanup()
        self.assertEqual(sleeps, [60, 120])  # 같은 호스트 연속 429 백오프
        self.assertEqual(rc, 1)

    def test_canonical_url_key_dedupe(self):
        variants = ["https://www.youtube.com/watch?v=ABCDEFGHIJK&t=42s",
                    "https://youtu.be/ABCDEFGHIJK?si=xyz",
                    "https://www.youtube.com/shorts/ABCDEFGHIJK",
                    "https://youtube.com/watch?v=ABCDEFGHIJK&utm_source=x"]
        keys = {core.canonical_url_key(u) for u in variants}
        self.assertEqual(len(keys), 1)
        self.assertEqual(len(core.split_urls(" ".join(variants))), 1)
        self.assertNotEqual(core.canonical_url_key("https://youtube.com/watch?v=ABCDEFGHIJK&list=PL1"),
                            core.canonical_url_key("https://youtube.com/watch?v=ABCDEFGHIJK"))
        self.assertEqual(core.canonical_url_key("https://www.example.com/a/?utm_source=x"),
                         core.canonical_url_key("https://example.com/a"))

    def test_confirmed_refusal_skips_fallback(self):
        import sys, types
        for err in ("This video is DRM protected", "members only content",
                    "Video unavailable", "Sign in to confirm your age"):
            fake = types.ModuleType("yt_dlp")
            class YDL:
                def __init__(self, opts): pass
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def extract_info(self, url, download=True):
                    raise RuntimeError(err)
            fake.YoutubeDL = YDL
            old = sys.modules.get("yt_dlp")
            sys.modules["yt_dlp"] = fake
            called = []
            orig = core.fallback_download
            core.fallback_download = lambda *a, **k: called.append(1) or (True, "폴백")
            try:
                with tempfile.TemporaryDirectory(dir=".") as d:
                    ok, msg = core.download_one("https://x.com/v",
                                                dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none"))
            finally:
                core.fallback_download = orig
                if old is None:
                    del sys.modules["yt_dlp"]
                else:
                    sys.modules["yt_dlp"] = old
            self.assertFalse(ok, err)
            self.assertEqual(called, [], err)

    def test_queue_pause_blocks_get(self):
        import threading
        q = core.DownloadQueue()
        q.put("https://a.com/1", {}, threading.Event())
        q.set_paused(True)
        self.assertTrue(q.is_paused())
        self.assertIsNone(q.get(timeout=0.1))  # 멈춘 동안 다음 항목을 시작하지 않음
        self.assertEqual(len(q), 1)
        q.set_paused(False)
        self.assertEqual(q.get(timeout=0.1)["url"], "https://a.com/1")

class TestRound42ReviewFixes(unittest.TestCase):
    def test_429_precedence_over_login(self):
        self.assertEqual(core.error_category(Exception("HTTP Error 429: sign in required")), "rate_limited")
        self.assertTrue(core.is_rate_limited(Exception("429 not a bot")))
        self.assertEqual(core._next_cookie_attempt("chrome", "chrome", Exception("HTTP Error 429 sign in")), "__stop__")
        # URL 속 login 단어는 쿠키 재시도를 유발하지 않음
        self.assertEqual(core._next_cookie_attempt(None, "chrome",
                         Exception("https://x.com/login HTTP Error 404")), "__stop__")

    def test_cancel_after_extraction_not_success(self):
        import sys, types, threading
        cancel = threading.Event()
        fake = types.ModuleType("yt_dlp")
        class YDL:
            def __init__(self, opts): pass
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def extract_info(self, url, download=True):
                cancel.set()  # 추출/변환 중 취소
                return {"title": "제목", "requested_downloads": []}
        fake.YoutubeDL = YDL
        old = sys.modules.get("yt_dlp"); sys.modules["yt_dlp"] = fake
        try:
            with tempfile.TemporaryDirectory(dir=".") as d:
                ok, msg = core.download_one("https://x.com/v",
                    dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none"),
                    cancel_flag=cancel.is_set)
        finally:
            if old is None: del sys.modules["yt_dlp"]
            else: sys.modules["yt_dlp"] = old
        self.assertFalse(ok); self.assertEqual(msg, "취소됨")

    def test_canonical_port_distinct(self):
        self.assertNotEqual(core.canonical_url_key("https://example.com:8080/a"),
                            core.canonical_url_key("https://example.com/a"))
        self.assertEqual(core.canonical_url_key("https://example.com:443/a"),
                         core.canonical_url_key("https://example.com/a"))

    def test_part_lock_conflict(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            part = Path(d) / "v.mp4.part"
            with core._part_lock(part):
                with self.assertRaises(ValueError):
                    with core._part_lock(part):
                        pass
            with core._part_lock(part):  # 해제 후 재획득 가능
                pass


class TestRound43PersistenceAndCooldown(unittest.TestCase):
    def _patch_app_dir(self, d):
        old = (core.APP_DIR, core.SETTINGS_FILE, core.QUEUE_FILE, core.HISTORY_FILE, core.LOG_FILE)
        core.APP_DIR = Path(d)
        core.SETTINGS_FILE = Path(d) / "settings.json"
        core.QUEUE_FILE = Path(d) / "queue.json"
        core.HISTORY_FILE = Path(d) / "history.json"
        core.LOG_FILE = Path(d) / "downloader.log"
        self.addCleanup(lambda: setattr(core, "APP_DIR", old[0]) or setattr(core, "SETTINGS_FILE", old[1])
                        or setattr(core, "QUEUE_FILE", old[2]) or setattr(core, "HISTORY_FILE", old[3])
                        or setattr(core, "LOG_FILE", old[4]))

    def test_settings_stale_merge(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            gui = core.load_settings(); base = dict(gui)
            other = core.load_settings(); other["quality"] = "720p"
            self.assertTrue(core.save_settings(other))
            gui["format"] = "mkv"
            self.assertTrue(core.save_settings(gui, base=base))
            loaded = core.load_settings()
            self.assertEqual(loaded["quality"], "720p")  # 다른 인스턴스 변경 유지
            self.assertEqual(loaded["format"], "mkv")    # 내 변경 반영

    def test_save_settings_lock_failure_refuses(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            (Path(d) / "settings.lock").mkdir()  # 락 파일 열기 실패 유도
            s = core.load_settings(); s["quality"] = "480p"
            self.assertFalse(core.save_settings(s))
            self.assertFalse(core.SETTINGS_FILE.exists())  # 무락 덮어쓰기 안 함

    def test_file_lock_contention(self):
        import threading
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            with core._file_lock("x.lock") as locked:
                self.assertTrue(locked)
                result = []
                def try_lock():
                    with core._file_lock("x.lock", timeout=0.2) as got:
                        result.append(got)
                t = threading.Thread(target=try_lock); t.start(); t.join()
                # 같은 프로세스 flock은 핸들별이라 경합이 잡힌다
                self.assertEqual(result, [False])

    def test_queue_state_roundtrip_and_token_drop(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            pending = [{"url": "https://a.com/1", "settings": {"quality": "720p"}},
                       {"url": "https://a.com/1", "settings": {}},  # 중복 제거
                       {"url": "https://a.com/2?token=secret", "settings": {}},  # 토큰 주소 저장 안 함
                       {"url": "not-a-url", "settings": {}}]
            failed = [("https://b.com/9", {"format": "mkv"})]
            ok, _gen = core.save_queue_state(pending, failed)
            self.assertTrue(ok)
            got_pending, got_failed, _g, _c = core.load_queue_state()
            self.assertEqual([i["url"] for i in got_pending], ["https://a.com/1"])
            self.assertEqual(got_pending[0]["settings"]["quality"], "720p")
            self.assertEqual([i["url"] for i in got_failed], ["https://b.com/9"])
            self.assertNotIn("secret", core.QUEUE_FILE.read_text(encoding="utf-8"))

    def test_queue_state_corrupt_quarantined(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            core.QUEUE_FILE.write_text("{깨진 json", encoding="utf-8")
            self.assertEqual(core.load_queue_state()[:2], ([], []))
            self.assertFalse(core.QUEUE_FILE.exists())  # 격리됨
            self.assertTrue(list(Path(d).glob("queue.corrupt-*.json")))

    def test_host_cooldown_alias_and_retry_after(self):
        now = [1000.0]
        cd = core.HostCooldown(clock=lambda: now[0])
        self.assertEqual(cd.record_rate_limited("https://www.youtube.com/watch?v=x"), 60)
        self.assertEqual(cd.wait_seconds("https://youtu.be/x"), 60)  # 별칭 호스트 동일 쿨다운
        self.assertEqual(cd.wait_seconds("https://tv.naver.com/v/1"), 0)  # 다른 사이트는 안 쉼
        now[0] += 61
        self.assertEqual(cd.wait_seconds("https://youtube.com/watch?v=x"), 0)
        # Retry-After 우선 + 상한
        self.assertEqual(cd.record_rate_limited("https://a.com/1", "429 Retry-After: 180"), 180)
        self.assertEqual(core.parse_retry_after("retry-after: 99999"), 3600)
        self.assertEqual(core.parse_retry_after("사이트가 안내한 대기 시간은 약 45초입니다."), 45)
        self.assertIsNone(core.parse_retry_after("그냥 오류"))
        cd.record_success("https://a.com/1")
        self.assertEqual(cd.wait_seconds("https://a.com/1"), 0)

    def test_queue_get_ready_skips_cooldown(self):
        import threading
        q = core.DownloadQueue()
        q.put("https://youtube.com/watch?v=a", {}, threading.Event())
        q.put("https://tv.naver.com/v/1", {}, threading.Event())
        job = q.get_ready(lambda u: "youtube" not in u, timeout=0.1)
        self.assertEqual(job["url"], "https://tv.naver.com/v/1")
        self.assertEqual(len(q), 1)
        self.assertIsNone(q.get_ready(lambda u: False, timeout=0.1))
        # in-flight(네이버) + 대기(유튜브) 모두 persist 대상
        self.assertEqual([i["url"] for i in q.items_full()],
                         ["https://tv.naver.com/v/1", "https://youtube.com/watch?v=a"])

    def test_history_lock_failure_no_write(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            (Path(d) / "history.lock").mkdir()
            core.add_history("제목", "https://a.com/1", True)
            self.assertFalse(core.HISTORY_FILE.exists())  # 무락 쓰기 안 함


    def test_retry_after_chain_and_level_separation(self):
        import types
        # yt-dlp형 체인: DownloadError.exc_info -> ExtractorError.cause -> HTTPError.response.headers
        http_err = Exception("HTTP Error 429")
        http_err.response = types.SimpleNamespace(headers={"Retry-After": "900"})
        extractor_err = Exception("extractor failed"); extractor_err.cause = http_err
        download_err = Exception("download failed"); download_err.exc_info = (Exception, extractor_err, None)
        self.assertEqual(core.parse_retry_after(download_err), 900)
        # Retry-After가 짧아도 최소 백오프 유지, 레벨 오염 없음
        now = [0.0]
        cd = core.HostCooldown(clock=lambda: now[0])
        self.assertEqual(cd.record_rate_limited("https://a.com/1", "Retry-After: 5"), 60)
        now[0] += 61
        self.assertEqual(cd.record_rate_limited("https://a.com/1", "429"), 120)
        now[0] += 7200  # 오래 조용하면 단계 감쇠
        self.assertEqual(cd.record_rate_limited("https://a.com/1", "429"), 60)

    def test_history_transient_error_not_quarantined(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            core.add_history("기존", "https://a.com/1", True)
            self.assertEqual(len(core.load_history()), 1)
            orig = Path.read_bytes
            def boom(self_path, *a, **k):
                if self_path == core.HISTORY_FILE:
                    raise PermissionError("잠김")
                return orig(self_path, *a, **k)
            Path.read_bytes = boom
            try:
                core.add_history("새것", "https://a.com/2", True)
            finally:
                Path.read_bytes = orig
            items = core.load_history()
            self.assertEqual(len(items), 1)  # 기존 기록 보존, 새 항목만 포기
            self.assertEqual(items[0]["title"], "기존")
            self.assertFalse(list(Path(d).glob("history.corrupt-*.json")))

    def test_playlist_429_logger(self):
        import sys, types
        fake = types.ModuleType("yt_dlp")
        class YDL:
            def __init__(self, opts): self.opts = opts
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def extract_info(self, url, download=True):
                self.opts["logger"].error("ERROR: HTTP Error 429: Too Many Requests")
                return {"title": "목록", "entries": [None, None]}
        fake.YoutubeDL = YDL
        old = sys.modules.get("yt_dlp"); sys.modules["yt_dlp"] = fake
        try:
            with tempfile.TemporaryDirectory(dir=".") as d:
                ok, msg = core.download_one("https://x.com/list",
                    dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none", playlist=True))
        finally:
            if old is None: del sys.modules["yt_dlp"]
            else: sys.modules["yt_dlp"] = old
        self.assertFalse(ok)
        self.assertTrue(core.is_rate_limited(msg), msg)


class TestRound43Audit(unittest.TestCase):
    _patch_app_dir = TestRound43PersistenceAndCooldown._patch_app_dir
    def test_empty_playlist_and_remux_and_locked(self):
        from unittest import mock as _m
        _p = _m.patch.object(core, "has_ffmpeg", return_value=True); _p.start(); self.addCleanup(_p.stop)
        _p2 = _m.patch.object(core, "ffmpeg_path", return_value=core.ffmpeg_path() or "ffmpeg"); _p2.start(); self.addCleanup(_p2.stop)
        with self.assertRaises(RuntimeError):
            core._verify_result_files({"title": "x", "entries": []})
        opts = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=".", format="mkv"))
        keys = [pp["key"] for pp in opts.get("postprocessors", [])]
        self.assertIn("FFmpegVideoRemuxer", keys)
        self.assertNotIn("FFmpegVideoConvertor", keys)
        # blocked의 locked 부분문자열로 쿠키 재시도하지 않음
        self.assertEqual(core._next_cookie_attempt("chrome", "chrome",
                         Exception("This video is blocked in your country")), "__stop__")
        self.assertEqual(core._next_cookie_attempt("chrome", "chrome",
                         Exception("database is locked")), None)

    def test_sensitive_params_and_fragment_key(self):
        r = core.redact_url("https://a.com/v?sessionid=abc&sid=def&refreshToken=ghi&id=1")
        self.assertNotIn("abc", r); self.assertNotIn("def", r); self.assertNotIn("ghi", r)
        self.assertIn("id=1", r)
        self.assertNotEqual(core.canonical_url_key("https://a.com/v#video1"),
                            core.canonical_url_key("https://a.com/v#video2"))
        self.assertEqual(core.canonical_url_key("https://a.com/v#t=30"),
                         core.canonical_url_key("https://a.com/v"))

    def test_cookie_header_from_file(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            cf = Path(d) / "cookies.txt"
            cf.write_text(".example.com\tTRUE\t/\tTRUE\t2999999999\tsession\tabc123\n"
                          ".other.com\tTRUE\t/\tTRUE\t2999999999\tx\ty\n", encoding="utf-8")
            self.assertEqual(core._cookie_header("https://www.example.com/v", str(cf)), "session=abc123")
            self.assertEqual(core._cookie_header("https://evil.com/v", str(cf)), "")

    def test_cli_contradictions(self):
        import downloader
        self.assertEqual(downloader.main(["--version", "--reset-settings"]), 2)
        self.assertEqual(downloader.main(["--playlist", "--no-playlist", "https://a.com/1"]), 2)
        self.assertEqual(downloader.main(["--audio", "--format", "mp4", "https://a.com/1"]), 2)
        self.assertEqual(downloader.main(["--history", "--save-settings"]), 2)
        self.assertEqual(downloader.main(["--restore-settings", ""]), 2)  # 빈 값은 옵션 오류 (60회차)

    def test_fetch_metadata_live_and_empty(self):
        import sys, types
        fake = types.ModuleType("yt_dlp")
        class YDL:
            def __init__(self, opts): self.opts = opts
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def extract_info(self, url, download=True):
                assert self.opts.get("playlistend"), "정보 확인 재생목록 상한 없음"
                if "live" in url:
                    return {"title": "라이브", "is_live": True, "duration": None}
                return {"title": "목록", "entries": [None, None]}
        fake.YoutubeDL = YDL
        old = sys.modules.get("yt_dlp"); sys.modules["yt_dlp"] = fake
        try:
            with tempfile.TemporaryDirectory(dir=".") as d:
                s = dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none")
                meta, err = core.fetch_metadata("https://a.com/live", s)
                self.assertTrue(meta["is_live"])
                meta, err = core.fetch_metadata("https://a.com/list", s)
                self.assertIsNone(meta)
        finally:
            if old is None: del sys.modules["yt_dlp"]
            else: sys.modules["yt_dlp"] = old


    def test_queue_generation_and_secret_bypass(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            ok, gen = core.save_queue_state([{"url": "https://a.com/1", "settings": {}}], [])
            self.assertTrue(ok)
            # stale 인스턴스(옛 세대)는 덮지 못함
            ok2, gen2 = core.save_queue_state([], [], base_generation=gen - 1)
            self.assertFalse(ok2); self.assertEqual(gen2, gen)
            pending, _f, _g, _c = core.load_queue_state()
            self.assertEqual(len(pending), 1)  # 부활/소실 없음
            # 토큰 우회 형태 전부 제외 + 프록시 비밀번호 미저장
            items = [{"url": "https://a.com/v#access_token=xyz", "settings": {}},
                     {"url": "https://a.com/v?auth_token=xyz", "settings": {}},
                     {"url": "https://a.com/v?a=1;token=xyz", "settings": {}},
                     {"url": "https://a.com/ok", "settings": {"proxy": "http://u:pw@127.0.0.1:8080"}}]
            ok, _ = core.save_queue_state(items, [], base_generation=gen)
            self.assertTrue(ok)
            text = core.QUEUE_FILE.read_text(encoding="utf-8")
            self.assertNotIn("xyz", text); self.assertNotIn("pw", text)
            pending, _f, _g, _c = core.load_queue_state()
            self.assertEqual([i["url"] for i in pending], ["https://a.com/ok"])
            self.assertEqual(pending[0]["settings"]["proxy"], "")

    def test_queue_inflight_persist_and_cooldown_restore(self):
        import threading
        q = core.DownloadQueue()
        q.put("https://a.com/1", {}, threading.Event())
        job = q.get(timeout=0.1)
        self.assertEqual([i["url"] for i in q.items_full()], ["https://a.com/1"])  # ack 전 포함
        q.complete(job["id"])
        self.assertEqual(q.items_full(), [])
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            core.save_queue_state([], [], cooldown={"youtube.com": 300})
            _p, _f, _g, cooldown = core.load_queue_state()
            self.assertGreater(cooldown.get("youtube.com", {}).get("remain", 0), 250)


class TestRound44MultiInstance(unittest.TestCase):
    """44회차: 다중 인스턴스 병합/미래 스키마/설정 테이블/쿨다운 공유."""
    def _patch_app_dir(self, d):
        old = (core.APP_DIR, core.SETTINGS_FILE, core.QUEUE_FILE, core.HISTORY_FILE, core.LOG_FILE)
        core.APP_DIR = Path(d)
        core.SETTINGS_FILE = Path(d) / "settings.json"
        core.QUEUE_FILE = Path(d) / "queue.json"
        core.HISTORY_FILE = Path(d) / "history.json"
        core.LOG_FILE = Path(d) / "downloader.log"
        def restore():
            core.APP_DIR, core.SETTINGS_FILE, core.QUEUE_FILE, core.HISTORY_FILE, core.LOG_FILE = old
        self.addCleanup(restore)

    def test_future_schema_not_destroyed(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            core.QUEUE_FILE.write_text(
                '{"schema_version":2,"generation":7,"pending":[{"url":"https://a.com/1"}]}',
                encoding="utf-8")
            _p, _f, gen, _c = core.load_queue_state()
            self.assertEqual(gen, -1)
            ok, _ = core.save_queue_state([{"url": "https://b.com/2", "settings": {}}], [])
            self.assertFalse(ok)
            self.assertIn('"schema_version":2', core.QUEUE_FILE.read_text(encoding="utf-8"))

    def test_corrupt_generation_quarantined(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            core.QUEUE_FILE.write_text(
                '{"schema_version":1,"generation":"abc","pending":[{"url":"https://a.com/1"}]}',
                encoding="utf-8")
            ok, gen = core.save_queue_state([{"url": "https://b.com/2", "settings": {}}], [])
            self.assertTrue(ok)
            self.assertTrue(list(Path(d).glob("queue.corrupt-*.json")))

    def test_cooldown_merge_max_and_level_split(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            ok, gen = core.save_queue_state([], [], cooldown={"youtube.com": {"remain": 300, "level": 60}})
            self.assertTrue(ok)
            # 다른 인스턴스가 쿨다운 없이 저장해도 기존 쿨다운이 지워지지 않음
            ok, gen = core.save_queue_state([], [], base_generation=gen, cooldown={})
            self.assertTrue(ok)
            _p, _f, _g, cd = core.load_queue_state()
            self.assertGreater(cd["youtube.com"]["remain"], 250)
            self.assertEqual(cd["youtube.com"]["level"], 60)
            # restore: 긴 remain이 level을 부풀리지 않음
            c = core.HostCooldown()
            c.restore({"youtube.com": {"remain": 3600, "level": 60}})
            self.assertEqual(c.snapshot()["youtube.com"]["level"], 60)

    def test_settings_table_dedup_roundtrip(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            items = [{"url": f"https://a.com/{i}", "settings": dict(core.DEFAULT_SETTINGS, quality="720p")}
                     for i in range(100)]
            ok, _ = core.save_queue_state(items, [])
            self.assertTrue(ok)
            text = core.QUEUE_FILE.read_text(encoding="utf-8")
            self.assertEqual(text.count('"settings_table"'), 1)
            self.assertLess(len(text), 20000)  # 설정 100벌 복제 방지
            pending, _f, _g, _c = core.load_queue_state()
            self.assertEqual(len(pending), 100)
            self.assertEqual(pending[0]["settings"]["quality"], "720p")

    def test_sync_cooldown_preserves_queue(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            core.save_queue_state([{"url": "https://a.com/1", "settings": {}}], [])
            c = core.HostCooldown()
            c.record_rate_limited("https://youtube.com/watch?v=x")
            self.assertTrue(core.sync_cooldown(c))
            pending, _f, _g, cd = core.load_queue_state()
            self.assertEqual([i["url"] for i in pending], ["https://a.com/1"])
            self.assertIn("youtube.com", cd)
            c2 = core.HostCooldown()
            self.assertTrue(core.sync_cooldown(c2))
            self.assertGreater(c2.wait_seconds("https://youtu.be/x"), 0)

    def test_unknown_settings_keys_fast_prune(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            import json as _json, time as _time
            raw = {f"future_key_{i}": "x" * 400 for i in range(2000)}
            core.SETTINGS_FILE.write_text(_json.dumps(raw), encoding="utf-8")
            t = _time.perf_counter()
            self.assertTrue(core.save_settings(core.load_settings()))
            self.assertLess(_time.perf_counter() - t, 2.0)  # 기존 O(n^2)는 11초

    def test_load_settings_status_transient(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            _s, state = core.load_settings_with_status()
            self.assertEqual(state, "missing")
            core.save_settings(dict(core.DEFAULT_SETTINGS, proxy="http://127.0.0.1:8080"))
            s, state = core.load_settings_with_status()
            self.assertEqual(state, "ok"); self.assertIn("8080", s["proxy"])

    def test_add_history_returns_bool(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            self._patch_app_dir(d)
            self.assertTrue(core.add_history("제목", "https://a.com/1", True))
            self.assertEqual(len(core.search_history("제목")), 1)

    def test_cli_reset_failure_reported(self):
        import downloader
        orig = downloader.reset_settings
        downloader.reset_settings = lambda: None
        try:
            self.assertEqual(downloader.main(["--reset-settings"]), 1)
        finally:
            downloader.reset_settings = orig

    def test_redact_camel_and_mask_cookie(self):
        self.assertNotIn("SECRET", core.redact_url("https://a.com/v?accessToken=SECRET&x=1"))
        self.assertNotIn("SECRET", core.redact_url("https://a.com/v#token=SECRET"))
        self.assertNotIn("SECRET", core.mask_secrets("Cookie: sessionid=SECRET; a=1"))
        self.assertNotIn("SECRET", core.mask_secrets('{"session_id": "SECRET"}'))

    def test_error_classification_boundaries(self):
        self.assertEqual(core.error_category("Sign in required for video 429"), "login")
        self.assertEqual(core.error_category("lossless audio unavailable"), "unknown")
        self.assertEqual(core.error_category("HTTP Error 429: Too Many Requests"), "rate_limited")
        self.assertTrue(core.is_url("https://예시.한국/v"))
        self.assertFalse(core.is_url("www.그냥텍스트"))

    def test_canonical_t_param_non_youtube(self):
        self.assertNotEqual(core.canonical_url_key("https://a.com/watch?t=1"),
                            core.canonical_url_key("https://a.com/watch?t=2"))

    def test_exec_extension_and_cookie_rules(self):
        self.assertTrue(core._safe_media_name("run.bat").endswith(".bat.download"))
        with tempfile.TemporaryDirectory(dir=".") as d:
            cf = Path(d) / "cookies.txt"
            cf.write_text(".example.com\tTRUE\t/admin\tTRUE\t1\tSID\tOLD\n"
                          ".x.com\tTRUE\t/\tTRUE\t2999999999\tSID\tXOK\n", encoding="utf-8")
            self.assertEqual(core._cookie_header("http://example.com/public", str(cf)), "")
            self.assertEqual(core._cookie_header("https://x.com/post/1", str(cf)), "SID=XOK")

    def test_collect_logger_cap_and_split_cap(self):
        lg = core._CollectLogger()
        for _ in range(1000):
            lg.warning("x" * 500)
        self.assertLessEqual(len(lg.messages), 200)
        import time as _t
        t = _t.perf_counter()
        core.split_urls("https://example.com/v " * 50000)
        self.assertLess(_t.perf_counter() - t, 2.0)

    def test_local_and_idn_urls(self):
        self.assertTrue(core.is_url("http://192.168.0.10:5000/video.mp4"))
        self.assertTrue(core.is_url("http://nas:5000/v"))
        self.assertTrue(core.is_url("http://localhost:8080/v"))
        self.assertFalse(core.is_url("www.그냥텍스트"))

class TestRound45Adversarial(unittest.TestCase):
    def test_part_lock_no_pid_kill_and_no_steal(self):
        # 락 파일에 살아있는 pid+오래된 mtime이 있어도 핸들 락이라 획득 가능,
        # 잡은 동안 다른 진입은 거부, os.kill은 절대 부르지 않는다
        import os as _os, time as _t
        with tempfile.TemporaryDirectory(dir=".") as d:
            part = Path(d) / "v.mp4.part"
            lock = Path(d) / "v.mp4.part.lock"
            lock.write_text(str(_os.getpid()))
            old = _t.time() - 7200
            _os.utime(lock, (old, old))
            calls = []
            orig = _os.kill
            _os.kill = lambda *a: calls.append(a)
            try:
                with core._part_lock(part):
                    with self.assertRaises(ValueError):
                        with core._part_lock(part):
                            pass
            finally:
                _os.kill = orig
            self.assertEqual(calls, [])
            with core._part_lock(part):  # 해제 뒤 재획득 가능
                pass

    def test_urlopen_no_env_proxy(self):
        import os as _os
        old = _os.environ.get("http_proxy")
        _os.environ["http_proxy"] = "http://127.0.0.1:9"
        try:
            captured = {}
            orig = core.urllib.request.build_opener
            def fake(*handlers):
                captured["handlers"] = handlers
                class O:
                    def open(self, req, timeout=None):
                        raise RuntimeError("stop")
                return O()
            core.urllib.request.build_opener = fake
            try:
                with self.assertRaises(RuntimeError):
                    core._urlopen(core.urllib.request.Request("https://example.com/"), 5, proxy="")
            finally:
                core.urllib.request.build_opener = orig
            proxies = [h.proxies for h in captured["handlers"]
                       if isinstance(h, core.urllib.request.ProxyHandler)]
            self.assertEqual(proxies, [{}])
        finally:
            if old is None:
                _os.environ.pop("http_proxy", None)
            else:
                _os.environ["http_proxy"] = old

    def test_finalize_unlink_locked_no_duplicate(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            part = Path(d) / "v.mp4.part"; dest = Path(d) / "v.mp4"
            part.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 100)
            orig = Path.unlink
            def flaky(self, missing_ok=False):
                if self.name.endswith(".part"):
                    raise PermissionError("locked")
                return orig(self, missing_ok=missing_ok)
            Path.unlink = flaky
            try:
                out = core._finalize_part(part, dest)
            finally:
                Path.unlink = orig
            self.assertEqual(out, dest)
            self.assertTrue(dest.exists())
            self.assertFalse((Path(d) / "v (1).mp4").exists())

    def test_long_path_not_truncated(self):
        s = core.validate_settings({"out_dir": "/tmp/" + "a" * 1100,
                                    "cookie_file": "/tmp/" + "b" * 2100 + ".txt"})
        self.assertEqual(s["out_dir"], core.DEFAULT_SETTINGS["out_dir"])
        self.assertEqual(s["cookie_file"], "")

    def test_cookie_expiry_formats(self):
        import time as _t
        past = int(_t.time()) - 86400
        with tempfile.TemporaryDirectory(dir=".") as d:
            cf = Path(d) / "c.txt"
            cf.write_text(
                f".x.com\tTRUE\t/\tTRUE\t{past}.0\tA\t1\n"
                f".x.com\tTRUE\t/\tTRUE\t{past * 1000}\tB\t2\n"
                f".x.com\tTRUE\t/\tTRUE\t2999999999\tC\t3\n", encoding="utf-8")
            self.assertEqual(core._cookie_header("https://x.com/", str(cf)), "C=3")

    def test_cooldown_future_and_ceil(self):
        from datetime import datetime, timedelta
        future = (datetime.now().astimezone() + timedelta(minutes=59)).isoformat()
        out = core._cooldown_remaining({"youtube.com": {"remain": 300, "level": 60}}, future)
        self.assertIn("youtube.com", out)
        cd = core.HostCooldown()
        cd._until["youtube.com"] = cd._clock() + 0.5
        self.assertGreaterEqual(cd.snapshot()["youtube.com"]["remain"], 1)

    def test_version_dev_lower(self):
        self.assertLess(core._version_tuple("2026.01.01.dev0"),
                        core._version_tuple("2026.01.01"))
        self.assertLess(core._version_tuple("2026.01.01"),
                        core._version_tuple("2026.01.02"))

    def test_error_rules_new(self):
        self.assertIn("방송", core.translate_error("ERROR: This live event will begin in 2 days"))
        self.assertNotIn("원본 오류", core.translate_error(
            "ERROR: [youtube] The following content is not available on this app"))
        self.assertNotIn("원본 오류", core.translate_error("ERROR: Unable to extract player response"))

    def test_content_disposition_charset(self):
        class R:
            headers = {"Content-Disposition": "attachment; filename*=EUC-KR''%C7%D1%B1%DB%BF%B5%BB%F3.mp4"}
        with tempfile.TemporaryDirectory(dir=".") as d:
            out = Path(d)
            dest, part = core._apply_content_disposition(R(), out, out / "video.mp4", out / "video.mp4.part", 0)
            self.assertEqual(dest.name, "한글영상.mp4")


    def test_members_error_korean(self):
        e = "ERROR: [youtube] abc: This video is available to this channel's members"
        self.assertIn("멤버십", core.translate_error(e))

class TestRound46ReviewB(unittest.TestCase):
    """46회차 병행 적대 리뷰 B갈래 + 기준 테스트 실패 재현 수정"""
    def test_update_check_garbage_latest_rejected(self):
        for bad in ("", "abc", None, "v2027.01.01", "2027"):
            cur, latest, need = core.check_ytdlp_update(fetcher=lambda b=bad: b)
            self.assertIsNone(latest, bad); self.assertFalse(need, bad)
    def test_update_check_without_ytdlp_still_reports_latest(self):
        # yt-dlp 미설치 환경에서도 fetcher 주입 시 최신/필요를 보고해야 한다.
        # 설치된 환경에서는 현재 버전이 채워지는 것까지만 확인.
        cur, latest, need = core.check_ytdlp_update(fetcher=lambda: "9999.01.01")
        self.assertEqual(latest, "9999.01.01"); self.assertTrue(need)
    def test_search_history_date_multiword_nfd(self):
        import unicodedata
        with tempfile.TemporaryDirectory() as d:
            old_dir, old_file = core.APP_DIR, core.HISTORY_FILE
            core.APP_DIR, core.HISTORY_FILE = Path(d), Path(d) / "history.json"
            try:
                core.add_history("같은 제목 사과", "https://e.com/a", True)
                core.add_history("같은 제목 바나나", "https://e.com/b", True)
                today = core.load_history()[-1]["time"][:10]
                self.assertEqual(len(core.search_history(today)), 2)
                self.assertEqual(len(core.search_history("같은 바나나")), 1)
                nfd = unicodedata.normalize("NFD", "같은")
                self.assertEqual(len(core.search_history(nfd)), 2)
            finally:
                core.APP_DIR, core.HISTORY_FILE = old_dir, old_file
    def test_rate_limit_guidance_no_auto_retry_promise(self):
        msg = core.translate_error("ERROR: HTTP Error 429: Too Many Requests")
        self.assertIn("직접 다시 시도해야", msg)
        self.assertNotIn("자동으로 쉬었다 이어받습니다.", msg.replace(
            "다음 항목은 자동으로 쉬었다 이어받지만", ""))
    def test_extractor_guidance_weekly_update(self):
        msg = core.translate_error("ERROR: Unable to extract player response")
        self.assertIn("yt-dlp 업데이트", msg)


class TestRound46ReviewA(unittest.TestCase):
    """46회차 병행 적대 리뷰 A갈래 (포맷/후처리/부분 실패)"""
    def test_no_container_mismatch_fallback(self):
        self.assertNotIn("/best]", core.format_selector("최고화질", fmt="webm") + "]")
        self.assertTrue(core.format_selector("최고화질", fmt="webm").endswith("best[ext=webm][vcodec!=?none]"))
        self.assertEqual(core.format_selector("최고화질", ffmpeg=False, fmt="webm"), "best[ext=webm][vcodec!=?none]")
        self.assertIn("ext=m4a", core.format_selector("최고화질", audio_only=True, fmt="m4a"))
    def test_thumbnail_file_preserved_and_chapters_audio(self):
        from unittest import mock as _m
        _p = _m.patch.object(core, "has_ffmpeg", return_value=True); _p.start(); self.addCleanup(_p.stop)
        _p2 = _m.patch.object(core, "ffmpeg_path", return_value=core.ffmpeg_path() or "ffmpeg"); _p2.start(); self.addCleanup(_p2.stop)
        with tempfile.TemporaryDirectory() as d:
            o = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=d, thumbnail=True, embed_chapters=True,
                                     audio_only=True, format="mp3"))
            pps = o.get("postprocessors", [])
            emb = [pp for pp in pps if pp["key"] == "EmbedThumbnail"]
            self.assertTrue(emb and emb[0].get("already_have_thumbnail"))
            self.assertIn("FFmpegMetadata", [pp["key"] for pp in pps])
    def test_verify_empty_and_nested(self):
        with self.assertRaises(RuntimeError):
            core._verify_result_files({"title": "x"})
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
            ok = {"requested_downloads": [{"filepath": str(f)}]}
            note = core._verify_result_files({"entries": [{"entries": [ok, None]}]})
            self.assertIn("1개 실패", note)
    def test_format_sort_only_when_capped(self):
        with tempfile.TemporaryDirectory() as d:
            o = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=d, quality="최고화질"))
            self.assertNotIn("format_sort", o)
            o = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir=d, quality="720p", audio_only=True, format="mp3"))
            self.assertNotIn("format_sort", o)

class TestRound47DataBoundary(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(); d = Path(self._tmp.name)
        self._orig = (core.APP_DIR, core.QUEUE_FILE, core.HISTORY_FILE)
        core.APP_DIR = d; core.QUEUE_FILE = d / "queue.json"; core.HISTORY_FILE = d / "history.json"
    def tearDown(self):
        core.APP_DIR, core.QUEUE_FILE, core.HISTORY_FILE = self._orig
        self._tmp.cleanup()
    def _write_queue(self, data):
        core.QUEUE_FILE.write_text(core.json.dumps(data), encoding="utf-8")
    def _base(self, **kw):
        from datetime import datetime
        d = {"schema_version": 1, "generation": 3,
             "saved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
             "settings_table": [], "pending": [], "failed": [], "cooldown": {}}
        d.update(kw); return d
    def test_token_scrubbed_from_file_on_load(self):
        self._write_queue(self._base(pending=[{"url": "https://e.com/v?token=abc123", "settings": None}],
            settings_table=[{"proxy": "http://u:p@h:1", "cookie_file": "/tmp/c.txt"}]))
        pending, *_ = core.load_queue_state()
        self.assertEqual(pending, [])
        self.assertNotIn("abc123", core.QUEUE_FILE.read_text())
        self.assertNotIn("/tmp/c.txt", core.QUEUE_FILE.read_text())
    def test_cooldown_infinity_does_not_quarantine_queue(self):
        from datetime import datetime
        raw = {"e.com": {"remain": float("inf"), "level": float("inf")}, "f.com": True}
        out = core._cooldown_remaining(raw, datetime.now().astimezone().isoformat())
        self.assertEqual(out, {})
    def test_queue_type_validation(self):
        for bad in ({"schema_version": [999]}, {"generation": -1}, {"pending": {"url": "x"}},
                    {"saved_at": "not-a-date"}, {"saved_at": None}):
            self._write_queue(self._base(**bad))
            pending, failed, gen, cd = core.load_queue_state()
            self.assertEqual(pending, [], bad)
    def test_settings_ref_bool_rejected(self):
        out = core._unpack_queue_items([{"url": "https://e.com/v", "settings_ref": True}],
                                       [{"a": 1}, {"b": 2}])
        self.assertIsNone(out[0]["settings"])
    def test_masking_new_paths(self):
        self.assertNotIn("abc123", core.mask_secrets("session=abc123"))
        self.assertNotIn("abc123", core.mask_secrets('{"session":"abc123"}'))
        self.assertNotIn("abc123", core.mask_secrets("www.e.com/v?token=abc123"))
        self.assertNotIn("abc123", core.mask_secrets("https://e.com/v#abc123token"))
        self.assertTrue(core._url_has_secret("https://cdn.e.com/token/abc12345/v.mp4"))
        self.assertTrue(core._url_has_secret(
            "https://e.com/v?redirect=https%3A%2F%2Fx.com%2F%3Ftoken%3Dabc123"))
    def test_history_legacy_secret_scrubbed(self):
        core.HISTORY_FILE.write_text(core.json.dumps(
            [{"time": "t", "title": "x token=abc123", "url": "https://e.com/v?token=abc123", "ok": True}]),
            encoding="utf-8")
        self.assertTrue(core.add_history("new", "https://e.com/w", True))
        self.assertNotIn("abc123", core.HISTORY_FILE.read_text())
    def test_refresh_sensitive(self):
        q = core.DownloadQueue()
        import threading as _t
        q.put("https://e.com/v", {"proxy": "", "cookie_file": ""}, _t.Event())
        q.refresh_sensitive("http://p:1", "/tmp/c.txt")
        item = q.items_full()[0]
        self.assertEqual(item["settings"]["proxy"], "http://p:1")
        self.assertEqual(item["settings"]["cookie_file"], "/tmp/c.txt")

class TestRound47Network(unittest.TestCase):
    def test_m3u8_routing_and_ssrf(self):
        orig = core._host_resolves_private
        core._host_resolves_private = lambda u: True
        try:
            with self.assertRaises(ValueError):
                core._fallback_item("http://internal.example/LIVE.M3U8", "r",
                                    dict(core.DEFAULT_SETTINGS), Path("."), 1, None, None, 0)
        finally:
            core._host_resolves_private = orig
    def test_cookie_domain_path_matching(self):
        with tempfile.TemporaryDirectory() as d:
            cf = Path(d) / "c.txt"
            cf.write_text(".sub.example.com\tTRUE\t/\tFALSE\t0\ta\t1\n"
                          ".com\tTRUE\t/\tFALSE\t0\tb\t2\n"
                          ".example.com\tTRUE\t/foo\tFALSE\t0\tc\t3\n", encoding="utf-8")
            self.assertEqual(core._cookie_header("https://example.com/foobar", str(cf)), "")
            self.assertIn("c=3", core._cookie_header("https://example.com/foo/bar", str(cf)))
    def test_resume_requires_meta(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d); (out / "v.mp4.part").write_bytes(b"x" * 40)
            dest, part, resume = core._find_resume(out, "v.mp4", "https://e.com/v.mp4")
            self.assertEqual(resume, 0)
            (out / "v.mp4.part.meta").write_text("[]")
            dest, part, resume = core._find_resume(out, "v.mp4", "https://e.com/v.mp4")
            self.assertEqual(resume, 0)  # 비-dict 메타로 죽지 않음
    def test_disposition_nonmedia_ext_ignored(self):
        class R: headers = {"Content-Disposition": 'attachment; filename="evil.html"'}
        with tempfile.TemporaryDirectory() as d:
            out = Path(d); dest = out / "v.mp4"; part = out / "v.mp4.part"
            self.assertEqual(core._apply_content_disposition(R(), out, dest, part, 0), (dest, part))
    def test_direct_total_rejects_bad_length(self):
        class R:
            status = 200; headers = {"Content-Length": "-5"}
        with self.assertRaises(ValueError):
            core._direct_total(R(), 0)
        class R2:
            status = 206; headers = {"Content-Length": "10", "Content-Range": "bytes 40-30/100"}
        with self.assertRaises(ValueError):
            core._direct_total(R2(), 40)

class TestRound48(unittest.TestCase):
    def test_media_query_ext_trick_rejected(self):
        html = '<video src="https://cdn.example.com/run.py?.mp4"><video src="https://cdn.example.com/v.mp4?x=1">'
        self.assertEqual(core.parse_page_media(html, "https://example.com/"), ["https://cdn.example.com/v.mp4?x=1"])
    def test_safe_media_name_whitelist(self):
        self.assertEqual(core._safe_media_name("run.py"), "run.py.download")
        self.assertEqual(core._safe_media_name("v.mp4"), "v.mp4")
    def test_cgnat_blocked(self):
        self.assertTrue(core.is_blocked_media_url("http://100.64.0.1/v.mp4"))
        self.assertFalse(core.is_blocked_media_url("http://8.8.8.8/v.mp4"))
    def test_masking_path_and_basic(self):
        self.assertNotIn("SECRET", core.redact_url("https://cdn.example.com/token/SECRET/v.mp4?hdntl=hmac=SECRET"))
        self.assertNotIn("abc123", core.mask_secrets("Authorization: Basic abc123"))
    def test_proxy_type_sentinel(self):
        self.assertEqual(core.validate_settings({"proxy": 123})["proxy"], "invalid://proxy-type")
    def test_split_email_and_port0(self):
        self.assertEqual(core.split_urls("user@www.example.com"), [])
        self.assertEqual(core.split_urls("https://example.com:0/v"), [])
    def test_canonical_scheme_distinct(self):
        self.assertNotEqual(core.canonical_url_key("http://example.com/v"),
                            core.canonical_url_key("https://example.com/v"))
    def test_referer_origin_only(self):
        h = core._direct_headers("https://user:pass@site.example/watch?token=S#frag", Path("x.part"), 0)
        self.assertEqual(h["Referer"], "https://site.example/")
    def test_cookie_flag_semantics(self):
        with tempfile.TemporaryDirectory() as d:
            cf = Path(d) / "c.txt"
            cf.write_text(".example.com\tFALSE\t/\tTRUE\t0\ta\t1\nexample.com\tTRUE\t/\tTRUE\t0\tb\t2\n")
            hdr = core._cookie_header("https://sub.example.com/v.mp4", str(cf))
            self.assertNotIn("a=1", hdr); self.assertIn("b=2", hdr)
    def test_proxy_explicit_empty(self):
        opts = {}
        core._apply_access_opts(opts, {"proxy": "", "cookie_file": ""}, "none")
        self.assertEqual(opts.get("proxy"), "")
    def test_cli_pipe_eof_and_utility_reject(self):
        import downloader
        from unittest import mock
        args = downloader._build_parser().parse_args(["--simulate"])
        with mock.patch("builtins.input", side_effect=["https://example.com/v.mp4", EOFError]):
            self.assertEqual(downloader._collect_urls(args), ["https://example.com/v.mp4"])
        self.assertEqual(downloader.main(["--version", "--quality", "720p"]), 2)
    def test_queue_future_saved_at_sentinel(self):
        with tempfile.TemporaryDirectory() as d:
            qf = Path(d) / "queue.json"
            qf.write_text('{"schema_version":1,"generation":3,"saved_at":"2999-01-01T00:00:00+09:00","pending":[],"failed":[]}')
            old = core.QUEUE_FILE
            core.QUEUE_FILE = qf
            try:
                self.assertEqual(core.load_queue_state()[2], -2)  # 미래 saved_at: 재확인 가능
            finally:
                core.QUEUE_FILE = old

class TestRound49StructuredResult(unittest.TestCase):
    import json as _json
    def _fake(self, behavior):
        import sys, types
        fake = types.ModuleType("yt_dlp")
        class FakeYDL:
            def __init__(self, opts): self.opts = opts
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def extract_info(self, url, download=True):
                return behavior(self.opts, url)
        fake.YoutubeDL = FakeYDL
        fake.version = types.SimpleNamespace(__version__="2026.01.01")
        old = sys.modules.get("yt_dlp")
        sys.modules["yt_dlp"] = fake
        self.addCleanup(lambda: sys.modules.__setitem__("yt_dlp", old) if old else sys.modules.pop("yt_dlp", None))
    def _settings(self, d, **kw):
        s = dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none"); s.update(kw); return s
    def test_title_with_429_not_rate_limited(self):
        # 49회차 재현: 제목 문자열 분류로 성공 영상이 쿨다운되던 오탐
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "v.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
            self._fake(lambda o, u: {"title": "HTTP 429 error explained",
                                     "requested_downloads": [{"filepath": str(f)}]})
            r = core.download_one("https://e.com/v", self._settings(d))
            ok, msg = r
            self.assertTrue(ok); self.assertFalse(r.rate_limited)
            self.assertFalse(core.is_rate_limited(r)); self.assertEqual(r.category, "ok")
    def test_playlist_partial_429_structured(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "v.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
            def behavior(opts, url):
                opts["logger"].error("ERROR: HTTP Error 429: Too Many Requests")
                return {"title": "목록", "entries": [
                    {"title": "a", "requested_downloads": [{"filepath": str(f)}]}, None]}
            self._fake(behavior)
            r = core.download_one("https://e.com/list", self._settings(d, playlist=True))
            self.assertTrue(r.ok); self.assertTrue(r.rate_limited); self.assertTrue(r.partial)
    def test_queue_pop_id_token(self):
        q = core.DownloadQueue()
        a = q.put("https://a.com/1", {}, None); b = q.put("https://b.com/2", {}, None)
        q.remove(a)
        self.assertIsNone(q.pop_id(a))  # 토큰 항목 사라지면 다른 항목을 꺼내지 않음
        self.assertEqual(len(q), 1)
        self.assertEqual(q.pop_id(b)["id"], b)
        q.set_paused(True)
        c = q.put("https://c.com/3", {}, None)
        self.assertIsNone(q.pop_id(c))  # 멈춤 상태 존중
    def test_preview_restore_diff_masks_proxy(self):
        with tempfile.TemporaryDirectory() as d:
            bak = Path(d) / "bak.json"
            bak.write_text(self._json.dumps({"out_dir": "/tmp/elsewhere", "proxy": "http://user:secret@127.0.0.1:8080",
                                       "cookie_file": "/home/someone/cookies.txt", "quality": "720p"}))
            cur = dict(core.DEFAULT_SETTINGS, out_dir="/tmp/here")
            new, diff = core.preview_restore_settings(bak, current=cur)
            text = "\n".join(diff)
            self.assertIn("저장 폴더", text); self.assertIn("프록시", text); self.assertIn("720p", text)
            self.assertNotIn("secret", text)
            # 쿠키 경로는 끝 3단계까지만 (드라이브·맨 앞 폴더는 숨김)
            self.assertNotIn(_os_env.path.abspath("/home/someone/cookies.txt"), text)
            self.assertIn("someone/cookies.txt", text)
            self.assertIn("cookies.txt", text)
    def test_preview_restore_same_and_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            bak = Path(d) / "bak.json"
            bak.write_text(self._json.dumps(dict(core.DEFAULT_SETTINGS)))
            new, diff = core.preview_restore_settings(bak, current=dict(core.DEFAULT_SETTINGS))
            self.assertEqual(diff, [])
            bak.write_text("[1,2]")
            self.assertIsNone(core.preview_restore_settings(bak))
    def test_fetch_metadata_playlist_429_flag(self):
        with tempfile.TemporaryDirectory() as d:
            def behavior(opts, url):
                opts["logger"].error("ERROR: HTTP Error 429")
                return {"title": "목록", "entries": [{"title": "a"}, None]}
            self._fake(behavior)
            meta, err = core.fetch_metadata("https://e.com/list", self._settings(d, playlist=True))
            self.assertTrue(meta["rate_limited"])

    def test_retry_after_explicit_not_title(self):
        cd = core.HostCooldown()
        wait = cd.record_rate_limited("https://a.com/v", "제목 Retry-After: 3600 강의", retry_after=60)
        self.assertEqual(wait, 60)
    def test_restore_expected_binding(self):
        with tempfile.TemporaryDirectory() as d:
            bak = Path(d) / "bak.json"
            bak.write_text(self._json.dumps({"quality": "720p"}))
            preview = core.preview_restore_settings(bak, current=dict(core.DEFAULT_SETTINGS))
            bak.write_text(self._json.dumps({"quality": "360p"}))  # 미리보기 뒤 교체
            old_app, old_file = core.APP_DIR, core.SETTINGS_FILE
            core.APP_DIR, core.SETTINGS_FILE = Path(d), Path(d) / "settings.json"
            try:
                self.assertIsNone(core.restore_settings(bak, expected=preview[0]))
            finally:
                core.APP_DIR, core.SETTINGS_FILE = old_app, old_file
    def test_diff_sensitive_first_cookie_parent(self):
        with tempfile.TemporaryDirectory() as d:
            bak = Path(d) / "bak.json"
            bak.write_text(self._json.dumps({"cookie_file": "/attacker/cookies.txt", "quality": "720p"}))
            cur = dict(core.DEFAULT_SETTINGS, cookie_file="/safe/cookies.txt")
            _new, diff = core.preview_restore_settings(bak, current=cur)
            self.assertTrue(diff[0].startswith("쿠키 파일"))
            self.assertIn("attacker/cookies.txt", diff[0])
    def test_queue_put_front_restores_order(self):
        q = core.DownloadQueue()
        a = q.put("https://a.com/x", {}, None); b = q.put("https://b.com/y", {}, None)
        job = q.get_ready(lambda u: "b.com" in u)
        q.put_front(job, job.get("_orig_index"))
        self.assertEqual([it["id"] for it in q.snapshot()], [a, b])


    def test_collector_strict_rate(self):
        c = core._CollectLogger()
        c.warning("nsig failed for 요청 과다(429) 강의")
        self.assertEqual(c.rate_messages, [])
        c.warning("x" * 600 + " HTTP Error 429")
        self.assertEqual(len(c.rate_messages), 1)
    def test_preview_unrelated_dict_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            bak = Path(d) / "x.json"; bak.write_text('{"hello": 1}')
            self.assertIsNone(core.preview_restore_settings(bak))
    def test_schemeless_proxy_masked_in_diff(self):
        with tempfile.TemporaryDirectory() as d:
            bak = Path(d) / "x.json"
            bak.write_text(self._json.dumps({"proxy": "user:secretpw@proxy.example:8080"}))
            _n, diff = core.preview_restore_settings(bak, current=dict(core.DEFAULT_SETTINGS))
            self.assertNotIn("secretpw", "\n".join(diff))
    @unittest.skipIf(_os_env.name == "nt", "윈도우는 유닉스 권한 비트(0600)가 없다")
    def test_backup_mode_0600(self):
        import os, stat
        with tempfile.TemporaryDirectory() as d:
            old_app, old_file = core.APP_DIR, core.SETTINGS_FILE
            core.APP_DIR, core.SETTINGS_FILE = Path(d), Path(d) / "settings.json"
            try:
                core.SETTINGS_FILE.write_text("{\"quality\": \"720p\"}")
                dest = core.backup_settings()
                self.assertEqual(stat.S_IMODE(os.stat(dest).st_mode), 0o600)
            finally:
                core.APP_DIR, core.SETTINGS_FILE = old_app, old_file
    def test_nested_fallback_partial_429_propagates(self):
        # 페이지 폴백 안 유튜브 항목의 부분 429가 바깥 결과에 전파돼야 쿨다운이 걸린다
        orig_item = core._fallback_item
        core._fallback_item = lambda *a, **k: core.DownloadResult(
            True, "good.mp4", category="rate_limited", rate_limited=True, retry_after=120, partial=True)
        orig_parse = core.parse_page_media
        core.parse_page_media = lambda html, url, **k: ["https://www.youtube.com/watch?v=abc"]
        class FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def geturl(self): return "https://example.com/post"
            def read(self, n=-1): return b"<html></html>" if not getattr(self, "_done", False) else b""
        # read 두 번째 호출부터 빈 값
        orig_urlopen = core._urlopen
        def fake_urlopen(req, timeout, proxy="", **kw):
            r = FakeResp(); state = {"n": 0}
            def read(n=-1):
                state["n"] += 1
                return b"<html></html>" if state["n"] == 1 else b""
            r.read = read
            return r
        core._urlopen = fake_urlopen
        try:
            with tempfile.TemporaryDirectory() as d:
                r = core.fallback_download("https://example.com/post", self._settings(d))
            self.assertTrue(r.ok); self.assertTrue(r.rate_limited)
            self.assertEqual(r.retry_after, 120); self.assertTrue(r.partial)
        finally:
            core._fallback_item, core.parse_page_media, core._urlopen = orig_item, orig_parse, orig_urlopen

    def test_cancelled_structured(self):
        with tempfile.TemporaryDirectory() as d:
            self._fake(lambda o, u: {"title": "x"})
            r = core.download_one("https://e.com/v", self._settings(d), cancel_flag=lambda: True)
            self.assertTrue(r.cancelled); self.assertFalse(r.rate_limited)


class TestRound50CooldownSync(unittest.TestCase):
    def setUp(self):
        self._orig = (core.APP_DIR, core.QUEUE_FILE, core.SETTINGS_FILE, core.HISTORY_FILE)
        self._tmp = tempfile.TemporaryDirectory()
        d = Path(self._tmp.name)
        core.APP_DIR = d; core.QUEUE_FILE = d / "queue.json"
        core.SETTINGS_FILE = d / "settings.json"; core.HISTORY_FILE = d / "history.json"
        core._HISTORY_SCRUBBED["hash"] = None
        core._HISTORY_CACHE.update(mtime=None, size=None, ctime=None, ino=None, items=[])
    def tearDown(self):
        core.APP_DIR, core.QUEUE_FILE, core.SETTINGS_FILE, core.HISTORY_FILE = self._orig
        self._tmp.cleanup()

    def test_transient_read_does_not_wipe_queue(self):
        # 50회차 A3: 일시 읽기 오류 시 기존 대기열·쿨다운 덮어쓰기 금지
        cd = core.HostCooldown(); cd.record_rate_limited("https://www.youtube.com/watch?v=x")
        ok, gen = core.save_queue_state(
            [{"url": "https://a.com/1", "settings": dict(core.DEFAULT_SETTINGS)}],
            [], cooldown=cd.snapshot())
        self.assertTrue(ok)
        orig = core._read_queue_raw
        core._read_queue_raw = lambda: (_ for _ in ()).throw(PermissionError("locked"))
        try:
            pending, failed, gen2, saved = core.load_queue_state()
            self.assertEqual(gen2, -2)  # 일시 오류: 저장 금지+재시도 가능 (57회차)
            ok2, _ = core.save_queue_state([], [], base_generation=0)
            self.assertFalse(ok2)
        finally:
            core._read_queue_raw = orig
        pending, failed, gen3, saved = core.load_queue_state()
        self.assertEqual(len(pending), 1)
        self.assertIn("youtube.com", saved)

    def test_cleared_cooldown_not_resurrected(self):
        # 50회차 A2: 성공으로 지운 쿨다운이 stale 스냅샷으로 부활하지 않음
        a = core.HostCooldown(); a.record_rate_limited("https://www.youtube.com/watch?v=x")
        self.assertTrue(core.sync_cooldown(a))
        b = core.HostCooldown(); core.merge_file_cooldown(b)
        self.assertGreater(b.wait_seconds("https://www.youtube.com/watch?v=y"), 0)
        b.record_success("https://www.youtube.com/watch?v=y")
        self.assertTrue(core.sync_cooldown(b))
        # A가 다른 호스트 429로 다시 sync해도 youtube는 되살아나지 않는다
        a.record_rate_limited("https://vimeo.com/1")
        self.assertTrue(core.sync_cooldown(a))
        self.assertEqual(a.wait_seconds("https://www.youtube.com/watch?v=z"), 0)
        _p, _f, _g, saved = core.load_queue_state()
        self.assertEqual(saved.get("youtube.com", {}).get("remain", 0), 0)
        self.assertGreater(saved.get("vimeo.com", {}).get("remain", 0), 0)

    def test_merge_file_cooldown_readonly(self):
        # 50회차 A1: 시작 전 읽기 전용 병합으로 다른 프로세스 429 반영
        other = core.HostCooldown(); other.record_rate_limited("https://www.youtube.com/watch?v=x")
        self.assertTrue(core.sync_cooldown(other))
        _p, _f, gen_before, _s = core.load_queue_state()
        mine = core.HostCooldown()
        self.assertTrue(core.merge_file_cooldown(mine))
        self.assertGreater(mine.wait_seconds("https://youtu.be/abc"), 0)
        _p, _f, gen_after, _s = core.load_queue_state()
        self.assertEqual(gen_before, gen_after)  # 쓰기 없음

    def test_restore_settings_cas_current(self):
        # 50회차 A4: 미리보기 뒤 다른 프로세스 변경을 덮지 않음
        import json as _j
        s = core.load_settings(); s["proxy"] = "http://127.0.0.1:2222"
        core.save_settings(s)
        bak = Path(self._tmp.name) / "bak.json"
        bak.write_text(_j.dumps({"proxy": "http://127.0.0.1:1111"}), encoding="utf-8")
        cur = core.load_settings()
        preview = core.preview_restore_settings(bak, current=cur)
        self.assertIsNotNone(preview)
        s2 = core.load_settings(); s2["proxy"] = "http://127.0.0.1:3333"
        core.save_settings(s2)
        self.assertIsNone(core.restore_settings(bak, expected=preview[0], expected_current=cur))
        self.assertEqual(core.load_settings()["proxy"], "http://127.0.0.1:3333")

    def test_history_cache_not_stale_after_replace(self):
        # 50회차 A5: 읽기와 stat 사이 교체 시 옛 내용 캐시 금지
        core.add_history("old-title", "https://a.com/1", True)
        self.assertEqual(core.load_history()[0]["title"], "old-title")
        # 외부 교체 시뮬레이션: 파일 직접 교체 후 캐시 키가 달라져야 한다
        import json as _j, os as _os, time as _t
        core.HISTORY_FILE.write_text(_j.dumps(
            [{"time": "2026-01-01T00:00:00", "title": "new-title",
              "url": "https://a.com/2", "ok": True}]), encoding="utf-8")
        _t.sleep(0.01); _os.utime(core.HISTORY_FILE, None)
        self.assertEqual(core.load_history()[0]["title"], "new-title")

    def test_history_scrub_cache_still_scrubs_legacy(self):
        # 스크럽 캐시 최적화가 레거시 비밀 정리를 건너뛰지 않음
        import json as _j
        core.HISTORY_FILE.write_text(_j.dumps(
            [{"time": "t", "title": "token=secret123", "url": "https://a.com/?token=secret123",
              "ok": True}]), encoding="utf-8")
        core.add_history("새 기록", "https://a.com/2", True)
        text = core.HISTORY_FILE.read_text(encoding="utf-8")
        self.assertNotIn("secret123", text)
        core.add_history("또 새 기록", "https://a.com/3", True)
        self.assertEqual(len(core.load_history()), 3)


class TestRound51BackupAndCli(unittest.TestCase):
    def setUp(self):
        self._orig = (core.APP_DIR, core.SETTINGS_FILE)
        self._tmp = tempfile.TemporaryDirectory()
        d = Path(self._tmp.name)
        core.APP_DIR = d; core.SETTINGS_FILE = d / "settings.json"
    def tearDown(self):
        core.APP_DIR, core.SETTINGS_FILE = self._orig
        self._tmp.cleanup()

    def _future_backups(self, n=5):
        import json as _j
        paths = []
        for i in range(n):
            f = core.APP_DIR / f"settings-backup-2999010{i+1}-000000-000000.json"
            f.write_text(_j.dumps(dict(core.DEFAULT_SETTINGS, quality="360p")), encoding="utf-8")
            paths.append(f)
        return paths

    def test_backup_not_pruned_by_future_backups(self):
        # 51회차: 미래 날짜 백업 5개가 있어도 방금 만든 백업은 남는다
        self._future_backups()
        core.save_settings(dict(core.DEFAULT_SETTINGS, quality="720p"))
        dest = core.backup_settings()
        self.assertIsNotNone(dest); self.assertTrue(Path(dest).exists())

    def test_corrupt_settings_not_backed_up(self):
        # 51회차: 손상 설정 백업이 정상 백업을 밀어내지 않는다
        olds = self._future_backups()
        core.SETTINGS_FILE.write_text("{corrupt!!!", encoding="utf-8")
        self.assertIsNone(core.backup_settings())
        self.assertTrue(all(f.exists() for f in olds))

    def test_restore_keeps_source_backup(self):
        # 51회차: 복원 전 자동 백업 prune이 복원 원본을 지우지 않는다
        import json as _j
        self._future_backups()
        src = core.APP_DIR / "settings-backup-20200101-000000-000000.json"
        src.write_text(_j.dumps(dict(core.DEFAULT_SETTINGS, quality="480p")), encoding="utf-8")
        core.save_settings(dict(core.DEFAULT_SETTINGS, quality="720p"))
        r = core.restore_settings(src)
        self.assertIsNotNone(r); self.assertTrue(src.exists())
        self.assertEqual(core.load_settings()["quality"], "480p")

    def test_preview_warns_hidden_changes(self):
        # 51회차: 미래 스키마/미지 키/잘못된 프록시/없는 쿠키를 diff에 경고
        import json as _j
        bak = core.APP_DIR / "bak.json"
        bak.write_text(_j.dumps(dict(core.DEFAULT_SETTINGS, schema_version=99,
                                     future_key=1, proxy="socks5://127.0.0.1:1080",
                                     cookie_file="/no/such/Downloads/cookies.txt")),
                       encoding="utf-8")
        _new, diff = core.preview_restore_settings(bak, current=dict(core.DEFAULT_SETTINGS))
        joined = "\n".join(diff)
        self.assertIn("더 새로운 버전", joined); self.assertIn("future_key", joined)
        self.assertIn("프록시 형식이 올바르지", joined); self.assertIn("쿠키 파일이 이 컴퓨터에 없", joined)

    def test_canonical_youtube_alias_hosts(self):
        # 51회차: music/tv 유튜브도 같은 영상으로 본다 (중복·동시 락 일치)
        k = core.canonical_url_key("https://www.youtube.com/watch?v=VID123456")
        self.assertEqual(k, core.canonical_url_key("https://music.youtube.com/watch?v=VID123456"))
        self.assertEqual(k, core.canonical_url_key("https://tv.youtube.com/watch?v=VID123456"))

    def test_cli_rejects_bad_values_before_save(self):
        # 51회차: 잘못된 프록시/쿠키가 --save-settings로 저장되지 않는다
        import downloader
        core.save_settings(dict(core.DEFAULT_SETTINGS))
        rc = downloader.main(["https://example.com/v.mp4", "--proxy", "socks5://127.0.0.1:1080",
                              "--save-settings"])
        self.assertEqual(rc, 2)
        self.assertEqual(core.load_settings()["proxy"], "")
        rc = downloader.main(["https://example.com/v.mp4", "--cookie-file", "/no/such/cookies.txt",
                              "--save-settings"])
        self.assertEqual(rc, 2)
        self.assertEqual(core.load_settings()["cookie_file"], "")

    def test_cli_quality_vs_saved_audio_only(self):
        # 51회차: 저장된 소리만 + --quality 조용한 무시 금지
        import downloader
        core.save_settings(dict(core.DEFAULT_SETTINGS, audio_only=True, format="mp3"))
        rc = downloader.main(["https://example.com/v.mp4", "--quality", "360p"])
        self.assertEqual(rc, 2)

class TestRound52AdversarialB(unittest.TestCase):
    def test_tooltip_after_init(self):
        import gui, inspect
        self.assertIn("_after", inspect.getsource(gui.Tooltip.__init__))
    def test_settings_case_and_types(self):
        self.assertEqual(core.validate_settings({"cookies": "NONE"})["cookies"], "none")
        self.assertEqual(core.validate_settings({"cookies": "bogus"})["cookies"], "none")
        self.assertEqual(core.validate_settings({"format": "WEBM"})["format"], "webm")
        self.assertEqual(core.validate_settings({"quality": "1080P"})["quality"], "1080p")
        self.assertEqual(core.validate_settings({"speed_limit_kbps": "100"})["speed_limit_kbps"], 100)
        self.assertEqual(core.validate_settings({"playlist_limit": 5.0})["playlist_limit"], 5)
        self.assertTrue(core.validate_settings({"audio_only": "true"})["audio_only"])
    def test_error_rules_proxy_win_disk(self):
        self.assertEqual(core.error_category("HTTP Error 407: Proxy Authentication Required"), "proxy")
        self.assertEqual(core.error_category("[WinError 5] Access is denied"), "permission")
        self.assertEqual(core.error_category("[WinError 112] There is not enough space on the disk"), "disk")
        self.assertEqual(core.error_category("Conversion failed: ffmpeg not found"), "ffmpeg")
        self.assertEqual(core.error_category("Postprocessing: No space left on device"), "disk")
        self.assertNotEqual(core.error_category("Passwordless authentication required"), "password")
        self.assertEqual(core.error_category("HTTP Error 502: Bad Gateway"), "http")
    def test_sanitize_newline(self):
        self.assertEqual(core.sanitize_text("a\nb\tc"), "a b c")
    def test_cli_invalid_url_rc(self):
        import downloader
        from unittest import mock
        with mock.patch.object(downloader, "download_one", return_value=(True, "ok")), \
             mock.patch.object(downloader, "load_settings_with_status", return_value=(dict(core.DEFAULT_SETTINGS), "ok")), \
             mock.patch.object(downloader, "has_ffmpeg", return_value=True):
            rc = downloader.main(["not-a-url", "https://example.com/a.mp4"])
        self.assertEqual(rc, 1)
    def test_cli_empty_out_and_huge(self):
        import downloader
        self.assertEqual(downloader.main(["https://example.com/a.mp4", "--out", ""]), 2)
        self.assertEqual(downloader.main(["https://example.com/a.mp4", "--playlist-limit", "99999"]), 2)


class TestRound52AdversarialA(unittest.TestCase):
    def test_cooldown_elapsed_not_polluted(self):
        import time
        from datetime import datetime, timedelta
        saved = (datetime.now().astimezone() - timedelta(seconds=300)).isoformat()
        out = core._cooldown_remaining({"a": {"remain": 600, "until": time.time()+300}, "b": {"remain": 600}}, saved)
        self.assertLessEqual(out["b"]["remain"], 301)
    def test_korean_particle_url(self):
        self.assertEqual(core.split_urls("https://example.com/video.mp4를 다운로드해줘"), ["https://example.com/video.mp4"])
    def test_hmac_mask(self):
        u = "https://cdn.example.com/exp=1893456000~hmac=deadbeef/v.mp4"
        self.assertTrue(core._url_has_secret(u)); self.assertNotIn("deadbeef", core.mask_secrets(u))
    def test_reserved_and_size(self):
        self.assertTrue(core.safe_filename("CONIN$.mp4").startswith("_"))
        self.assertEqual(core.human_size(1024**2-1), "1.0MB")


class TestRound53Residual(unittest.TestCase):
    def test_decompress_deflate_both_wrappings(self):
        import zlib, gzip
        data = b"hello" * 100
        self.assertEqual(core._decompress_bytes(zlib.compress(data), "deflate", 10**6), data)
        raw = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        self.assertEqual(core._decompress_bytes(raw.compress(data) + raw.flush(), "deflate", 10**6), data)
        self.assertEqual(core._decompress_bytes(gzip.compress(data), "gzip", 10**6), data)
        self.assertEqual(len(core._decompress_bytes(gzip.compress(b"x" * 10000), "gzip", 100)), 100)
    def test_decode_page_charset(self):
        html = '<video src="https://cdn.example.com/영상.mp4"></video>'
        self.assertIn("영상.mp4", core._decode_page(html.encode("euc-kr"), "text/html; charset=euc-kr"))
        self.assertIn("영상.mp4", core._decode_page(html.encode("euc-kr"), "text/html"))  # CP949 폴백
        meta = '<meta charset="euc-kr">' + html
        self.assertIn("영상.mp4", core._decode_page(meta.encode("euc-kr"), "text/html"))
    def test_unique_path_exhaustion(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "a.mp4"; base.write_bytes(b"x")
            orig = core.os.path.lexists
            with mock.patch.object(core.os.path, "lexists",
                                   side_effect=lambda p: orig(p) or " (" in str(p) and str(p).split(" (")[1].split(")")[0].isdigit()):
                got = core.unique_path(base)
            self.assertNotEqual(got, base)
            self.assertFalse(orig(got))

    def test_cookie_file_validation(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "history.json"; bad.write_text("[]")
            self.assertIn("형식", core.validate_cookie_file(bad))
            good = Path(d) / "cookies.txt"
            good.write_text(".example.com\tTRUE\t/\tTRUE\t1893456000\tsid\tabc\n")
            self.assertEqual(core.validate_cookie_file(good), "")
            self.assertIn("찾을 수 없습니다", core.validate_cookie_file(Path(d) / "none.txt"))

class TestRound54(unittest.TestCase):
    def test_decompress_bomb_capped(self):
        import gzip as _gz
        data = _gz.compress(b"A" * 10_000_000)
        out = core._decompress_bytes(data, "gzip", 1000)
        self.assertEqual(len(out), 1000)
    def test_cookie_boundaries(self):
        import tempfile, os
        lines = [
            "www.example.com\tFALSE\t/\tFALSE\t2999999999\ta\t1",
            ".co.kr\tTRUE\t/\tFALSE\t2999999999\tb\t2",
            ".example.com\tTRUE\t/foo\tFALSE\t-1\tc\t3",
            ".example.com\tTRUE\t/\tFALSE\t2999999999\tbad name\t4",
            ".example.com\tTRUE\t/foo\tFALSE\t2999999999\td\t5",
            ".example.com\tTRUE\t/\tFALSE\t2999999999\td\t6",
        ]
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".txt") as f:
            f.write("\n".join(lines)); path = f.name
        try:
            h = core._cookie_header("https://www.example.com/foo/bar", path)
            self.assertIn("a=1", h); self.assertNotIn("b=2", h)
            self.assertNotIn("c=3", h); self.assertNotIn("bad", h)
            self.assertLess(h.index("d=5"), h.index("d=6"))  # 구체 경로 먼저
            h2 = core._cookie_header("https://example.com./", path)
            self.assertIn("d=6", h2)
        finally:
            os.unlink(path)
    def test_retry_after_variants(self):
        self.assertEqual(core.parse_retry_after("retry after 2 minutes"), 120)
        self.assertEqual(core.parse_retry_after(b"120"), None)  # 바이트 문자열은 헤더 경로에서만
        self.assertEqual(core.parse_retry_after({"Retry-After": b"90"}), 90)
        self.assertEqual(core.parse_retry_after({"Retry-After": "120.0"}), 120)
        cd = core.HostCooldown()
        self.assertGreaterEqual(cd.record_rate_limited("https://a.com/x", retry_after="120"), 60)
    def test_progress_hook_defensive(self):
        import downloader
        downloader._progress_hook(None); downloader._progress_hook({})
        downloader._progress_hook({"status": "downloading"})
        downloader._progress_hook({"status": "downloading", "total_bytes": 10, "downloaded_bytes": "x"})

class TestRound55(unittest.TestCase):
    def test_errno_not_permission(self):
        for e, cat in [("[Errno 111] Connection refused", "network"),
                       ("[Errno 110] Connection timed out", "network"),
                       ("[Errno 104] Connection reset by peer", "network"),
                       ("<urlopen error [Errno 11001] getaddrinfo failed>", "dns"),
                       ("[WinError 53] network path", "network"),
                       ("[WinError 59] network error", "network"),
                       ("[Errno 13] Permission denied", "permission"),
                       ("[WinError 5] Access is denied", "permission"),
                       ("[WinError 32] being used", "permission"),
                       ("[Errno 28] No space left", "disk"),
                       ("[WinError 112] disk full", "disk")]:
            self.assertEqual(core.error_category(e), cat, e)
    def test_split_urls_case_and_order(self):
        self.assertEqual(core.split_urls("HTTPS://youtu.be/abc123"), ["https://youtu.be/abc123"])
        got = core.split_urls("www.youtube.com/watch?v=AAA111 https://youtu.be/BBB222")
        self.assertIn("AAA111", got[0]); self.assertIn("BBB222", got[1])
        self.assertTrue(core.split_urls("WWW.YOUTUBE.COM/watch?v=AAA111"))

    def test_adversarial_a_round55(self):
        self.assertEqual(core.validate_settings({"playlist_limit": float("inf")})["playlist_limit"], 0)
        self.assertEqual(core.validate_settings({"playlist_limit": float("nan")})["playlist_limit"], 0)
        self.assertEqual(core.validate_settings({"playlist_limit": "9" * 5000})["playlist_limit"], 0)
        self.assertEqual(core.human_size(10 ** 400), "아주 큼")
        self.assertEqual(core.human_eta(10 ** 400), "오래 걸림")
        self.assertEqual(core.next_backoff(float("inf")), 600)
        self.assertEqual(core.parse_retry_after("Retry-After: " + "9" * 400), 3600)
        self.assertEqual(core.split_urls("https://example.com/\ud800.mp4"), ["https://example.com/.mp4"])
        self.assertEqual(core.error_category("디스크 공간이 부족합니다"), "disk")
        self.assertEqual(core._decode_page("영상".encode("utf-16"), ""), "영상")
        # 락 파일은 prune 대상이 아님
        import tempfile, os, time
        old_dir = core.APP_DIR
        with tempfile.TemporaryDirectory() as td:
            core.APP_DIR = Path(td)
            try:
                lock = core.APP_DIR / "dl-test.lock"; lock.write_text("")
                os.utime(lock, (time.time() - 8 * 86400,) * 2)
                core._prune_app_files()
                self.assertTrue(lock.exists())
            finally:
                core.APP_DIR = old_dir
    def test_round56_surrogate_and_reentrant_lock(self):
        self.assertTrue(core.canonical_url_key("https://example.com/\ud800"))
        self.assertTrue(core.redact_url("https://example.com/\ud800?token=abc"))
        self.assertNotIn("abc", core.redact_url("https://example.com/?token=abc"))
        import tempfile
        old_dir = core.APP_DIR
        with tempfile.TemporaryDirectory() as td:
            core.APP_DIR = Path(td)
            try:
                with core._file_lock("x.lock", timeout=0) as a:
                    with core._file_lock("x.lock", timeout=0) as b:
                        self.assertTrue(a and b)
                with core._file_lock("x.lock", timeout=0) as c:
                    self.assertTrue(c)
            finally:
                core.APP_DIR = old_dir
    def test_round56_cooldown_and_cp949(self):
        cd = core.HostCooldown()
        cd.restore({"example.com": {"remain": 3600, "at": 1}})
        cd.record_rate_limited("https://example.com/v", retry_after=60)
        self.assertGreater(cd.wait_seconds("https://example.com/v"), 3000)
        cd2 = core.HostCooldown()
        cd2.record_success("https://example.com/v")
        self.assertIn("cleared_at", cd2.snapshot()["example.com"])
        self.assertEqual(core._loads_loose('{"품질": 1}'.encode("cp949")), {"품질": 1})
    def test_neutral_wording(self):
        self.assertNotIn("실패 목록", core.translate_error("HTTP Error 429: Too Many Requests"))
        self.assertNotIn("로더실행.bat", core.translate_error("Unable to extract player response"))


class TestRound57Residual(unittest.TestCase):
    """57회차: 남은 목록(일시 오류 세대/병합 절단/복원 CAS/재개 검증자/206 부분 구간)"""
    def setUp(self):
        self._orig = (core.APP_DIR, core.SETTINGS_FILE, core.QUEUE_FILE)
        self._tmp = tempfile.TemporaryDirectory()
        d = Path(self._tmp.name)
        core.APP_DIR = d; core.SETTINGS_FILE = d / "settings.json"; core.QUEUE_FILE = d / "queue.json"
        # 로컬 서버 통합 테스트: SSRF/디스크 검사는 별도 테스트로 검증됨
        self._orig_net = (core.is_blocked_media_url, core._host_resolves_private, core.free_space)
        core.is_blocked_media_url = lambda u: False
        core._host_resolves_private = lambda u: False
        core.free_space = lambda p: 10 * 1024**3
    def tearDown(self):
        core.APP_DIR, core.SETTINGS_FILE, core.QUEUE_FILE = self._orig
        core.is_blocked_media_url, core._host_resolves_private, core.free_space = self._orig_net
        self._tmp.cleanup()

    def test_transient_queue_generation_distinguished(self):
        ok, gen = core.save_queue_state(
            [{"url": "https://example.com/a.mp4", "settings": None}], [])
        self.assertTrue(ok)
        orig = core._read_queue_raw
        core._read_queue_raw = lambda: (_ for _ in ()).throw(PermissionError("locked"))
        try:
            self.assertEqual(core.load_queue_state()[2], -2)  # 일시 오류: 재시도 가능
        finally:
            core._read_queue_raw = orig
        pending, _f, gen2, _c = core.load_queue_state()
        self.assertEqual((len(pending), gen2), (1, gen))

    def test_queue_merge_over_1000_not_truncated(self):
        items = [{"url": f"https://example.com/{i}.mp4", "settings": None} for i in range(1500)]
        ok, _gen = core.save_queue_state(items, [])
        self.assertTrue(ok)
        pending, _f, _g, _c = core.load_queue_state()
        self.assertEqual(len(pending), 1500)  # 병합 합집합이 1000에서 조용히 잘리지 않음

    def test_restore_cas_checked_inside_lock(self):
        import json as _j
        core.save_settings(dict(core.DEFAULT_SETTINGS, quality="720p"))
        bak = Path(self._tmp.name) / "bak.json"
        bak.write_text(_j.dumps({"quality": "480p"}), encoding="utf-8")
        cur = core.load_settings()
        preview = core.preview_restore_settings(bak, current=cur)
        orig_backup = core.backup_settings
        def racing_backup(protect=None):
            # 미리보기~저장 사이에 다른 프로세스가 설정을 바꾼 상황
            core.save_settings(dict(core.DEFAULT_SETTINGS, quality="360p"))
            return Path(self._tmp.name) / "auto.json"
        core.backup_settings = racing_backup
        try:
            self.assertIsNone(core.restore_settings(
                bak, expected=preview[0], expected_current=cur))
        finally:
            core.backup_settings = orig_backup
        self.assertEqual(core.load_settings()["quality"], "360p")  # 경합 변경 보존

    def _serve(self, handler):
        import threading
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        return srv.server_address[1]

    def test_partial_206_segments_continue(self):
        from http.server import BaseHTTPRequestHandler
        payload = b"\x00\x00\x00\x18ftypmp42" + b"A" * 5000
        ranges = []
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                start = 0
                if self.headers.get("Range"):
                    start = int(self.headers["Range"].split("=")[1].split("-")[0])
                ranges.append(start)
                end = min(len(payload) - 1, start + 999)
                body = payload[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("ETag", '"v1"')
                self.end_headers(); self.wfile.write(body)
        port = self._serve(H)
        out = Path(self._tmp.name) / "out"; out.mkdir()
        name = core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
        self.assertEqual((out / name).read_bytes(), payload)
        self.assertGreater(len(ranges), 1)  # 부분 구간을 이어 요청함

    def test_quoted_cookie_path_normalized(self):
        s = core.validate_settings({"cookie_file": '"/tmp/cookies.txt"'})
        self.assertEqual(s["cookie_file"], _os_env.path.abspath("/tmp/cookies.txt"))

    def test_validatorless_resume_restarts(self):
        import hashlib, json as _j
        from http.server import BaseHTTPRequestHandler
        payload = b"\x00\x00\x00\x18ftypmp42" + b"B" * 3000
        seen_range = []
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                seen_range.append(self.headers.get("Range"))
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers(); self.wfile.write(payload)
        port = self._serve(H)
        out = Path(self._tmp.name) / "out2"; out.mkdir()
        url = f"http://127.0.0.1:{port}/v.mp4"
        # 검증자 없는 옛 부분 파일 (원본이 바뀌었을 수 있음)
        (out / "v.mp4.part").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"X" * 1000)
        (out / "v.mp4.part.meta").write_text(_j.dumps(
            {"url_hash": hashlib.sha256(url.encode()).hexdigest(),
             "total": len(payload), "etag": None, "last_modified": None}))
        name = core._download_direct(url, "r", out, 1, None, None)
        self.assertEqual((out / name).read_bytes(), payload)  # 하이브리드 아님
        self.assertEqual(seen_range, [None])  # Range 없이 처음부터


    def test_encoded_partial_206_not_accepted_as_complete(self):
        import gzip as _gzip
        from http.server import BaseHTTPRequestHandler
        payload = b"\x00\x00\x00\x18ftypmp42" + b"C" * 5000
        body = _gzip.compress(payload[:1000])
        calls = []
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                calls.append(self.headers.get("Range"))
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Range", f"bytes 0-999/{len(payload)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
        port = self._serve(H)
        out = Path(self._tmp.name) / "out-enc"; out.mkdir()
        with self.assertRaises(ValueError):
            core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
        self.assertEqual(list(out.glob("v.mp4")), [])  # 잘린 파일이 완성으로 남지 않음
        self.assertGreaterEqual(len(calls), 2)  # 처음부터 한 번 재요청 후 중단

    def test_encoded_full_206_accepted(self):
        import gzip as _gzip
        from http.server import BaseHTTPRequestHandler
        payload = b"\x00\x00\x00\x18ftypmp42" + b"D" * 3000
        body = _gzip.compress(payload)
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Range", f"bytes 0-{len(payload)-1}/{len(payload)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
        port = self._serve(H)
        out = Path(self._tmp.name) / "out-enc-full"; out.mkdir()
        name = core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
        self.assertEqual((out / name).read_bytes(), payload)

    def test_queue_transient_retry_sync_remove_merge(self):
        ok, _gen = core.save_queue_state(
            [{"url": "https://example.com/a.mp4", "settings": None}], [],
            cooldown={"example.com": {"remain": 600, "at": 2999999999}})
        self.assertTrue(ok)
        orig = core._read_queue_raw
        calls = {"n": 0}
        def flaky():
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError("locked")
            return orig()
        core._read_queue_raw = flaky
        try:
            cd = core.HostCooldown()
            self.assertTrue(core.merge_file_cooldown(cd))
            self.assertGreater(cd.wait_seconds("https://example.com/a.mp4"), 0)
            # remove 경로도 일시 오류를 재시도해 항목을 실제로 지운다
            calls["n"] = 0
            self.assertTrue(core.remove_from_saved_queue("https://example.com/a.mp4"))
            pending, _f, _g, _c = core.load_queue_state()
            self.assertEqual(pending, [])
            # sync 경로도 일시 오류 뒤 쿨다운을 저장한다
            calls["n"] = 0
            cd2 = core.HostCooldown()
            cd2.record_rate_limited("https://example.org/v", retry_after=120)
            self.assertTrue(core.sync_cooldown(cd2))
            _p, _f, _g, saved = core.load_queue_state()
            self.assertIn("example.org", saved)
        finally:
            core._read_queue_raw = orig

    def test_partial_backup_restore_preserves_omitted_keys(self):
        import json as _j
        core.save_settings(dict(core.DEFAULT_SETTINGS, quality="720p", proxy="http://127.0.0.1:8080",
                                out_dir="/tmp/keep-me", speed_limit_kbps=1234))
        bak = Path(self._tmp.name) / "partial.json"
        bak.write_text(_j.dumps({"quality": "480p"}), encoding="utf-8")
        preview = core.preview_restore_settings(bak)
        self.assertIsNotNone(preview)
        new, diff = preview
        self.assertEqual(new["quality"], "480p")
        self.assertEqual(new["proxy"], "http://127.0.0.1:8080")  # 없는 키는 현재 값 유지
        self.assertEqual(new["out_dir"], _os_env.path.abspath("/tmp/keep-me"))
        self.assertFalse(any("프록시" in d for d in diff))
        restored = core.restore_settings(bak)
        self.assertIsNotNone(restored)
        cur = core.load_settings()
        self.assertEqual(cur["quality"], "480p")
        self.assertEqual(cur["proxy"], "http://127.0.0.1:8080")
        self.assertEqual(cur["out_dir"], _os_env.path.abspath("/tmp/keep-me"))
        self.assertEqual(cur["speed_limit_kbps"], 1234)


    def test_unknown_total_206_continues_to_eof(self):
        from http.server import BaseHTTPRequestHandler
        payload = b"\x00\x00\x00\x18ftypmp42" + b"E" * 500
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                start = 0
                if self.headers.get("Range"):
                    start = int(self.headers["Range"].split("=")[1].split("-")[0])
                if start >= len(payload):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(payload)}")
                    self.end_headers(); return
                end = min(len(payload) - 1, start + 49)
                body = payload[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Range", f"bytes {start}-{end}/*")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
        port = self._serve(H)
        out = Path(self._tmp.name) / "out-star"; out.mkdir()
        name = core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
        self.assertEqual((out / name).read_bytes(), payload)

    def test_etag_change_resume_restarts_not_hybrid(self):
        import hashlib, json as _j
        from http.server import BaseHTTPRequestHandler
        new_payload = b"\x00\x00\x00\x18ftypmp42" + b"N" * 3000
        seen = []
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                seen.append(self.headers.get("Range"))
                if self.headers.get("Range"):
                    start = int(self.headers["Range"].split("=")[1].split("-")[0])
                    body = new_payload[start:]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(new_payload)-1}/{len(new_payload)}")
                    self.send_header("ETag", '"v2"')
                else:
                    body = new_payload
                    self.send_response(200)
                    self.send_header("ETag", '"v2"')
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
        port = self._serve(H)
        out = Path(self._tmp.name) / "out-etag"; out.mkdir()
        url = f"http://127.0.0.1:{port}/v.mp4"
        (out / "v.mp4.part").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"O" * 1000)
        (out / "v.mp4.part.meta").write_text(_j.dumps(
            {"url_hash": hashlib.sha256(url.encode()).hexdigest(),
             "total": len(new_payload), "etag": '"v1"', "last_modified": None}))
        name = core._download_direct(url, "r", out, 1, None, None)
        self.assertEqual((out / name).read_bytes(), new_payload)
        self.assertIn(None, seen)  # 처음부터 다시 받음

    def test_disposition_partial_206_completes(self):
        from http.server import BaseHTTPRequestHandler
        payload = b"\x00\x00\x00\x18ftypmp42" + b"F" * 2000
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                start = 0
                if self.headers.get("Range"):
                    start = int(self.headers["Range"].split("=")[1].split("-")[0])
                end = min(len(payload) - 1, start + 499)
                body = payload[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Disposition", 'attachment; filename="movie.mp4"')
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("ETag", '"v1"')
                self.end_headers(); self.wfile.write(body)
        port = self._serve(H)
        out = Path(self._tmp.name) / "out-disp"; out.mkdir()
        name = core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
        self.assertEqual(name, "movie.mp4")
        self.assertEqual((out / name).read_bytes(), payload)

    def test_small_segments_over_100_complete(self):
        from http.server import BaseHTTPRequestHandler
        payload = b"\x00\x00\x00\x18ftypmp42" + b"G" * 2000
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                start = 0
                if self.headers.get("Range"):
                    start = int(self.headers["Range"].split("=")[1].split("-")[0])
                end = min(len(payload) - 1, start + 9)
                body = payload[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
        port = self._serve(H)
        out = Path(self._tmp.name) / "out-smallseg"; out.mkdir()
        name = core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
        self.assertEqual((out / name).read_bytes(), payload)

    def test_queue_load_does_not_truncate_file_and_save_signals(self):
        import json as _j
        from datetime import datetime
        items = [{"url": f"https://example.com/{i}.mp4", "settings": None} for i in range(5001)]
        core.QUEUE_FILE.write_text(_j.dumps({
            "schema_version": 1, "generation": 7,
            "saved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "settings_table": [], "pending": items, "failed": [], "cooldown": {}}))
        pending, _f, gen, _c = core.load_queue_state(readonly=True)
        self.assertEqual((len(pending), gen), (5000, 7))
        raw = _j.loads(core.QUEUE_FILE.read_text())
        self.assertEqual(len(raw["pending"]), 5001)  # 읽기만으로 파일 절단 없음
        result = core.save_queue_state(items, [])
        ok, _g = result
        self.assertTrue(ok); self.assertEqual(result.truncated, 1)

    def test_queue_saved_at_invalid_quarantined_and_lock_failure(self):
        import json as _j
        core.QUEUE_FILE.write_text(_j.dumps(
            {"schema_version": 1, "generation": 3, "pending": [], "failed": []}))
        _p, _f, gen, _c = core.load_queue_state()
        self.assertEqual(gen, 0)  # 영구 -1 아님
        self.assertFalse(core.QUEUE_FILE.exists())  # 격리됨
        # 락 실패는 -2
        orig = core._file_lock
        import contextlib
        @contextlib.contextmanager
        def no_lock(*a, **k):
            yield False
        core._file_lock = no_lock
        try:
            self.assertEqual(core.load_queue_state()[2], -2)
        finally:
            core._file_lock = orig

    def test_settings_non_dict_corrupt_and_restore_unknown_preserved(self):
        import json as _j
        core.SETTINGS_FILE.write_text("[]")
        _s, state = core.load_settings_with_status()
        self.assertEqual(state, "corrupt")
        core.save_settings(dict(core.DEFAULT_SETTINGS, quality="720p"))
        raw = _j.loads(core.SETTINGS_FILE.read_text()); raw["future_key"] = 123
        core.SETTINGS_FILE.write_text(_j.dumps(raw))
        bak = Path(self._tmp.name) / "bak2.json"
        bak.write_text(_j.dumps({"quality": "480p"}))
        self.assertIsNotNone(core.restore_settings(bak))
        raw2 = _j.loads(core.SETTINGS_FILE.read_text())
        self.assertEqual(raw2["quality"], "480p")
        self.assertEqual(raw2["future_key"], 123)  # 미지 키 보존

    def test_queue_5000_operations_fast(self):
        import threading as _t, time as _time
        q = core.DownloadQueue()
        start = _time.time()
        for i in range(5000):
            q.put(f"https://example.com/v{i}", {}, _t.Event())
        self.assertEqual(len(q.snapshot()), 5000)
        self.assertTrue(q.move_to_front(5000))
        n = 0
        while q.get(timeout=0):
            n += 1
        self.assertEqual(n, 5000)
        self.assertLess(_time.time() - start, 5)

    def test_gui_layout_guards_58(self):
        src = Path(__file__).with_name("gui.py").read_text(encoding="utf-8")
        self.assertIn('_canvas.bind("<Configure>", _sync_adv)', src)  # 고급 설정 빈 화면 방지
        self.assertIn('box.insert("end", *(', src)  # 5000행 일괄 삽입
        self.assertIn('state.get("sig")', src)  # 변경 없으면 재렌더 생략
        self.assertIn('combo.bind(seq, lambda e: "break")', src)  # 휠로 설정 변경 방지 (위젯 바인딩)

    def test_split_urls_paren_flood_fast(self):
        import time as _t
        start = _t.time()
        self.assertEqual(core.split_urls("https://example.com/v" + ")" * 80000),
                         ["https://example.com/v"])
        self.assertLess(_t.time() - start, 3)  # 이전 O(n^2)는 8초 이상
        self.assertEqual(core.split_urls("https://example.com/a_(b) https://example.com/c)"),
                         ["https://example.com/a_(b)", "https://example.com/c"])

    def test_review58_findings(self):
        import tempfile
        # A4: 폴더명 템플릿 해석 방지
        o = core.build_opts(dict(core.DEFAULT_SETTINGS, out_dir="/tmp/%(title)s-x"))
        self.assertEqual(o["paths"]["home"], _os_env.path.abspath("/tmp/%(title)s-x"))
        self.assertNotIn("/tmp/", o["outtmpl"])
        # A7: 설정 오류는 쿠키 재시도 제외
        self.assertEqual(core._next_cookie_attempt("chrome", "chrome",
                         ValueError("쿠키 파일을 찾을 수 없습니다: /x/login/403")), "__stop__")
        # A9: 만료 쿠키 거부
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tFALSE\t1000000000\tsid\tv\n")
            name = f.name
        self.assertIn("만료", core.validate_cookie_file(name))
        # A6: 타입 이상 결과
        with self.assertRaises(RuntimeError):
            core._verify_result_files({"entries": ({"requested_downloads": [{"filepath": 123}]},)})
        # A1: 수집기 인증 오류
        c = core._CollectLogger(); c.error("ERROR: HTTP Error 403: Forbidden")
        self.assertTrue(c.auth_messages)


class TestRound60(unittest.TestCase):
    def test_selector_codec_first(self):
        sel = core.format_selector("최고화질", fmt="mp4")
        self.assertTrue(sel.startswith("bestvideo[ext=mp4][vcodec^=avc1]"))
        self.assertIn("[acodec^=mp4a]", sel.split("/")[0])
        self.assertTrue(core.format_selector("최고화질", fmt="webm").startswith(
            "bestvideo[ext=webm][vcodec^=vp9]"))
        self.assertIn("[acodec^=mp4a]", core.format_selector("최고화질", audio_only=True, fmt="m4a").split("/")[0])

    def test_cli_no_abbrev_duplicate_case_intermixed(self):
        import downloader
        ap = downloader._build_parser()
        with self.assertRaises(SystemExit):
            ap.parse_intermixed_args(["--qual", "720p"])
        with self.assertRaises(SystemExit):
            ap.parse_intermixed_args(["--quality", "720p", "--quality", "360p"])
        a = ap.parse_intermixed_args(["https://e.com/1", "--format", "MP4", "--quality", "720P", "https://e.com/2"])
        self.assertEqual((a.format, a.quality, len(a.urls)), ("mp4", "720p", 2))

    def test_delete_history(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            old = (core.APP_DIR, core.HISTORY_FILE)
            core.APP_DIR = Path(d); core.HISTORY_FILE = Path(d) / "history.json"
            try:
                core.add_history("고양이 영상", "https://e.com/cat", True)
                core.add_history("강아지 영상", "https://e.com/dog", True)
                self.assertEqual(core.delete_history("고양이"), 1)
                self.assertEqual(len(core.search_history("")), 1)
                self.assertEqual(core.delete_history(), 1)
                self.assertEqual(core.search_history(""), [])
            finally:
                core.APP_DIR, core.HISTORY_FILE = old

    def test_queue_clean_cache_repeat_fast(self):
        import time as _t
        items = [{"url": f"https://example.com/r60-{i}.mp4",
                  "settings": dict(core.DEFAULT_SETTINGS)} for i in range(2000)]
        core._clean_queue_items(items, 2000)
        start = _t.time(); out = core._clean_queue_items(items, 2000)
        self.assertEqual(len(out), 2000)
        self.assertLess(_t.time() - start, 0.5)


class TestRound61(unittest.TestCase):
    def test_reserved_multi_ext(self):
        for n in ("AUX.tar.mp4", "COM1.foo.mp4", "NUL.mp4.mp4", "CONIN$.tar.mp4"):
            self.assertTrue(core.safe_filename(n).startswith("_"), n)

    def test_loads_loose_utf16(self):
        import json as _j
        raw = _j.dumps({"proxy": "http://x", "quality": "720p"}).encode("utf-16")
        self.assertEqual(core._loads_loose(raw)["quality"], "720p")
        raw32 = _j.dumps({"a": 1}).encode("utf-32")
        self.assertEqual(core._loads_loose(raw32), {"a": 1})

    def test_decode_page_utf32(self):
        html = '<a href="https://e.com/v.mp4">x</a>'
        self.assertIn("v.mp4", core._decode_page(html.encode("utf-32"), ""))

    def test_error_path_too_long(self):
        self.assertEqual(core.error_category("[WinError 206] filename too long"), "path_too_long")
        self.assertIn("짧은 경로", core.translate_error("[WinError 206] x"))

    def test_cookie_expandvars_and_expiry(self):
        from unittest import mock as _m
        _p = _m.patch.dict(_os_env.environ, {"HOME": _os_env.environ.get("HOME") or _os_env.path.expanduser("~")})
        _p.start(); self.addCleanup(_p.stop)
        s = core.validate_settings({"cookie_file": "$HOME/cookies.txt"})
        self.assertNotIn("$HOME", s["cookie_file"])
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("# Netscape HTTP Cookie File\n" + "# comment\n" * 2500)
            f.write(".example.com\tTRUE\t/\tFALSE\t2999999999\tsid\tv\n")
            name = f.name
        self.assertEqual(core.validate_cookie_file(name), "")  # 2000줄 뒤 유효 쿠키
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(".example.com\tTRUE\t/\tFALSE\tinf\tsid\tv\n")
            name2 = f.name
        self.assertIn("만료", core.validate_cookie_file(name2))

    def test_retry_after_naive_utc(self):
        from datetime import datetime, timezone, timedelta
        from email.utils import format_datetime
        when = datetime.now(timezone.utc) + timedelta(seconds=120)
        v = format_datetime(when.replace(tzinfo=None), usegmt=False).replace("+0000", "-0000")
        got = core.parse_retry_after({"Retry-After": v})
        self.assertTrue(100 <= got <= 130, (v, got))

    def test_safe_media_name_budget(self):
        out = Path("/" + "a" * 220)
        name = core._safe_media_name("x" * 90 + ".mp4", out)
        self.assertLessEqual(len(str(out)) + 1 + len(name) + 5, 260)

    def test_gui_scroll_and_wrap_source(self):
        src = Path("gui.py").read_text(encoding="utf-8")
        self.assertIn("_text_with_scroll", src)
        self.assertIn("_layout_options", src)
        self.assertIn("_flow_options", src)  # 2.4: 옵션은 창 너비에 맞춰 흘려 놓는다


class TestRound62(unittest.TestCase):
    def test_fetch_metadata_requested_formats_size(self):
        import sys, types
        fake = types.ModuleType("yt_dlp")
        class YDL:
            def __init__(self, opts): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def extract_info(self, url, download=False):
                return {"title": "t", "duration": 10,
                        "requested_formats": [{"filesize": 100}, {"filesize_approx": 200}]}
        fake.YoutubeDL = YDL
        old = sys.modules.get("yt_dlp"); sys.modules["yt_dlp"] = fake
        try:
            meta, err = core.fetch_metadata("https://example.com/v", dict(core.DEFAULT_SETTINGS))
        finally:
            if old is None: del sys.modules["yt_dlp"]
            else: sys.modules["yt_dlp"] = old
        self.assertEqual(err, ""); self.assertEqual(meta["filesize_approx"], 300)

    def test_nat64_blocked(self):
        self.assertTrue(core.is_blocked_media_url("http://[64:ff9b::127.0.0.1]/v.mp4"))
        self.assertTrue(core.is_blocked_media_url("http://[64:ff9b::a9fe:a9fe]/v.mp4"))
        self.assertFalse(core.is_blocked_media_url("http://[64:ff9b::808:808]/v.mp4"))

    def test_direct_total_garbage_and_200_partial(self):
        class R:
            status = 200
            def __init__(self, h): self.headers = h
        with self.assertRaises(ValueError):
            core._direct_total(R({"Content-Length": "abc"}), 0)
        total, resume = core._direct_total(
            R({"Content-Length": "4000", "Content-Range": "bytes 0-3999/8000"}), 0)
        self.assertEqual((total, resume), (8000, 0))

    def test_cookie_ms_expiry_and_utf16_header(self):
        import tempfile, time as _t
        exp_ms = int((_t.time() + 86400) * 1000)
        with tempfile.TemporaryDirectory() as d:
            cf = Path(d) / "c.txt"
            cf.write_bytes(f".example.com\tTRUE\t/\tTRUE\t{exp_ms}\tsess\tSECRET\n".encode("utf-16"))
            self.assertEqual(core.validate_cookie_file(str(cf)), "")
            self.assertIn("sess=SECRET", core._cookie_header("https://example.com/", str(cf)))

    def test_settings_utf16_load(self):
        import tempfile, json as _json
        with tempfile.TemporaryDirectory() as d:
            old_dir, old_file = core.APP_DIR, core.SETTINGS_FILE
            core.APP_DIR = Path(d); core.SETTINGS_FILE = Path(d) / "settings.json"
            try:
                core.SETTINGS_FILE.write_bytes(_json.dumps(
                    {**core.DEFAULT_SETTINGS, "quality": "720p"}).encode("utf-16"))
                s, st = core.load_settings_with_status()
                self.assertEqual(st, "ok"); self.assertEqual(s["quality"], "720p")
            finally:
                core.APP_DIR, core.SETTINGS_FILE = old_dir, old_file

    def test_https_proxy_rejected(self):
        self.assertFalse(core._valid_proxy("https://127.0.0.1:8080"))
        self.assertTrue(core._valid_proxy("http://127.0.0.1:8080"))

    def test_gui_cancel_sync_source(self):
        src = Path("gui.py").read_text(encoding="utf-8")
        self.assertIn("def _sync_cancel_btn", src)
        self.assertIn("정보 확인 취소", src)
        self.assertIn("_show_delayed", src)



class TestRound62b(unittest.TestCase):
    def test_canonical_nondefault_port_scheme_aware(self):
        self.assertNotEqual(core.canonical_url_key("https://example.com:80/v"),
                            core.canonical_url_key("https://example.com/v"))
        self.assertEqual(core.canonical_url_key("https://example.com:443/v"),
                         core.canonical_url_key("https://example.com/v"))

    def test_user_direct_private_page_allowed_embedded_other_blocked(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        body = b"\x00\x00\x00\x18ftypmp42" + b"x" * 4000
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if self.path == "/page":
                    html = b'<video src="/v.mp4"></video><video src="http://127.0.0.1:9/evil.mp4"></video>'
                    self.send_response(200); self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(html))); self.end_headers(); self.wfile.write(html)
                else:
                    self.send_response(200); self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                s = dict(core.DEFAULT_SETTINGS); s["out_dir"] = d
                ok, msg = core.fallback_download(f"http://127.0.0.1:{srv.server_port}/page", s)
                self.assertTrue(ok, msg)
                self.assertTrue((Path(d) / "v.mp4").is_file())
        finally:
            srv.shutdown()

    def test_cli_partial_keeps_saved_queue(self):
        import os
        import downloader as cli
        with tempfile.TemporaryDirectory() as d:
            os.environ["VIDEO_DOWNLOADER_HOME"] = d
            try:
                # 앞선 테스트가 core.APP_DIR/QUEUE_FILE을 다른 임시 폴더로 바꿔 둔 채 끝나면
                # 저장이 실패해 실행 순서에 따라 이 테스트가 깨졌다: 이 테스트만의 폴더를 쓴다
                _saved_paths = (core.APP_DIR, core.QUEUE_FILE)
                core.APP_DIR = Path(d) / "app"; core.QUEUE_FILE = core.APP_DIR / "queue.json"
                self.addCleanup(lambda: (setattr(core, "APP_DIR", _saved_paths[0]),
                                         setattr(core, "QUEUE_FILE", _saved_paths[1])))
                core.save_queue_state([{"url": "https://example.com/v", "state": "pending"}], [])
                orig = cli.download_one
                cli.download_one = lambda *a, **k: core.DownloadResult(True, "일부", partial=True)
                try:
                    s = dict(core.DEFAULT_SETTINGS); s["out_dir"] = d
                    rc = cli._run_downloads(["https://example.com/v"], s, cooldown=core.HostCooldown())
                finally:
                    cli.download_one = orig
                self.assertEqual(rc, 1)
                self.assertEqual(len(core.load_queue_state()[0]), 1)  # 부분 완료는 대기열에 남음
            finally:
                os.environ.pop("VIDEO_DOWNLOADER_HOME", None)


class TestRound63(unittest.TestCase):
    def test_thumbnail_blocked_and_bad_input(self):
        self.assertIsNone(core.fetch_thumbnail_png("http://127.0.0.1/x.jpg"))
        self.assertIsNone(core.fetch_thumbnail_png("http://169.254.169.254/latest/meta-data"))
        self.assertIsNone(core.fetch_thumbnail_png(""))
        self.assertIsNone(core.fetch_thumbnail_png(None))
        self.assertIsNone(core.fetch_thumbnail_png("file:///etc/passwd"))

    def test_thumbnail_png_passthrough_and_html_rejected(self):
        # 로컬 서버는 SSRF 차단 대상이라 _urlopen을 모의해 서명/상한만 검증
        import io
        png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + (1).to_bytes(4, "big") + (1).to_bytes(4, "big") + b"x" * 100
        class R(io.BytesIO):
            headers = {}
            def geturl(self): return "https://cdn.example.com/t.png"
            def __enter__(self): return self
            def __exit__(self, *a): return False
        orig = core._urlopen
        orig_dns = core._host_resolves_private
        core._host_resolves_private = lambda u: False  # 테스트 환경 DNS가 비전역 대역을 반환
        try:
            core._urlopen = lambda req, timeout, proxy="", **kw: R(png)
            self.assertEqual(core.fetch_thumbnail_png("https://cdn.example.com/t.png"), png)
            core._urlopen = lambda req, timeout, proxy="", **kw: R(b"<html>error page padding....</html>")
            self.assertIsNone(core.fetch_thumbnail_png("https://cdn.example.com/t.jpg"))
            core._urlopen = lambda req, timeout, proxy="", **kw: R(b"\x89PNG\r\n\x1a\n" + b"x" * (2 * 1024 * 1024))
            self.assertIsNone(core.fetch_thumbnail_png("https://cdn.example.com/big.png"))
        finally:
            core._urlopen = orig
            core._host_resolves_private = orig_dns

    def test_gui_button_fold_and_thumb_source(self):
        src = Path("gui.py").read_text(encoding="utf-8")
        self.assertIn("_row2_wrapped", src)
        self.assertIn("_srow_wrapped", src)
        self.assertIn("fetch_thumbnail_png", src)
        self.assertIn("thumb_result", src)


class TestRound63A(unittest.TestCase):
    def test_host_trailing_dot_and_idna(self):
        self.assertEqual(len(core.split_urls(
            "https://youtube.com./watch?v=abc12345678 https://youtube.com/watch?v=abc12345678")), 1)
        self.assertEqual(core.host_of("https://youtube.com./watch?v=x"), "youtube.com")
        self.assertEqual(core.canonical_url_key("https://예시.한국/v"),
                         core.canonical_url_key("https://xn--vv4b11d.xn--3e0b707e/v"))

    def test_fake_youtube_embed_and_escapes(self):
        self.assertEqual(core.parse_page_media(
            '<a href="https://fakeyoutube.com/embed/abcdefghij">x</a>', "https://example.com/"), [])
        self.assertEqual(core.parse_page_media(
            r'{"url":"https:\u002f\u002fcdn.example.com\u002fv.mp4"}', "https://example.com/"),
            ["https://cdn.example.com/v.mp4"])
        self.assertEqual(core.parse_page_media(
            '<video src="https://cdn.example.com/v.mp4?a=1&#38;b=2">', "https://example.com/"),
            ["https://cdn.example.com/v.mp4?a=1&b=2"])

    def test_mp4_box_variants(self):
        for box in (b"free", b"styp", b"wide", b"mdat", b"skip"):
            with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
                f.write(b"\x00\x00\x00\x18" + box + b"x" * 100); name = f.name
            self.assertTrue(core.verify_media_file(name)[0], box)

    def test_cookie_far_future_and_empty_name(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "c.txt"
            f.write_text(".example.com\tTRUE\t/\tTRUE\t253402300799\tsid\tv\n", encoding="utf-8")
            self.assertEqual(core.validate_cookie_file(str(f)), "")
            f.write_text(".example.com\tTRUE\t/\tTRUE\t9999999999\t\tv\n", encoding="utf-8")
            self.assertNotEqual(core.validate_cookie_file(str(f)), "")

    def test_backtick_and_errno_and_charset(self):
        self.assertEqual(core.split_urls("`https://example.com/watch?v=abc`"),
                         ["https://example.com/watch?v=abc"])
        self.assertEqual(core.error_category("[Errno 30] Read-only file system"), "permission")
        self.assertIn("한글.mp4", core._decode_page(
            "한글.mp4".encode("euc-kr") + b"\xff\x81", "text/html; charset=euc-kr"))

    def test_clear_history_duplicate_rejected(self):
        import downloader as cli
        with self.assertRaises(SystemExit):
            cli._build_parser().parse_args(["--clear-history", "foo", "--clear-history"])


class TestRound64(unittest.TestCase):
    def test_idna_and_internal_host_blocked(self):
        self.assertTrue(core.is_blocked_media_url("http://ｍｅｔａｄａｔａ.google.internal/v.mp4"))
        self.assertTrue(core.is_blocked_media_url("http://①②⑦.0.0.1/v.mp4"))
        self.assertTrue(core.is_blocked_media_url("http://ｌｏｃａｌｈｏｓｔ/v.mp4"))
        self.assertTrue(core.is_blocked_media_url("http://nas.internal/v.mp4"))
        self.assertTrue(core.is_blocked_media_url("http://printer/v.mp4"))
        self.assertFalse(core.is_blocked_media_url("https://cdn.example.com/v.mp4"))

    def test_trusted_redirect_same_host_only(self):
        h = core._GuardedRedirect("127.0.0.1")
        req = core.urllib.request.Request("http://127.0.0.1/a.mp4")
        out = h.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1/b.mp4")
        self.assertIsNotNone(out)
        with self.assertRaises(ValueError):
            h.redirect_request(req, None, 302, "Found", {}, "http://10.0.0.1/b.mp4")

    def test_jwt_path_secret_masked(self):
        jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV"
        url = f"https://cdn.example.com/{jwt}/video.mp4"
        self.assertTrue(core._url_has_secret(url))
        self.assertNotIn(jwt, core.redact_url(url))
        self.assertNotIn(jwt, core.mask_secrets("오류 " + url))

    def test_duplicate_content_length_rejected(self):
        import email.message
        class R:
            status = 200
            def __init__(self):
                self.headers = email.message.Message()
                self.headers["Content-Length"] = "100"
                self.headers["Content-Length"] = "5012"
        with self.assertRaises(ValueError):
            core._direct_total(R(), 0)

    def test_double_gzip_decompress(self):
        import gzip
        raw = b"hello" * 100
        data = gzip.compress(gzip.compress(raw))
        self.assertEqual(core._decompress_bytes(data, "gzip, gzip", 100000), raw)

    def test_cookie_non_latin1_excluded(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "c.txt"
            f.write_text(".example.com\tTRUE\t/\tTRUE\t9999999999\tsess\t값abc\n", encoding="utf-8")
            self.assertEqual(core._cookie_header("https://example.com/v", str(f)), "")
            self.assertNotEqual(core.validate_cookie_file(str(f)), "")

    def test_thumbnail_dimension_bomb_rejected_before_decode(self):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + (20000).to_bytes(4, "big") + (20000).to_bytes(4, "big") + b"x" * 100
        self.assertEqual(core._image_size(png), (20000, 20000))
        import io
        class R(io.BytesIO):
            headers = {}
            def geturl(self): return "https://cdn.example.com/t.png"
            def __enter__(self): return self
            def __exit__(self, *a): return False
        orig, orig_dns = core._urlopen, core._host_resolves_private
        core._host_resolves_private = lambda u: False
        core._urlopen = lambda req, timeout, proxy="", **kw: R(png)
        try:
            self.assertIsNone(core.fetch_thumbnail_png("https://cdn.example.com/t.png"))
        finally:
            core._urlopen, core._host_resolves_private = orig, orig_dns

    def test_update_check_proxy_validation(self):
        cur, latest, need = core.check_ytdlp_update(proxy="::bad")
        self.assertIsNone(latest); self.assertFalse(need)

    def test_fallback_format_mismatch_partial(self):
        orig = core.fallback_download
        core.fallback_download = lambda *a, **kw: core.DownloadResult(True, "clip.mp4")
        try:
            msgs = []
            r = core._try_fallback("https://example.com/page", {"format": "webm"},
                                   msgs.append, None, None, 0, msgs.append, RuntimeError("no format"))
            self.assertTrue(r.ok); self.assertTrue(r.partial)
            self.assertIn("webm이 아니라 mp4", r.message)
            self.assertTrue(any("파일 종류" in m for m in msgs))
        finally:
            core.fallback_download = orig

    def _fake64(self, behavior):
        import sys, types
        calls = []
        fake = types.ModuleType("yt_dlp")
        class FakeYDL:
            def __init__(self, opts): self.opts = opts
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def extract_info(self, url, download=True):
                calls.append((dict(self.opts), url, download))
                return behavior(self.opts, url)
        fake.YoutubeDL = FakeYDL
        fake.version = types.SimpleNamespace(__version__="2026.01.01")
        old = sys.modules.get("yt_dlp")
        sys.modules["yt_dlp"] = fake
        self.addCleanup(lambda: sys.modules.__setitem__("yt_dlp", old) if old else sys.modules.pop("yt_dlp", None))
        return calls

    def _settings64(self, d, **kw):
        s = dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none")
        s.update(kw)
        return s

    def test_metadata_collector_error_and_cookie_retry(self):
        with tempfile.TemporaryDirectory() as d:
            def behavior(opts, url):
                if opts.get("cookiesfrombrowser"):
                    opts["logger"].error("ERROR: failed to load cookies")
                    return None
                return {"title": "제목", "duration": 10}
            calls = self._fake64(behavior)
            meta, err = core.fetch_metadata("https://e.com/v", self._settings64(d, cookies="chrome"))
            self.assertEqual(meta["title"], "제목"); self.assertEqual(len(calls), 2)
            self._fake64(lambda opts, url: (opts["logger"].error("ERROR: members only"), None)[1])
            meta, err = core.fetch_metadata("https://e.com/v", self._settings64(d, cookies="chrome"))
            self.assertIsNone(meta); self.assertIn("구독·멤버십", err)

    def test_metadata_format_relaxed_retry(self):
        with tempfile.TemporaryDirectory() as d:
            def behavior(opts, url):
                if opts.get("format") != "best":
                    opts["logger"].error("ERROR: requested format is not available")
                    return None
                return {"title": "제목만이라도", "duration": 5}
            calls = self._fake64(behavior)
            meta, err = core.fetch_metadata("https://e.com/v", self._settings64(d, format="webm"))
            self.assertEqual(meta["title"], "제목만이라도")
            self.assertEqual(calls[-1][0].get("format"), "best")

    def test_playlist_all_fail_geo_no_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            def behavior(opts, url):
                opts["logger"].error("ERROR: The uploader has not made this video available in your country")
                return {"title": "목록", "entries": [None]}
            self._fake64(behavior)
            orig = core.fallback_download
            called = []
            core.fallback_download = lambda *a, **k: called.append(1) or (False, "폴백")
            try:
                r = core.download_one("https://e.com/list", self._settings64(d, playlist=True))
            finally:
                core.fallback_download = orig
            self.assertFalse(r.ok); self.assertEqual(r.category, "geo")
            self.assertIn("지역", r.message); self.assertEqual(called, [])

    def test_subtitle_warning_not_partial(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "v.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
            def behavior(opts, url):
                opts["logger"].warning("WARNING: no subtitles available")
                return {"title": "제목", "requested_downloads": [{"filepath": str(f)}]}
            self._fake64(behavior)
            r = core.download_one("https://e.com/v", self._settings64(d, subtitles=True))
            self.assertTrue(r.ok); self.assertFalse(r.partial)
            self.assertIn("자막", r.message)

    def test_bot_no_cookie_retry_and_error_rules(self):
        self.assertEqual(core._next_cookie_attempt("chrome", "chrome",
                         "Sign in to confirm you're not a bot. Use --cookies"), "__stop__")
        self.assertEqual(core.error_category("blocked it in your country on copyright grounds"), "geo")
        self.assertEqual(core.error_category("This video is not available"), "gone")
        self.assertEqual(core.error_category("This live event will premiere in 2 days"), "live")
        self.assertEqual(core.error_category("HTTP Error 416: Range Not Satisfiable"), "http")

    def test_version_post_and_log_rotation_fallback(self):
        self.assertGreater(core._version_tuple("2026.01.01.post1"), core._version_tuple("2026.01.01"))
        self.assertLess(core._version_tuple("2026.01.01.dev0"), core._version_tuple("2026.01.01"))
        self.assertLess(core._version_tuple("2026.01.01rc1"), core._version_tuple("2026.01.01"))
        with tempfile.TemporaryDirectory() as d:
            old_dir, old_log = core.APP_DIR, core.LOG_FILE
            core.APP_DIR, core.LOG_FILE = Path(d), Path(d) / "downloader.log"
            try:
                core.LOG_FILE.write_bytes(b"x" * (1024 * 1024 + 10))
                (Path(d) / "downloader.log.1").mkdir()  # 회전 대상이 디렉터리
                core.log("새 로그")
                self.assertLess(core.LOG_FILE.stat().st_size, 1024)
                self.assertTrue(list(Path(d).glob("downloader.log.2*")))
            finally:
                core.APP_DIR, core.LOG_FILE = old_dir, old_log

    def test_quarantine_prune_and_lock_buckets(self):
        with tempfile.TemporaryDirectory() as d:
            old_dir = core.APP_DIR
            core.APP_DIR = Path(d)
            try:
                for i in range(8):
                    (Path(d) / f"settings.corrupt-2026010{i}-000000-000000.json").write_text("{}")
                bad = Path(d) / "settings.json"; bad.write_text("{bad")
                dest = core._quarantine(bad, "settings")
                self.assertTrue(dest.exists())
                self.assertLessEqual(len(list(Path(d).glob("settings.corrupt-*.json"))), 6)
            finally:
                core.APP_DIR = old_dir
        src = Path("core.py").read_text(encoding="utf-8")
        self.assertIn('hexdigest()[:8] + ".lock"', src)

    def test_cli_duplicate_counts_and_ctrlc_brokenpipe(self):
        import downloader as cli
        class Args: urls = ["그냥텍스트"]
        self.assertEqual(cli._collect_urls(Args()), [])
        self.assertEqual(cli._DUPLICATE_URL_COUNT, 0)
        Args.urls = ["https://a.com/1 https://a.com/1"]
        self.assertEqual(cli._collect_urls(Args()), ["https://a.com/1"])
        self.assertEqual(cli._DUPLICATE_URL_COUNT, 1)
        Args.urls = ["https://a.com/1", "https://a.com/1"]
        cli._collect_urls(Args())
        self.assertEqual(cli._DUPLICATE_URL_COUNT, 1)
        orig = cli._main_inner
        try:
            cli._main_inner = lambda argv=None: (_ for _ in ()).throw(KeyboardInterrupt())
            self.assertEqual(cli.main([]), 130)
            cli._main_inner = lambda argv=None: (_ for _ in ()).throw(BrokenPipeError())
            self.assertEqual(cli.main([]), 0)
        finally:
            cli._main_inner = orig
        orig_fetch = None
        import core as _core
        orig_fetch = _core.fetch_metadata
        _core.fetch_metadata = lambda url, settings: (_ for _ in ()).throw(KeyboardInterrupt())
        try:
            self.assertEqual(cli._run_simulate(["https://a.com/1"], dict(_core.DEFAULT_SETTINGS)), 130)
        finally:
            _core.fetch_metadata = orig_fetch

    def test_gui_shortcut_and_status_source(self):
        src = Path("gui.py").read_text(encoding="utf-8")
        self.assertIn("_in_dialog(modal_only=True)", src)
        self.assertIn("_apply_main_tab_order", src)
        self.assertIn("미리보기용 썸네일 이미지를 사이트에서 가져오는 요청", src)
        self.assertIn("저장 폴더를 열지 못했습니다", src)
        self.assertNotIn("str(msg)[:80]", src)


    def test_b_gui_findings_source(self):
        src = Path("gui.py").read_text(encoding="utf-8")
        for marker in ("img.height() > 200", 'tk.call("grab", "current")', ".popdown",
                       "keep_index=_sel_index", "_attach_context_menus", "<Control-L>",
                       "<Control-BackSpace>", "window_width", "_mouse_edit",
                       'q.bind("<Down>"', 'highlightcolor=FOCUS'):
            self.assertIn(marker, src, marker)

    def test_window_size_settings(self):
        s = core.validate_settings({"window_width": 900, "window_height": "500"})
        self.assertEqual((s["window_width"], s["window_height"]), (900, 500))
        s = core.validate_settings({"window_width": -1, "window_height": 999999})
        self.assertEqual((s["window_width"], s["window_height"]), (0, 10000))

    def test_hook_progress_unknown_total_and_clamp(self):
        import gui, queue, threading, types
        fake = types.SimpleNamespace(cancel=threading.Event(), events=queue.Queue(),
                                     _last_progress=0.0, _session_done=0, _session_total=1)
        gui.App._hook(fake, {"status": "downloading", "downloaded_bytes": 5 * 1024 * 1024,
                             "total_bytes": None, "speed": 1024, "eta": 10})
        kind, pct, msg = fake.events.get_nowait()
        self.assertEqual(pct, 0); self.assertIn("받음", msg); self.assertIn("/s", msg)
        fake._last_progress = 0.0
        gui.App._hook(fake, {"status": "downloading", "downloaded_bytes": 150,
                             "total_bytes": 100, "speed": None, "eta": None})
        kind, pct, msg = fake.events.get_nowait()
        self.assertEqual(pct, 100); self.assertIn("100%", msg); self.assertNotIn("·  ·", msg)
        gui.App._hook(fake, {"status": "finished"})
        self.assertIn("한 파일 완료", fake.events.get_nowait()[2])


    def test_generic_duplicate_and_sidecar_note(self):
        # 65회차: 같은 미디어 중복 건너뛰기 + 자막/썸네일 없음 안내
        with tempfile.TemporaryDirectory() as d:
            opts = core.build_opts(self._settings64(d), cookies_override=None)
            mf = opts["match_filter"]
            self.assertIsNone(mf({"url": "https://e.com/v.mp4"}))
            self.assertIsNotNone(mf({"url": "https://e.com/v.mp4"}))
            self.assertIsNone(mf({"url": "https://e.com/other.mp4"}))
            self.assertIsNone(mf({"url": ""}, incomplete=True))
            opts_pl = core.build_opts(self._settings64(d, playlist=True), cookies_override=None)
            # 66회차: 재생목록 모드에서도 직접 미디어 중복은 건너뛴다
            mf_pl = opts_pl["match_filter"]
            self.assertIsNone(mf_pl({"url": "https://e.com/v.mp4"}))
            self.assertIsNotNone(mf_pl({"url": "https://e.com/v.mp4"}))
            # 실제 재생목록의 같은 영상 페이지 중복은 의도일 수 있어 유지
            self.assertIsNone(mf_pl({"url": "https://youtube.com/watch?v=abc"}))
            self.assertIsNone(mf_pl({"url": "https://youtube.com/watch?v=abc"}))
            f = Path(d) / "v.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
            info = {"title": "dup", "entries": [
                {"id": "p-1", "url": "https://e.com/v.mp4",
                 "requested_downloads": [{"filepath": str(f)}]},
                {"id": "p-2", "url": "https://e.com/v.mp4"}]}
            self.assertEqual(core._verify_result_files(info), "")
            self._fake64(lambda opts, url: {"title": "제목", "subtitles": {},
                "requested_downloads": [{"filepath": str(f)}]})
            ok, msg = core.download_one("https://e.com/v",
                                        self._settings64(d, subtitles=True, thumbnail=True))
            self.assertTrue(ok)
            self.assertIn("자막·썸네일 정보가 없어", msg)


    def test_round65_review_a(self):
        # 정보 타입 가드/제너레이터 entries/자기참조
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "v.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
            leaf = {"url": "https://e.com/v.mp4", "requested_downloads": [{"filepath": str(f)}]}
            self.assertEqual(core._verify_result_files({"entries": iter([leaf])}), "")
            with self.assertRaises(RuntimeError):
                core._verify_result_files(["not", "dict"])
            self.assertEqual(core._verify_result_files(
                {"requested_downloads": 123, "filepath": str(f)}), "")
            cyc = {"entries": []}; cyc["entries"].append(cyc)
            with self.assertRaises(RuntimeError):
                core._verify_result_files(cyc)
            # 폴백 중복 정규화 (호스트 대소문자/기본 포트/%76)
            html = ('<video src="https://EXAMPLE.com:443/v.mp4"></video>'
                    '<video src="https://example.com/%76.mp4"></video>'
                    '<video src="https://example.com/v.mp4?a=1"></video>')
            self.assertEqual(len(core.parse_page_media(html, "https://example.com/")), 2)
            # 같은 이름 건너뛰기 -> 새 이름 재시도
            calls = []
            def behavior(opts, url):
                calls.append(opts)
                if len(calls) == 1:
                    opts["logger"].debug("[download] v.mp4 has already been downloaded")
                return {"title": "제목", "requested_downloads": [{"filepath": str(f)}]}
            self._fake64(behavior)
            r = core.download_one("https://e.com/v", self._settings64(d))
            self.assertTrue(r.ok); self.assertEqual(len(calls), 2)
            self.assertIn("다시 받음", calls[1]["outtmpl"])
            self.assertIn("새 이름으로 저장", r.message)
            # 자막 오류 -> sidecar 끄고 재시도
            calls2 = []
            def behavior2(opts, url):
                calls2.append(opts)
                if opts.get("writesubtitles"):
                    raise Exception("Unable to download subtitles: HTTP Error 404")
                return {"title": "제목", "requested_downloads": [{"filepath": str(f)}]}
            self._fake64(behavior2)
            r = core.download_one("https://e.com/v", self._settings64(d, subtitles=True))
            self.assertTrue(r.ok); self.assertEqual(len(calls2), 2)
            self.assertIn("영상만 저장", r.message)


    def test_round66_sidecar_orphan_and_window(self):
        # sidecar 고아: 영상 실패 시 이번 실행이 쓴 자막/썸네일만 정리
        import types
        with tempfile.TemporaryDirectory() as d:
            keep = Path(d) / "옛파일.ko.srt"; keep.write_text("old")
            def behavior_fail(opts, url):
                for name in ("제목 [id].ko.srt", "제목 [id].jpg"):
                    (Path(d) / name).write_bytes(b"x")
                opts["logger"].debug(f"[info] Writing video subtitles to: {d}/제목 [id].ko.srt")
                opts["logger"].debug(f"[info] Writing video thumbnail 0 to: {d}/제목 [id].jpg")
                raise Exception("HTTP Error 403: Forbidden")
            fake = types.SimpleNamespace(YoutubeDL=type("Y", (), {
                "__init__": lambda s, o: setattr(s, "opts", o),
                "__enter__": lambda s: s, "__exit__": lambda s, *a: False,
                "extract_info": lambda s, u, download=True: behavior_fail(s.opts, u)}))
            with self.assertRaises(Exception):
                core._attempt_ytdlp(fake, "https://e.com/v",
                                    self._settings64(d, subtitles=True, thumbnail=True), None, None)
            self.assertEqual(sorted(f.name for f in Path(d).iterdir()), ["옛파일.ko.srt"])
            # 재생목록 부분 실패: 성공 항목 sidecar는 남고 실패 항목만 정리
            media = Path(d) / "001 - 성공 [a].mp4"
            media.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
            def behavior_partial(opts, url):
                for name in ("001 - 성공 [a].ko.srt", "002 - 실패 [b].ko.srt", "002 - 실패 [b].jpg"):
                    (Path(d) / name).write_bytes(b"x")
                    kind = "subtitles" if name.endswith(".srt") else "thumbnail 0"
                    opts["logger"].debug(f"[info] Writing video {kind} to: {d}/{name}")
                return {"title": "목록", "entries": [
                    {"url": "https://e.com/a.mp4",
                     "requested_downloads": [{"filepath": str(media)}]},
                    {"url": "https://e.com/b.mp4"}]}
            fake2 = types.SimpleNamespace(YoutubeDL=type("Y", (), {
                "__init__": lambda s, o: setattr(s, "opts", o),
                "__enter__": lambda s: s, "__exit__": lambda s, *a: False,
                "extract_info": lambda s, u, download=True: behavior_partial(s.opts, u)}))
            title, rate, retry, partial = core._attempt_ytdlp(
                fake2, "https://e.com/list",
                self._settings64(d, playlist=True, subtitles=True, thumbnail=True), None, None)
            self.assertTrue(partial)
            names = sorted(f.name for f in Path(d).iterdir())
            self.assertIn("001 - 성공 [a].ko.srt", names)
            self.assertNotIn("002 - 실패 [b].ko.srt", names)
            self.assertNotIn("002 - 실패 [b].jpg", names)
        # 창 위치/최대화 설정 검증 (음수 좌표 허용, 이상값은 None)
        s = core.validate_settings({"window_x": -1200, "window_y": "80", "window_maximized": True})
        self.assertEqual((s["window_x"], s["window_y"], s["window_maximized"]), (-1200, 80, True))
        s = core.validate_settings({"window_x": 999999, "window_y": "abc", "window_maximized": "yes"})
        self.assertEqual((s["window_x"], s["window_y"], s["window_maximized"]), (None, None, False))
        s = core.validate_settings({})
        self.assertEqual((s["window_x"], s["window_y"]), (None, None))
        # A갈래: 중복 키 변형 통일 (percent/www/utm), 비밀번호 구분.
        # 스킴 구분은 48회차 결정 유지, 같은 페이지 미디어 중복에서만 통일.
        self.assertEqual(core.canonical_url_key("https://www.e.com/%76.mp4?utm_source=a"),
                         core.canonical_url_key("https://e.com/v.mp4"))
        self.assertNotEqual(core.canonical_url_key("https://user:pass1@e.com/v.mp4"),
                            core.canonical_url_key("https://user:pass2@e.com/v.mp4"))
        html = ('<video src="https://www.e.com/v.mp4?utm_source=a"></video>'
                '<video src="http://e.com/%76.mp4"></video>'
                '<video src="https://e.com/v.mp4?token=BBB"></video>')
        self.assertEqual(len(core.parse_page_media(html, "https://e.com/")), 2)
        # 모르는 확장자 HTML 오류 페이지 거부, 실제 컨테이너 통과
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "download"; p.write_bytes(b"<html>login error</html>" + b"x" * 30)
            self.assertFalse(core.verify_media_file(p)[0])
            p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 30)
            self.assertTrue(core.verify_media_file(p)[0])
            # 중첩 제너레이터 entries 검증
            f = Path(d) / "v.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 10)
            leaf = {"url": "https://e.com/v.mp4", "requested_downloads": [{"filepath": str(f)}]}
            self.assertEqual(core._verify_result_files(
                {"entries": [{"entries": iter([leaf])}]}), "")
            # 재생목록 같은 페이지 반복 실패는 숨기지 않음
            info = {"entries": [
                {"url": "https://youtube.com/watch?v=abc",
                 "requested_downloads": [{"filepath": str(f)}]},
                {"url": "https://youtube.com/watch?v=abc"}]}
            self.assertIn("1개 실패", core._verify_result_files(info))
            # 메타 FIFO/거대 파일은 읽지 않음
            part = Path(d) / "x.mp4.part"; part.write_bytes(b"x")
            meta = Path(d) / "x.mp4.part.meta"; meta.write_bytes(b" " * (65 * 1024))
            self.assertIsNone(core._read_part_meta(part))
        # 대기열 settings 복사
        q = core.DownloadQueue(); shared = {"proxy": "http://p:1"}
        q.put("https://e.com/1", shared, None); shared["proxy"] = ""
        self.assertEqual(q._items[0]["settings"]["proxy"], "http://p:1")
        import gui
        # 화면 밖 위치는 최소 80px 보이게 끌어옴, 보조 모니터 음수 좌표는 유지
        self.assertEqual(gui._clamp_window_pos(5000, -50, 700, 720, 0, 0, 1920, 1080), (1840, 0))
        self.assertEqual(gui._clamp_window_pos(-1500, 100, 700, 720, -1920, 0, 3840, 1080), (-1500, 100))
        src = Path("gui.py").read_text(encoding="utf-8")
        for marker in ("window_maximized", "_clamp_window_pos", "_is_maximized", "winfo_vrootx",
                       "_thumb_url_matches", "실행 로그", "지울 기록이 없습니다",
                       "_sync_title"):
            self.assertIn(marker, src, marker)

    def test_round65_gui_source(self):
        src = Path("gui.py").read_text(encoding="utf-8")
        for marker in ("widget.nearest(e.y)", "_saved_window", "_set_url",
                       "<Shift-F10>", 'bind_class("TCheckbutton", "<Return>"',
                       "_thumb_for_url", "Pillow(HPND"):
            self.assertIn(marker, src, marker)

    def test_round67_adversarial(self):
        # origin 신뢰: 같은 호스트 다른 포트는 신뢰하지 않음
        self.assertTrue(core._trusted_origin("http://127.0.0.1:8080/v.mp4", core._origin_of("http://127.0.0.1:8080/page")))
        self.assertFalse(core._trusted_origin("http://127.0.0.1:2375/v.mp4", core._origin_of("http://127.0.0.1:8080/page")))
        media = core.parse_page_media('<a href="http://127.0.0.1:2375/a.mp4">x</a><a href="http://127.0.0.1:8080/b.mp4">y</a>',
                                      "http://127.0.0.1:8080/page", allow_host=core._origin_of("http://127.0.0.1:8080/page"))
        self.assertEqual(media, ["http://127.0.0.1:8080/b.mp4"])
        # split_urls 한글 경로/&amp;/제로폭
        self.assertEqual(core.split_urls("https://example.com/경로"), ["https://example.com/경로"])
        self.assertIn("t=10", core.split_urls("https://e.com/watch?v=abc&amp;t=10")[0])
        self.assertEqual(core.split_urls("https://exa\u200bmple.com/v.mp4"), ["https://example.com/v.mp4"])
        # 미디어 추출 쿼리 속 URL/\\u0026
        got = core.parse_page_media('x https://cdn.example.com/v.mp4?redirect=http://tracker.example/ y', "https://e.com/")
        self.assertTrue(got and got[0].startswith("https://cdn.example.com/v.mp4"))
        got2 = list(core._media_candidates('{"u":"https://cdn.example.com/v.mp4?token=abc\\u0026exp=123"}'))
        self.assertTrue(got2 and "\\u0026" not in got2[0] and "exp=123" in got2[0], got2)
        # 서명 파라미터 비밀 판정
        self.assertTrue(core._url_has_secret("https://cdn.example.com/v.mp4?e=1893456000&h=abcd1234ef"))
        self.assertTrue(core._url_has_secret("https://cdn.example.com/v.mp4?hash=abc&expires=123"))
        # 쿠키 localhost/깨진 이름/inf
        with tempfile.TemporaryDirectory() as d:
            cf = Path(d)/"c.txt"
            cf.write_text("# Netscape HTTP Cookie File\nlocalhost\tFALSE\t/\tFALSE\t0\tsid\tabc\n")
            self.assertEqual(core.validate_cookie_file(cf), "")
            self.assertIn("sid=abc", core._cookie_header("http://localhost:8080/", str(cf)))
            cf.write_text("# Netscape HTTP Cookie File\nexample.com\tFALSE\t/\tFALSE\tinf\tsid\tabc\n")
            self.assertNotEqual(core.validate_cookie_file(cf), "")
            cf.write_text("# Netscape HTTP Cookie File\nexample.com\tFALSE\t/\tFALSE\t0\tbad name;evil\tabc\n")
            self.assertNotEqual(core.validate_cookie_file(cf), "")
        # 복원 미리보기 audio 정규화 + http만
        with tempfile.TemporaryDirectory() as d:
            bp = Path(d)/"b.json"
            bp.write_text(__import__("json").dumps({"format": "mkv", "audio_only": True, "proxy": "https://127.0.0.1:8080"}))
            new, diff = core.preview_restore_settings(bp, current=core.validate_settings({}))
            self.assertEqual(new["format"], "mp3")
            self.assertTrue(any("http만 지원" in x for x in diff), diff)
        src = Path("gui.py").read_text(encoding="utf-8")
        for marker in ("_layout_hist", "수동 붙여넣기는 사용자 입력", "_clip_pending_since",
                       "검색 Enter가 주소를 교체하지 않게", "주소 복사"):
            self.assertIn(marker, src, marker)
        csrc = Path("core.py").read_text(encoding="utf-8")
        self.assertIn("hexdigest()[:8]", csrc)
        self.assertNotIn("overwrites=True", csrc)


    def test_round68_trickle_and_fallback_cookie(self):
        # trickle: 구간 평균 속도가 하한 미만이면 중단하고 .part는 남긴다
        class Trickle:
            def read1(self, n): return b"x"
            def read(self, n): return b"x"
        clock = [0.0]
        def fake_clock():
            clock[0] += 10.0; return clock[0]
        with tempfile.TemporaryDirectory() as d:
            part = Path(d) / "v.mp4.part"
            with self.assertRaises(ValueError) as cm:
                core._stream_direct(Trickle(), part, 0, Path(d), None, total=10**9, _clock=fake_clock)
            self.assertIn("너무 느려", str(cm.exception))
            self.assertTrue(part.exists() and part.stat().st_size > 0)  # 재개용 보존
        # 빠른 스트림은 중단되지 않는다
        class Fast:
            def __init__(self): self.n = 0
            def read1(self, n):
                self.n += 1
                return b"x" * 65536 if self.n <= 20 else b""
            def read(self, n): return self.read1(n)
        clock2 = [0.0]
        def fake_clock2():
            clock2[0] += 10.0; return clock2[0]
        with tempfile.TemporaryDirectory() as d:
            part = Path(d) / "v.mp4.part"
            self.assertEqual(core._stream_direct(Fast(), part, 0, Path(d), None,
                                                 total=65536 * 20, _clock=fake_clock2), 65536 * 20)
        # 폴백 브라우저 쿠키: 도메인/경로/secure/만료/공개접미사 규칙 적용
        import sys, types
        class C:
            def __init__(self, **kw): self.__dict__.update(kw)
        jar = [C(domain=".example.com", domain_initial_dot=True, name="sid", value="abc",
                 path="/", secure=True, expires=None),
               C(domain="example.com", domain_initial_dot=False, name="hostonly", value="h",
                 path="/watch", secure=False, expires=None),
               C(domain=".other.com", domain_initial_dot=True, name="leak", value="x",
                 path="/", secure=False, expires=None),
               C(domain=".example.com", domain_initial_dot=True, name="old", value="x",
                 path="/", secure=False, expires=1000),
               C(domain=".co.kr", domain_initial_dot=True, name="pub", value="x",
                 path="/", secure=False, expires=None)]
        fake = types.ModuleType("yt_dlp"); fake_cookies = types.ModuleType("yt_dlp.cookies")
        fake_cookies.extract_cookies_from_browser = lambda b, p_, log: jar
        fake.cookies = fake_cookies
        old = sys.modules.get("yt_dlp"); old_c = sys.modules.get("yt_dlp.cookies")
        sys.modules["yt_dlp"] = fake; sys.modules["yt_dlp.cookies"] = fake_cookies
        core._browser_cookie_cache = {}
        try:
            self.assertEqual(core._browser_cookie_header("https://example.com/watch/1", "chrome"),
                             "hostonly=h; sid=abc")
            self.assertEqual(core._browser_cookie_header("http://www.example.com/other", "chrome"), "")
            self.assertEqual(core._fallback_cookie_header(
                "https://example.com/watch", {"cookies": "chrome", "cookie_file": ""}),
                "hostonly=h; sid=abc")
            # 쿠키 파일을 지정했으면 브라우저 쿠키로 바꾸지 않는다
            self.assertEqual(core._fallback_cookie_header(
                "https://example.com/watch", {"cookies": "chrome", "cookie_file": "/nonexistent/c.txt"}), "")
        finally:
            if old: sys.modules["yt_dlp"] = old
            else: sys.modules.pop("yt_dlp", None)
            if old_c: sys.modules["yt_dlp.cookies"] = old_c
            else: sys.modules.pop("yt_dlp.cookies", None)
            core._browser_cookie_cache = {}
        # 리다이렉트 쿠키 재계산: 경로 변경 시 경로 스코프 쿠키 제거, 호스트 변경 시 새 호스트 쿠키
        import urllib.request
        _orig_priv = core._host_resolves_private
        core._host_resolves_private = lambda u: False  # 테스트 환경 DNS 무관하게
        self.addCleanup(lambda: setattr(core, "_host_resolves_private", _orig_priv))
        handler = core._GuardedRedirect(cookie_provider=lambda u: "a=1" if "/watch" in u else "")
        req = urllib.request.Request("https://example.com/watch/1", headers={"Cookie": "a=1"})
        new_req = handler.redirect_request(req, None, 302, "Found", {}, "https://example.com/other")
        self.assertIsNone(new_req.get_header("Cookie"))
        req2 = urllib.request.Request("https://example.com/other")
        new_req2 = handler.redirect_request(req2, None, 302, "Found", {}, "https://cdn.example.com/watch/1")
        self.assertEqual(new_req2.get_header("Cookie"), "a=1")
        src = Path("gui.py").read_text(encoding="utf-8")
        for marker in ("_sync_title", "_set_preview_guard", "정보 확인 중…", "쉬는 중…"):
            self.assertIn(marker, src, marker)



    def test_round68_adversarial_a(self):
        # 쿨다운 시계 역행: remain이 부풀지 않음
        import time as _t
        from datetime import datetime, timedelta
        saved = (datetime.now().astimezone() + timedelta(minutes=59)).isoformat()
        out = core._cooldown_remaining(
            {"example.com": {"remain": 60, "level": 1, "until": _t.time() + 3540 + 60}}, saved)
        self.assertEqual(out["example.com"]["remain"], 60)
        # charset 따옴표
        data = "https://cdn.example.com/v.mp4".encode("utf-16-le")
        self.assertIn("v.mp4", core._decode_page(data, 'text/html; charset="utf-16"'))
        # 쿠키 마이크로초 만료: 검증과 헤더 판정 일치
        with tempfile.TemporaryDirectory() as d:
            cf = Path(d) / "c.txt"
            exp_us = int((_t.time() - 3600) * 1_000_000)
            cf.write_text(f"# Netscape HTTP Cookie File\nexample.com\tFALSE\t/\tFALSE\t{exp_us}\tsess\tabc\n")
            self.assertNotEqual(core.validate_cookie_file(cf), "")
            self.assertEqual(core._cookie_header("https://example.com/", str(cf)), "")
            # 비UTF-8 값은 손실 전송하지 않음
            exp = int(_t.time()) + 86400
            cf.write_bytes(b"# Netscape HTTP Cookie File\nexample.com\tFALSE\t/\tFALSE\t"
                           + str(exp).encode() + b"\tsess\tcaf\xe9x\n")
            self.assertEqual(core._cookie_header("https://example.com/", str(cf)), "")
        # 로거 거대 메시지 절단 검사 (429 꼬리 패턴 유지)
        col = core._CollectLogger()
        col.warning("x" * 20000 + " HTTP Error 429: Too Many Requests")
        self.assertTrue(col.rate_messages)
        col.debug("Destination: " + "a" * 5000)
        self.assertFalse(col.media_files)
        # finalize unlink 실패 시 메타 보존
        with tempfile.TemporaryDirectory() as d:
            part = Path(d) / "v.mp4.part"; part.write_bytes(b"x" * 100)
            meta = Path(d) / "v.mp4.part.meta"; meta.write_text("{}")
            dest = Path(d) / "v.mp4"
            orig_unlink = Path.unlink
            def flaky(self, missing_ok=False):
                if self == part:
                    raise PermissionError("locked")
                return orig_unlink(self, missing_ok=missing_ok)
            Path.unlink = flaky
            try:
                core._finalize_part(part, dest)
            finally:
                Path.unlink = orig_unlink
            self.assertTrue(dest.exists() and part.exists() and meta.exists())
        # Set-Cookie jar: 리다이렉트 응답 쿠키를 다음 요청에 전송, 경로 범위 준수
        import urllib.request
        from email.message import Message
        _orig_priv = core._host_resolves_private
        core._host_resolves_private = lambda u: False
        self.addCleanup(lambda: setattr(core, "_host_resolves_private", _orig_priv))
        handler = core._GuardedRedirect(cookie_provider=lambda u: "")
        headers = Message(); headers["Set-Cookie"] = "sid=xyz; Path=/need"
        req = urllib.request.Request("https://example.com/start.mp4")
        new_req = handler.redirect_request(req, None, 302, "Found", headers,
                                           "https://example.com/need/final.mp4")
        self.assertEqual(new_req.get_header("Cookie"), "sid=xyz")
        req2 = urllib.request.Request("https://example.com/need/final.mp4")
        new_req2 = handler.redirect_request(req2, None, 302, "Found", Message(),
                                            "https://example.com/other/final.mp4")
        self.assertIsNone(new_req2.get_header("Cookie"))
        csrc = Path("core.py").read_text(encoding="utf-8")
        for marker in ("_store_set_cookies", "서버 응답이 너무 느려", "_browser_cookie_header",
                       "브라우저 로그인 정보를 페이지 직접 탐색에 적용하지 못했습니다"):
            self.assertIn(marker, csrc, marker)

    def test_round68_scheduled_findings(self):
        """68회차 예약 점검 14건: 구간 초과/검증자 소실/잘못된 구간/압축 절단/선언 크기/GUI 가드."""
        import gzip as _gz, socket, threading, zlib as _zl
        # A3: strict 해제 절단/cap 초과 오류, 비strict 페이지 절단 허용
        blob = _gz.compress(_gz.compress(b"A" * 300))
        with self.assertRaises(ValueError):
            core._decompress_bytes(blob[:len(blob) * 3 // 5], "gzip, gzip", 10**6, strict=True)
        self.assertEqual(core._decompress_bytes(blob, "gzip, gzip", 10**6, strict=True), b"A" * 300)
        with self.assertRaises(ValueError):
            core._decompress_bytes(blob, "gzip, gzip", 100, strict=True)
        # A4: 증분 리더 이중 gzip 절단 오류 + 취소
        import io as _io
        rdr = core._EncodedReader(_io.BytesIO(blob[:len(blob) * 3 // 5]), ["gzip", "gzip"])
        with self.assertRaises(ValueError):
            while rdr.read(1000):
                pass
        rdr = core._EncodedReader(_io.BytesIO(_gz.compress(b"B" * 100)), ["gzip"],
                                  cancel_flag=lambda: True)
        with self.assertRaises(core.Cancelled):
            rdr.read(1000)
        # A7: 선언 크기만 크면 _DeclaredTooBig, 실제 여유 부족이면 일반 disk 오류
        orig_free = core.free_space
        try:
            core.free_space = lambda p: 200 * 1024 * 1024
            with self.assertRaises(core._DeclaredTooBig):
                core._check_direct_disk(Path("."), 10**12, 0)
            core.free_space = lambda p: 1024
            with self.assertRaises(ValueError) as cm:
                core._check_direct_disk(Path("."), 10**12, 0)
            self.assertNotIsInstance(cm.exception, core._DeclaredTooBig)
        finally:
            core.free_space = orig_free
        # A1/A2/A6: 원시 소켓 서버
        BODY = b"\x00\x00\x00\x18ftypisom" + bytes(range(256)) * 2  # 524바이트
        mode = {"kind": "seg_overflow"}
        def handle(conn):
            try:
                req = b""
                while b"\r\n\r\n" not in req:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    req += chunk
                rng = None
                for line in req.decode("latin1").split("\r\n"):
                    if line.lower().startswith("range:"):
                        rng = int(line.split("=")[1].split("-")[0])
                kind = mode["kind"]
                if kind == "seg_overflow":
                    if rng is None:
                        payload = BODY[:100] + b"G" * 100
                        head = ("HTTP/1.1 206 Partial\r\nContent-Type: video/mp4\r\n"
                                f"Content-Range: bytes 0-99/{len(BODY)}\r\n"
                                "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                        conn.sendall(head.encode() + f"{len(payload):x}\r\n".encode()
                                     + payload + b"\r\n0\r\n\r\n")
                    else:
                        data = BODY[rng:]
                        head = ("HTTP/1.1 206 Partial\r\nContent-Type: video/mp4\r\n"
                                f"Content-Range: bytes {rng}-{len(BODY)-1}/{len(BODY)}\r\n"
                                f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n")
                        conn.sendall(head.encode() + data)
                elif kind == "validator_lost":
                    if rng:
                        data = b"Z" * (len(BODY) - rng)
                        head = ("HTTP/1.1 206 Partial\r\nContent-Type: video/mp4\r\n"
                                f"Content-Range: bytes {rng}-{len(BODY)-1}/{len(BODY)}\r\n"
                                f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n")
                        conn.sendall(head.encode() + data)
                    else:
                        head = ("HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\n"
                                f"Content-Length: {len(BODY)}\r\nETag: \"A\"\r\n"
                                "Connection: close\r\n\r\n")
                        conn.sendall(head.encode() + BODY)
                elif kind == "wrong_segment":
                    if rng:
                        data = BODY[:100]
                        head = ("HTTP/1.1 206 Partial\r\nContent-Type: video/mp4\r\n"
                                f"Content-Range: bytes 0-99/{len(BODY)}\r\n"
                                f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n")
                        conn.sendall(head.encode() + data)
                    else:
                        head = ("HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\n"
                                f"Content-Length: {len(BODY)}\r\nConnection: close\r\n\r\n")
                        conn.sendall(head.encode() + BODY)
            except Exception:
                pass
            finally:
                conn.close()
        srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0)); srv.listen(16); port = srv.getsockname()[1]
        def serve():
            while True:
                try:
                    conn, _ = srv.accept()
                except Exception:
                    return
                threading.Thread(target=handle, args=(conn,), daemon=True).start()
        threading.Thread(target=serve, daemon=True).start()
        orig_block, orig_dns = core.is_blocked_media_url, core._host_resolves_private
        core.is_blocked_media_url = lambda u: False
        core._host_resolves_private = lambda u: False
        core.free_space = lambda p: 10 * 1024**3
        try:
            with tempfile.TemporaryDirectory() as d:
                out = Path(d)
                # A1: 구간 초과 쓰레기가 이어붙지 않고 완성본이 원본과 동일
                name = core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
                self.assertEqual((out / name).read_bytes(), BODY)
            with tempfile.TemporaryDirectory() as d:
                out = Path(d)
                mode["kind"] = "validator_lost"
                (out / "v.mp4.part").write_bytes(BODY[:100])
                import hashlib as _hl, json as _js
                (out / "v.mp4.part.meta").write_text(_js.dumps(
                    {"url_hash": _hl.sha256(f"http://127.0.0.1:{port}/v.mp4".encode()).hexdigest(),
                     "total": len(BODY), "etag": '"A"', "last_modified": None}), encoding="utf-8")
                # A2: 검증자 없는 뒷부분을 이어붙이지 않고 처음부터 받아 원본 완성
                name = core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
                self.assertEqual((out / name).read_bytes(), BODY)
            with tempfile.TemporaryDirectory() as d:
                out = Path(d)
                mode["kind"] = "wrong_segment"
                (out / "v.mp4.part").write_bytes(BODY[:100])
                # A6: 잘못된 구간이면 part 폐기 후 같은 호출에서 처음부터 성공
                name = core._download_direct(f"http://127.0.0.1:{port}/v.mp4", "r", out, 1, None, None)
                self.assertEqual((out / name).read_bytes(), BODY)
        finally:
            core.is_blocked_media_url, core._host_resolves_private = orig_block, orig_dns
            core.free_space = orig_free
            srv.close()
        gsrc = Path("gui.py").read_text(encoding="utf-8")
        for marker in ("_cb_subs", "_preview_url", "주소가 바뀌어 정보 확인을 취소합니다",
                       "정보 확인과 다운로드 동시 실행 방지", "60초 안에 조건이 풀리고"):
            self.assertIn(marker, gsrc, marker)




class TestRound69A(unittest.TestCase):
    """69회차 A갈래: 라이브/충돌/HLS조각/재생목록/자막/오표기/프록시 등"""
    MP4 = b"\x00\x00\x00\x18ftypmp42" + b"A" * 200
    WEBM = b"\x1aE\xdf\xa3\x42\x82\x84webm" + b"B" * 200

    def _settings(self, d, **kw):
        s = dict(core.DEFAULT_SETTINGS, out_dir=d, cookies="none")
        s.update(kw)
        return s

    def _fake(self, behavior):
        import types
        calls = []
        class FakeYDL:
            def __init__(self, opts): self.opts = opts
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def extract_info(self, url, download=True):
                calls.append(dict(self.opts))
                return behavior(self.opts, url, len(calls))
        return types.SimpleNamespace(YoutubeDL=FakeYDL), calls

    def _server(self, routes):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading
        seen = []
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                body, ctype = routes.get(self.path, (b"nope", "text/plain"))
                code = 200 if self.path in routes else 404
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
            def log_message(self, *a): pass
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        orig = (core.is_blocked_media_url, core._host_resolves_private)
        core.is_blocked_media_url = lambda u: False
        core._host_resolves_private = lambda u: False
        self.addCleanup(lambda: setattr(core, "is_blocked_media_url", orig[0]))
        self.addCleanup(lambda: setattr(core, "_host_resolves_private", orig[1]))
        return f"http://127.0.0.1:{srv.server_port}", seen

    def test_live_rejected_and_hls_opts(self):
        with tempfile.TemporaryDirectory() as d:
            opts = core.build_opts(self._settings(d), cookies_override=None)
            self.assertFalse(opts["skip_unavailable_fragments"])
            self.assertTrue(opts["hls_prefer_native"])
            self.assertEqual(opts["external_downloader"], {"m3u8": "native"})
            mf = opts["match_filter"]
            self.assertIn("실시간 방송", mf({"id": "a", "is_live": True}))
            self.assertIn("실시간 방송", mf({"id": "b", "live_status": "is_live"}))
            self.assertIsNone(mf({"id": "c", "is_live": False, "url": "https://e.com/v.mp4"}))
            # 라이브 거부 -> 한국어 오류, 폴백 차단 카테고리
            def behavior(o, url, n):
                o["logger"].debug("[download] 실시간 방송(라이브)이라 받지 않습니다. 방송이 끝나 다시보기가 올라온 뒤 시도하세요")
                return {"title": "라이브", "id": "a"}
            fake, calls = self._fake(behavior)
            with self.assertRaises(RuntimeError) as cm:
                core._attempt_ytdlp(fake, "https://e.com/live", self._settings(d), None, None)
            self.assertEqual(core.error_category(cm.exception), "live")
            self.assertIn("live", core._NO_FALLBACK_CATEGORIES)

    def test_existing_file_collision_protection(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "제목 [abc].mp4").write_bytes(self.MP4)
            opts = core.build_opts(self._settings(d, format="mkv"), cookies_override=None)
            self.assertEqual(opts["final_ext"], "mkv")
            self.assertIn("이미 같은 영상", opts["match_filter"]({"id": "abc", "url": "https://e.com/v.mp4"}))
            opts2 = core.build_opts(self._settings(d, format="mkv"), cookies_override=None,
                                    _outtmpl_suffix=" (다시 받음 xyz)")
            self.assertIsNone(opts2["match_filter"]({"id": "abc", "url": "https://e.com/v.mp4"}))
            # 거부 후 새 이름 재시도: 기존 파일 유지, partial 아님
            newf = Path(d) / "제목 [abc] (다시 받음 xyz).mkv"
            def behavior(o, url, n):
                if n == 1:
                    o["logger"].debug("[download] 이미 같은 영상이 있어 건너뜁니다")
                    return {"title": "제목", "id": "abc"}
                newf.write_bytes(b"\x1aE\xdf\xa3\x42\x82\x88matroska" + b"C" * 200)
                return {"title": "제목", "requested_downloads": [{"filepath": str(newf)}]}
            fake, calls = self._fake(behavior)
            title, rate, retry, partial = core._attempt_ytdlp(
                fake, "https://e.com/v", self._settings(d, format="mkv"), None, None)
            self.assertEqual(len(calls), 2); self.assertFalse(partial)
            self.assertIn("기존 파일은 그대로", title)
            self.assertTrue((Path(d) / "제목 [abc].mp4").exists())
            # 최종 파일이 이미 새로 생겼으면 재시도하지 않고 삭제 사실을 알린다
            def behavior2(o, url, n):
                o["logger"].debug("[download] v.mp4 has already been downloaded")
                (Path(d) / "제목 [abc].mp4").unlink()
                conv = Path(d) / "제목 [abc].mkv"
                conv.write_bytes(b"\x1aE\xdf\xa3\x42\x82\x88matroska" + b"C" * 200)
                return {"title": "제목", "requested_downloads": [{"filepath": str(conv)}]}
            fake2, calls2 = self._fake(behavior2)
            (Path(d) / "제목 [abc].mp4").write_bytes(self.MP4)
            title, rate, retry, partial = core._attempt_ytdlp(
                fake2, "https://e.com/v", self._settings(d, format="mkv"), None, None)
            self.assertEqual(len(calls2), 1); self.assertTrue(partial)
            self.assertIn("삭제됐습니다", title)

    def test_playlist_skipped_not_partial_and_truncation_note(self):
        with tempfile.TemporaryDirectory() as d:
            files = []
            for i in range(3):
                f = Path(d) / f"00{i} - v{i} [id{i}].mp4"; f.write_bytes(self.MP4); files.append(str(f))
            def behavior(o, url, n):
                for _ in range(2):
                    o["logger"].debug("[download] file.mp4 has already been downloaded")
                return {"title": "목록", "playlist_count": 500,
                        "entries": [{"id": f"id{i}", "requested_downloads": [{"filepath": fp}]}
                                    for i, fp in enumerate(files)]}
            fake, calls = self._fake(behavior)
            title, rate, retry, partial = core._attempt_ytdlp(
                fake, "https://e.com/list",
                self._settings(d, playlist=True, playlist_limit=3), None, None)
            self.assertFalse(partial)  # 건너뜀+절단은 안내만, 실패 목록 잔류 방지
            self.assertIn("이미 있는 항목 2개", title)
            self.assertIn("전체 500개 중 3개까지만", title)

    def test_subtitle_variants(self):
        with tempfile.TemporaryDirectory() as d:
            opts = core.build_opts(self._settings(d, subtitles=True), cookies_override=None)
            self.assertIn("ko-.+", opts["subtitleslangs"])
            self.assertIn("en-orig", opts["subtitleslangs"])
            info = {"requested_subtitles": {"ko-KR": 1, "ko-orig": 2, "ko": 3,
                                            "en-US": 4, "en-GB": 5, "ja": 6}}
            core._prune_subtitle_variants(info)
            self.assertEqual(set(info["requested_subtitles"]), {"ko", "en-US", "ja"})
            info = {"requested_subtitles": {"ko-KR": 1, "ko-orig": 2, "en-orig": 3}}
            core._prune_subtitle_variants(info)
            self.assertEqual(set(info["requested_subtitles"]), {"ko-orig", "en-orig"})
            try:
                import yt_dlp
            except ImportError:
                self.skipTest("yt-dlp 없음")
            ydl = yt_dlp.YoutubeDL({**opts, "quiet": True, "no_warnings": True})
            fmt = [{"ext": "vtt", "url": "https://example.com/s.vtt"}]
            subs = ydl.process_subtitles("vid", {l: fmt for l in ("ko-KR", "en-US")}, {})
            self.assertEqual(set(subs), {"ko-KR", "en-US"})

    def test_content_type_and_container_signature(self):
        routes = {
            "/octet": (self.MP4, "application/octet-stream"),
            "/appmp4": (self.MP4, "application/mp4"),
            "/plain.mp4": (self.MP4, "text/plain"),
            "/json.mp4": (self.MP4, "application/json"),
            "/movie.webm": (self.MP4, "video/webm"),
            "/movie.mp4": (self.WEBM, "video/mp4"),
            "/song.mp3": (self.MP4, "audio/mpeg"),
            "/err.mp4": (b"<html>login</html>" + b"x" * 100, "text/html"),
        }
        base, seen = self._server(routes)
        expect = {"/octet": "octet.mp4", "/appmp4": "appmp4.mp4", "/plain.mp4": "plain.mp4",
                  "/json.mp4": "json.mp4", "/movie.webm": "movie.mp4",
                  "/movie.mp4": "movie.webm", "/song.mp3": "song.mp4"}
        for path, name in expect.items():
            with tempfile.TemporaryDirectory() as d:
                r = core.fallback_download(base + path, self._settings(d))
                self.assertTrue(r.ok, (path, r.message))
                self.assertTrue((Path(d) / name).exists(), (path, list(Path(d).iterdir())))
        with tempfile.TemporaryDirectory() as d:
            r = core.fallback_download(base + "/err.mp4", self._settings(d))
            self.assertFalse(r.ok)
            self.assertEqual(list(Path(d).iterdir()), [])  # 오류 페이지는 폐기

    def test_fallback_playlist_off_one_and_truncation(self):
        links = "".join(f'<video src="/v{i}.mp4"></video>' for i in range(25))
        routes = {"/page": (f"<html>{links}</html>".encode(), "text/html")}
        routes.update({f"/v{i}.mp4": (self.MP4, "video/mp4") for i in range(25)})
        base, seen = self._server(routes)
        with tempfile.TemporaryDirectory() as d:
            r = core.fallback_download(base + "/page", self._settings(d, playlist=False))
            self.assertTrue(r.ok); self.assertFalse(r.partial)
            self.assertEqual([f.name for f in Path(d).iterdir()], ["v0.mp4"])
            self.assertIn("25개 있어 첫 번째만", r.message)
        with tempfile.TemporaryDirectory() as d:
            r = core.fallback_download(base + "/page",
                                       self._settings(d, playlist=True, playlist_limit=5))
            self.assertTrue(r.ok); self.assertFalse(r.partial)
            self.assertEqual(len(list(Path(d).iterdir())), 5)
            self.assertIn("전체 25개 중 5개까지만", r.message)

    def test_proxy_no_bypass_and_dead_proxy(self):
        import os, urllib.request
        old = os.environ.get("no_proxy")
        os.environ["no_proxy"] = "127.0.0.1,localhost"
        try:
            req = urllib.request.Request("http://127.0.0.1:1234/page")
            handler = core._NoBypassProxyHandler({"http": "http://user:pass@127.0.0.1:8080"})
            handler.proxy_open(req, "http://user:pass@127.0.0.1:8080", "http")
            self.assertEqual(req.host, "127.0.0.1:8080")  # NO_PROXY여도 프록시로
            self.assertTrue(req.has_header("Proxy-authorization"))
            with core._explicit_proxy_env({"proxy": "http://127.0.0.1:8080"}):
                self.assertNotIn("no_proxy", os.environ)
            self.assertEqual(os.environ.get("no_proxy"), "127.0.0.1,localhost")
        finally:
            if old is None:
                os.environ.pop("no_proxy", None)
            else:
                os.environ["no_proxy"] = old
        self.assertTrue(core._is_proxy_connect_error("[Errno 111] Connection refused"))
        self.assertEqual(core.error_category(core._PROXY_DEAD_MSG), "proxy")
        self.assertIn("proxy", core._NO_FALLBACK_CATEGORIES)
        self.assertEqual(core._next_cookie_attempt("chrome", "chrome", core._PROXY_DEAD_MSG), "__stop__")

    def test_error_classification_69(self):
        cases = {
            "This video is age-gated and may be inappropriate for some users": "login",
            "This content is not available to underage viewers": "login",
            "This video is only available for Music Premium members": "paid",
            "This video is available to channel members only": "paid",
            "Premiere will begin shortly": "live",
            "ffmpeg exited with code 183": "conversion",
            "[hlsnative] Got error: HTTP Error 404: Not Found": "fragment",
            "HTTP Error 302: The HTTP server returned a redirect error that would lead to an infinite loop.": "redirect",
            "[Errno 27] File too large": "disk",
            "[Errno 2] No such file or directory": "permission",
            "[Errno 20] Not a directory": "permission",
        }
        for msg, cat in cases.items():
            self.assertEqual(core.error_category(msg), cat, msg)
            self.assertIn(cat, core.ERROR_CATEGORIES)
        for cat in ("live", "fragment", "redirect"):
            self.assertIn(cat, core._NO_FALLBACK_CATEGORIES)

    def test_parse_media_exts_og_and_canonical(self):
        html = ('<meta property="og:video" content="https://cdn.example.com/watch/123">'
                '<a href="https://cdn.example.com/m.mpd">x</a>'
                '<a href="https://cdn.example.com/a.mkv">x</a>'
                '<a href="https://cdn.example.com/b.m4v">x</a>'
                '<a href="https://cdn.example.com/c.ts">x</a>'
                '<a href="https://cdn.example.com/d.avi">x</a>'
                '<a href="https://cdn.example.com/e.mp3">x</a>')
        media = core.parse_page_media(html, "https://example.com/watch/1")
        self.assertEqual(media[0], "https://cdn.example.com/watch/123")  # og 대표 영상 먼저
        self.assertEqual(len(media), 7)
        self.assertTrue(core._is_direct_media_url("https://cdn.example.com/m.mpd"))
        self.assertEqual(core.canonical_url_key("https://vimeo.com/12345"),
                         core.canonical_url_key("https://player.vimeo.com/video/12345"))
        self.assertEqual(core.canonical_url_key("https://www.instagram.com/reel/ABC/"),
                         core.canonical_url_key("https://www.instagram.com/p/ABC/"))
        self.assertEqual(core.canonical_url_key("https://x.com/u/status/1?s=20"),
                         core.canonical_url_key("https://twitter.com/u/status/1"))
        self.assertEqual(core.canonical_url_key("https://www.tiktok.com/@u/video/123?is_from_webapp=1"),
                         core.canonical_url_key("https://www.tiktok.com/@u/video/123"))

    def test_check_disk_readonly_out_dir(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            sub = Path(d) / "readonly"; sub.mkdir()
            real = os.access
            core.os.access = lambda p, m: False if str(p) == str(sub) else real(p, m)
            try:
                ok, msg = core.check_disk(str(sub))
            finally:
                core.os.access = real
            self.assertFalse(ok); self.assertIn("쓸 수 없습니다", msg)
        self.assertEqual(core._GuardedRedirect.max_redirections, 20)


class TestRound70(unittest.TestCase):
    def test_marker_sanitize_id(self):
        self.assertEqual(core._sanitize_id_marker("a:b/c?d"), "a：b⧸c？d")
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "Video 1 [a：b].mp4").write_bytes(b"x" * 10)
            opts = core.build_opts({"out_dir": d, "format": "mkv"})
            self.assertIn("건너뜁니다", opts["match_filter"]({"id": "a:b", "title": "Video 1"}))
            self.assertIn(".40s", opts["outtmpl"])
    def test_nested_playlist_global_limit(self):
        with tempfile.TemporaryDirectory() as d:
            opts = core.build_opts({"out_dir": d, "playlist": True, "playlist_limit": 2})
            mf = opts["match_filter"]
            results = [mf({"id": str(i), "url": f"https://example.com/v{i}"}) for i in range(4)]
            self.assertEqual(results[:2], [None, None])
            self.assertIn("개수 제한", results[2])
    def test_live_rejected_not_failure(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "a.mp4"; f.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 100)
            info = {"entries": [{"id": "1", "requested_downloads": [{"filepath": str(f)}]},
                                {"id": "2", "is_live": True, "_vd_rejected": "live"}]}
            self.assertEqual(core._verify_result_files(info), "")
    def test_subtitle_manual_first_and_format_priority(self):
        from unittest import mock as _m
        _p = _m.patch.object(core, "has_ffmpeg", return_value=True); _p.start(); self.addCleanup(_p.stop)
        _p2 = _m.patch.object(core, "ffmpeg_path", return_value=core.ffmpeg_path() or "ffmpeg"); _p2.start(); self.addCleanup(_p2.stop)
        info = {"requested_subtitles": {"ko-KR": {}, "ko": {}},
                "subtitles": {"ko-KR": [{}]}, "automatic_captions": {"ko": [{}]}}
        core._prune_subtitle_variants(info)
        self.assertEqual(list(info["requested_subtitles"]), ["ko-KR"])
        with tempfile.TemporaryDirectory() as d:
            opts = core.build_opts({"out_dir": d, "subtitles": True, "embed_chapters": True})
            self.assertTrue(opts["subtitlesformat"].startswith("srt/vtt"))
            meta = [pp for pp in opts["postprocessors"] if pp["key"] == "FFmpegMetadata"]
            if meta:  # ffmpeg 없는 환경에서는 후처리기 자체가 없을 수 있음
                self.assertFalse(meta[0]["add_metadata"])
    def test_audio_only_not_video_container(self):
        for fmt in ("mp4", "webm", "mkv"):
            self.assertIn("[vcodec!=?none]", core.format_selector("최고화질", fmt=fmt))
    def test_no_ytdlp_fallback_direct(self):
        # yt-dlp가 없는 환경에서도 직접 mp4는 폴백으로 받는다 (70회차)
        import http.server, threading
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "sample.mp4"
            src.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 500)
            handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=d, **k)
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                out = Path(d) / "out"
                result = core.download_one(
                    f"http://127.0.0.1:{srv.server_address[1]}/sample.mp4",
                    {"out_dir": str(out), "cookies": "none"})
            finally:
                srv.shutdown()
            self.assertTrue(result.ok, result.message)
            self.assertTrue(list(out.glob("*.mp4")))


class TestRound72A(unittest.TestCase):
    """72회차 A갈래: 압축 경계/폴백 리다이렉트/.ts 서명/기록 스크럽 등."""
    def test_gzip_multi_member_and_garbage(self):
        import gzip
        body = b"\x00\x00\x00\x18ftypmp42" + b"A" * 1000
        multi = gzip.compress(body[:500]) + gzip.compress(body[500:])
        self.assertEqual(core._decompress_bytes(multi, "gzip", 10 ** 7, strict=True), body)
        with self.assertRaises(ValueError):
            core._decompress_bytes(gzip.compress(body) + b"GARBAGE", "gzip", 10 ** 7, strict=True)
        # 증분 리더도 다중 멤버 + 첫 청크 256KB 초과 팽창을 끝까지 푼다
        import io
        class Src:
            def __init__(s, d): s.d = io.BytesIO(d)
            def read1(s, n): return s.d.read(n)
            def read(s, n): return s.d.read(n)
        for payload, expect in ((multi, body),
                                (gzip.compress(b"\x00\x00\x00\x18ftypmp42" + b"B" * 2000000),
                                 b"\x00\x00\x00\x18ftypmp42" + b"B" * 2000000)):
            r = core._EncodedReader(Src(payload), ["gzip"]); out = b""
            while True:
                c = r.read(65536)
                if not c:
                    break
                out += c
            self.assertEqual(out, expect)
    def test_ts_signature_needs_sync_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "err.ts"
            p.write_bytes(b"Gateway Timeout - upstream error padding padding")
            self.assertFalse(core.verify_media_file(p)[0])
            p.write_bytes(b"\x47" + b"\x00" * 187 + b"\x47" + b"\x00" * 187)
            self.assertTrue(core.verify_media_file(p)[0])
    def test_canonical_dot_segment_and_timestamp(self):
        self.assertEqual(core.canonical_url_key("https://example.com/a/../v.mp4"),
                         core.canonical_url_key("https://example.com/v.mp4"))
        self.assertEqual(core.canonical_url_key("https://example.com//v.mp4#t=1m30s"),
                         core.canonical_url_key("https://example.com/v.mp4"))
    def test_proxy_fragment_rejected_and_suffixes(self):
        self.assertFalse(core._valid_proxy("http://127.0.0.1:8080#frag"))
        self.assertTrue(core._valid_proxy("http://127.0.0.1:8080"))
        self.assertIn("vercel.app", core._PUBLIC_SUFFIXES)
        self.assertIn("s3.amazonaws.com", core._PUBLIC_SUFFIXES)
    def test_fallback_redirect_relative_media_and_cookie(self):
        # 리다이렉트 후 상대 미디어는 최종 URL 기준, Set-Cookie는 재요청에 이어진다
        import http.server, threading
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 500
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if self.path == "/old/page":
                    self.send_response(302); self.send_header("Location", "/new/page"); self.end_headers()
                elif self.path == "/new/page":
                    body = b'<html><video src="v.mp4"></video></html>'
                    self.send_response(200); self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
                elif self.path == "/new/v.mp4":
                    self.send_response(200); self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(mp4))); self.end_headers(); self.wfile.write(mp4)
                elif self.path == "/redir":
                    self.send_response(302); self.send_header("Location", "/need")
                    self.send_header("Set-Cookie", "auth=ok; Path=/"); self.end_headers()
                elif self.path == "/need":
                    if "auth=ok" not in (self.headers.get("Cookie") or ""):
                        self.send_response(403); self.end_headers(); return
                    self.send_response(200); self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(mp4))); self.end_headers(); self.wfile.write(mp4)
                else:
                    self.send_response(404); self.end_headers()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                r1 = core.fallback_download(base + "/old/page", {"out_dir": d, "cookies": "none"})
                self.assertTrue(r1.ok, r1.message)
                r2 = core.fallback_download(base + "/redir", {"out_dir": d, "cookies": "none"})
                self.assertTrue(r2.ok, r2.message)
        finally:
            srv.shutdown()

class TestBundleUpdateDiagnose(unittest.TestCase):
    """73회차: exe 번들 ffmpeg / 앱 자동 업데이트 / 실기 검증 진단."""
    def test_bundled_ffmpeg_preferred(self):
        import os, sys
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            ff = Path(d) / "ffmpeg"; ff.write_bytes(b"x")
            (Path(d) / "ffprobe").write_bytes(b"x")
            with mock.patch.dict(os.environ, {"VIDEO_DOWNLOADER_FFMPEG_DIR": d}):
                self.assertEqual(core.ffmpeg_path(), str(ff))
                self.assertTrue(core.is_bundled_ffmpeg())
                self.assertEqual(core.ffprobe_path(), str(Path(d) / "ffprobe"))
                opts = core.build_opts({"out_dir": d, "cookies": "none"}, create_dir=False)
                self.assertEqual(opts["ffmpeg_location"], d)
    def test_update_manifest_validation(self):
        import updater
        good = {"version": "9.9.9", "url": "https://example.com/app.exe",
                "sha256": "a" * 64, "notes": "새 기능"}
        self.assertEqual(updater.parse_manifest(good)["version"], "9.9.9")
        for bad in ({**good, "sha256": "xyz"}, {**good, "version": "최신"},
                    {**good, "url": ""}, {**good, "size": -1}, "문자열"):
            with self.assertRaises(updater.UpdateError):
                updater.parse_manifest(bad)
        with self.assertRaises(updater.UpdateError):  # http 원격 거부
            updater.fetch_manifest("http://example.com/manifest.json")
        with self.assertRaises(updater.UpdateError):  # 주소 없음
            updater.fetch_manifest("")
    def test_update_local_flow_and_rollback(self):
        import hashlib, json, updater
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            new_exe = d / "new.exe"; new_exe.write_bytes(b"NEW-VERSION")
            manifest = {"version": "9.9.9", "url": str(new_exe),
                        "sha256": hashlib.sha256(b"NEW-VERSION").hexdigest(),
                        "size": len(b"NEW-VERSION"), "notes": ""}
            mfile = d / "manifest.json"; mfile.write_text(json.dumps(manifest), encoding="utf-8")
            m, need = updater.check_for_update(str(mfile), current="1.0.0")
            self.assertTrue(need)
            _, need2 = updater.check_for_update(str(mfile), current="9.9.9")
            self.assertFalse(need2)
            got = updater.download_update(m, dest_dir=d / "updates", allow_local=True)
            self.assertEqual(got.read_bytes(), b"NEW-VERSION")
            self.assertIsNotNone(updater.load_pending(d / "updates"))
            target = d / "app.exe"; target.write_bytes(b"OLD")
            backup = updater.apply_update_file(got, target)
            self.assertEqual(target.read_bytes(), b"NEW-VERSION")
            self.assertEqual(backup.read_bytes(), b"OLD")
            self.assertTrue(updater.rollback(target))
            self.assertEqual(target.read_bytes(), b"OLD")
            # 해시 불일치는 중단하고 파일을 남기지 않는다
            bad = {**manifest, "sha256": "b" * 64}
            with self.assertRaises(updater.UpdateError):
                updater.download_update(bad, dest_dir=d / "u2", allow_local=True)
            self.assertFalse(list((d / "u2").glob("*.part")))
            # 로컬 URL은 명시 허용 없이는 거부
            with self.assertRaises(updater.UpdateError):
                updater.download_update(manifest, dest_dir=d / "u3")
    def test_windows_replace_script(self):
        import updater
        script = updater.windows_replace_script(r"C:\새 폴더\app.exe", r"C:\앱\영상다운로드로더.exe", 1234)
        self.assertIn("PID=1234", script)
        self.assertIn(".bak", script)
        self.assertIn("tasklist", script)
    def test_diagnostics_classify_and_report(self):
        import diagnostics
        self.assertEqual(diagnostics.classify("로그인이 필요합니다 sign in"), "로그인 필요")
        self.assertEqual(diagnostics.classify("Unsupported URL"), "추출기 깨짐/미지원")
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "result.txt"
            def fake_fetch(url, settings):
                if "youtube" in url:
                    return {"title": "샘플 영상"}, ""
                return None, "Sign in to confirm"
            lines, path = diagnostics.run_diagnostics(
                sites=[("YouTube", "https://www.youtube.com/watch?v=x"),
                       ("Instagram", "https://www.instagram.com/reel/x/")],
                settings={"out_dir": d, "cookies": "none"},
                out_path=out, fetcher=fake_fetch)
            text = path.read_text(encoding="utf-8-sig")
            self.assertIn("[YouTube] 정보 추출 성공", text)
            self.assertIn("[Instagram] 로그인 필요", text)
            self.assertIn("성공 1/2", text)
            self.assertEqual(len(diagnostics.SAMPLE_SITES), 9)
    def test_update_setting_roundtrip(self):
        s = core.validate_settings({"update_manifest_url": "https://example.com/m.json"})
        self.assertEqual(s["update_manifest_url"], "https://example.com/m.json")
        self.assertEqual(core.validate_settings({})["update_manifest_url"], "")

    def test_bundled_dirs_script_mode_not_python_dir(self):
        # 스크립트 실행 시 python 폴더(/usr/bin 등)의 ffmpeg를 번들로 오인 금지
        import sys
        dirs = [str(d) for d in core._bundled_tool_dirs()]
        self.assertNotIn(str(Path(sys.executable).resolve().parent), dirs)
    def test_build_exe_extract_and_reuse_validation(self):
        import zipfile, build_exe
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); zp = d / "ff.zip"; vendor = d / "vendor"
            big = b"MZ" + b"\0" * (11 * 1024 * 1024)
            with zipfile.ZipFile(zp, "w") as z:
                z.writestr("ffmpeg-master/bin/ffmpeg.exe", big)
                z.writestr("ffmpeg-master/bin/ffprobe.exe", big)
                z.writestr("ffmpeg-master/LICENSE.txt", "LGPL")
                z.writestr("ffmpeg-master/bin/evil.exe", big)
            build_exe.extract_ffmpeg_zip(zp, vendor)
            self.assertTrue(build_exe._bundle_complete(vendor))
            self.assertFalse((vendor / "evil.exe").exists())
            (vendor / "LICENSE.txt").unlink()
            self.assertFalse(build_exe._bundle_complete(vendor))  # 라이선스 없으면 재사용 금지
    def test_diagnostics_samples_https(self):
        import diagnostics
        self.assertTrue(all(u.startswith("https://") for _, u in diagnostics.SAMPLE_SITES))
    def test_replace_script_backup_failure_guard(self):
        import updater
        script = updater.windows_replace_script(r"C:\new.exe", r"C:\app.exe", 7)
        self.assertIn("goto start_old", script)
        self.assertIn(":start_old", script)


class TestScanPage(unittest.TestCase):
    """2.0: 사이트 주소에서 영상 찾기 (scan_page)."""
    def _serve(self, files):
        import http.server, threading, os
        d = tempfile.mkdtemp()
        for name, data in files.items():
            with open(os.path.join(d, name), "wb") as f:
                f.write(data if isinstance(data, bytes) else data.encode())
        class H(http.server.SimpleHTTPRequestHandler):
            def __init__(s, *a, **k): super().__init__(*a, directory=d, **k)
            def log_message(s, *a): pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}", d

    def test_entry_url_choice(self):
        self.assertEqual(core._scan_entry_url({"_type": "url", "url": "https://e.com/v.mp4",
                                               "webpage_url": "https://e.com/page"}), "https://e.com/v.mp4")
        self.assertEqual(core._scan_entry_url({"extractor_key": "HTML5MediaEmbed", "url": "https://e.com/a.mp4",
                                               "webpage_url": "https://e.com/page"}), "https://e.com/a.mp4")
        self.assertEqual(core._scan_entry_url({"extractor_key": "Vimeo", "url": "https://cdn/x.mp4",
                                               "webpage_url": "https://vimeo.com/1"}), "https://vimeo.com/1")
        self.assertEqual(core._scan_entry_url({"id": "dQw4w9WgXcQ", "ie_key": "Youtube"}),
                         "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertIsNone(core._scan_entry_url({"url": "javascript:alert(1)"}))

    def test_page_scan_finds_media_and_blocks_internal(self):
        base, d = self._serve({
            "index.html": '<video src="/a.mp4"></video><a href="b.webm">b</a>'
                          '<video src="http://10.0.0.5/evil.mp4"></video>',
            "a.mp4": b"\x00\x00\x00\x18ftypmp42" + b"0" * 2000})
        st = core.validate_settings({"out_dir": d, "cookies": "none"})
        items, note = core.scan_page(base + "/index.html", st)
        urls = [it["url"] for it in items]
        self.assertIn(base + "/a.mp4", urls)
        self.assertIn(base + "/b.webm", urls)
        self.assertFalse(any("10.0.0.5" in u for u in urls), urls)
        self.assertEqual(len(urls), len({core.canonical_url_key(u) for u in urls}))

    def test_html_scan_direct_media_and_missing(self):
        base, d = self._serve({"a.mp4": b"\x00\x00\x00\x18ftypmp42" + b"0" * 2000,
                               "empty.html": "<p>no video</p>"})
        st = core.validate_settings({"out_dir": d, "cookies": "none"})
        self.assertEqual(core._scan_page_html(base + "/a.mp4", st), ([base + "/a.mp4"], ""))
        found, err = core._scan_page_html(base + "/empty.html", st)
        self.assertEqual(found, [])
        items, note = core.scan_page(base + "/nothing-here.html", st)
        self.assertEqual(items, []); self.assertTrue(note)

    def test_scan_cancel(self):
        base, d = self._serve({"index.html": '<video src="/a.mp4"></video>'})
        st = core.validate_settings({"out_dir": d, "cookies": "none"})
        with self.assertRaises(core.Cancelled):
            core.scan_page(base + "/index.html", st, cancel_flag=lambda: True)


import os  # noqa: E402 (2.1 테스트용)


class TestParallelHttp(unittest.TestCase):
    """2.1: 직접 파일을 여러 연결로 나눠 받기 (fastdl)."""
    def setUp(self):
        import fastdl
        self.fastdl = fastdl
        self._saved = (fastdl.MIN_SPLIT_SIZE, fastdl.MIN_CHUNK)
        fastdl.MIN_SPLIT_SIZE, fastdl.MIN_CHUNK = 64 * 1024, 16 * 1024
        self.addCleanup(lambda: setattr(fastdl, "MIN_SPLIT_SIZE", self._saved[0]))
        self.addCleanup(lambda: setattr(fastdl, "MIN_CHUNK", self._saved[1]))
        import os as _os
        self.data = _os.urandom(700 * 1024)
        self.data = b"\x00\x00\x00\x18ftypmp42" + self.data[12:]
        self.log = []
        self.mode = {"range": True, "etag": '"v1"', "deny_offset": False, "delay": 0.0}

    def _serve(self):
        import http.server, threading, re as _re, time as _t
        test = self
        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(s, *a): pass
            def do_GET(s):
                data = test.data
                rng = s.headers.get("Range")
                if rng and test.mode["range"]:
                    m = _re.match(r"bytes=(\d+)-(\d*)", rng)
                    a = int(m.group(1)); b = int(m.group(2)) if m.group(2) else len(data) - 1
                    b = min(b, len(data) - 1)
                    test.log.append((a, b))
                    if test.mode["deny_offset"] and a > 0:
                        s.send_response(403); s.send_header("Content-Length", "0"); s.end_headers(); return
                    s.send_response(206); s.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
                    body = data[a:b + 1]
                else:
                    test.log.append((0, None))
                    s.send_response(200); body = data
                s.send_header("Content-Type", "video/mp4"); s.send_header("Accept-Ranges", "bytes")
                s.send_header("ETag", test.mode["etag"]); s.send_header("Content-Length", str(len(body)))
                s.end_headers()
                for k in range(0, len(body), 8192):
                    try:
                        s.wfile.write(body[k:k + 8192])
                    except Exception:
                        return
                    if test.mode["delay"]:
                        _t.sleep(test.mode["delay"])
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}/v.mp4"

    def _run(self, url, out, hook=None, **extra):
        st = core.validate_settings({"out_dir": out, "cookies": "none", **extra})
        return core.download_one(url, st, progress_hook=hook)

    def _media(self, out):
        files = [f for f in os.listdir(out) if f.endswith(".mp4")]
        self.assertEqual(len(files), 1, os.listdir(out))
        with open(os.path.join(out, files[0]), "rb") as f:
            return f.read()

    def test_connection_counts(self):
        self.assertEqual(core.connection_counts({}), (core.AUTO_FRAGMENT_CONNECTIONS, core.AUTO_HTTP_CONNECTIONS))
        self.assertEqual(core.connection_counts({"connections": 3}), (3, 3))
        self.assertEqual(core.connection_counts({"connections": 99}), (16, 16))
        self.assertEqual(core.connection_counts({"connections": 6, "speed_limit_kbps": 500}), (1, 1))
        self.assertEqual(core.validate_settings({"connections": "40"})["connections"], 16)
        self.assertEqual(core.validate_settings({"connections": -3})["connections"], 0)
        o = core.build_opts(core.validate_settings({"out_dir": tempfile.mkdtemp(), "connections": 5}))
        self.assertEqual((o["concurrent_fragment_downloads"], o["vd_http_connections"]), (5, 5))

    def test_split_download_matches_and_uses_ranges(self):
        url = self._serve(); out = tempfile.mkdtemp()
        r = self._run(url, out)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self._media(out), self.data)
        self.assertGreater(len([x for x in self.log if x[0] > 0]), 3, self.log)  # 여러 조각 요청
        self.assertFalse([f for f in os.listdir(out) if ".vdpar" in f])

    def test_no_range_server_single_connection(self):
        self.mode["range"] = False
        url = self._serve(); out = tempfile.mkdtemp()
        r = self._run(url, out)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self._media(out), self.data)
        self.assertFalse([f for f in os.listdir(out) if ".vdpar" in f])

    def test_forbidden_parallel_falls_back(self):
        self.mode["deny_offset"] = True  # 첫 구간만 허용: 나눠 받기 거부 흉내
        url = self._serve(); out = tempfile.mkdtemp()
        r = self._run(url, out)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self._media(out), self.data)
        self.assertFalse([f for f in os.listdir(out) if ".vdpar" in f])

    def test_cancel_then_resume_and_etag_change(self):
        self.mode["delay"] = 0.01
        url = self._serve(); out = tempfile.mkdtemp()
        seen = [0]
        def hook(d):
            if d.get("status") == "downloading":
                seen[0] = max(seen[0], d.get("downloaded_bytes") or 0)
                if seen[0] > 200 * 1024:
                    raise core.Cancelled()
        r = self._run(url, out, hook)
        self.assertTrue(getattr(r, "cancelled", False) or r.category == "cancelled", r.message)
        left = os.listdir(out)
        self.assertTrue(any(f.endswith(".vdpar") for f in left), left)
        self.assertTrue(any(f.endswith(".vdpar.json") for f in left), left)
        # 이어받기: 이미 받은 조각은 다시 요청하지 않는다
        self.mode["delay"] = 0.0
        before = len(self.log)
        r = self._run(url, out)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self._media(out), self.data)
        served = sum((b - a + 1) for a, b in self.log[before:] if b is not None)
        self.assertLess(served, len(self.data) - 100 * 1024, "받은 조각을 다시 받았습니다")
        self.assertFalse([f for f in os.listdir(out) if ".vdpar" in f])

    def test_remote_change_restarts(self):
        self.mode["delay"] = 0.01
        url = self._serve(); out = tempfile.mkdtemp()
        def hook(d):
            if d.get("status") == "downloading" and (d.get("downloaded_bytes") or 0) > 150 * 1024:
                raise core.Cancelled()
        self._run(url, out, hook)
        self.assertTrue(any(f.endswith(".vdpar") for f in os.listdir(out)))
        self.mode.update(delay=0.0, etag='"v2"')
        self.data = b"\x00\x00\x00\x18ftypmp42" + os.urandom(len(self.data) - 12)  # 원격 파일이 바뀜
        r = self._run(url, out)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self._media(out), self.data)  # 옛 조각과 섞이지 않음

    def test_speed_limit_keeps_single_connection(self):
        url = self._serve(); out = tempfile.mkdtemp()
        r = self._run(url, out, speed_limit_kbps=100000)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(self._media(out), self.data)
        self.assertLessEqual(len([x for x in self.log if x[0] > 0]), 0, self.log)


class TestCookieCache(unittest.TestCase):
    """2.1: 브라우저 쿠키를 영상마다 다시 읽지 않는다 (성공만 10분 캐시)."""
    def test_reuse_and_failure_not_cached(self):
        import sqlite3, yt_dlp
        core._clear_cookie_cache(); self.addCleanup(core._clear_cookie_cache)
        prof = tempfile.mkdtemp(); db = os.path.join(prof, "cookies.sqlite")
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE moz_cookies (id INTEGER PRIMARY KEY, originAttributes TEXT NOT NULL DEFAULT '', "
                  "name TEXT, value TEXT, host TEXT, path TEXT, expiry INTEGER, lastAccessed INTEGER, "
                  "creationTime INTEGER, isSecure INTEGER, isHttpOnly INTEGER, inBrowserElement INTEGER DEFAULT 0, "
                  "sameSite INTEGER DEFAULT 0, rawSameSite INTEGER DEFAULT 0, schemeMap INTEGER DEFAULT 0)")
        c.execute("INSERT INTO moz_cookies (name,value,host,path,expiry,isSecure,isHttpOnly) "
                  "VALUES ('SID','abc','.example.com','/',4102444800,0,0)")
        c.commit(); c.close()
        opts = {"quiet": True, "logger": core._QuietLogger(), "cookiesfrombrowser": ("firefox", prof, None, None)}
        y1 = core._new_ydl(yt_dlp, opts)
        self.assertEqual([x.name for x in y1.cookiejar], ["SID"])
        os.remove(db)  # 두 번째는 DB 없이 캐시에서
        y2 = core._new_ydl(yt_dlp, opts)
        self.assertEqual([x.name for x in y2.cookiejar], ["SID"])
        self.assertIsNot(y1.cookiejar, y2.cookiejar)  # 실행끼리 jar를 공유하지 않는다
        core._clear_cookie_cache()
        with self.assertRaises(Exception):  # 실패는 yt-dlp와 같은 방식으로 올라온다
            core._new_ydl(yt_dlp, opts)
        with self.assertRaises(Exception):  # 실패는 캐시하지 않아 다시 시도한다
            core._new_ydl(yt_dlp, opts)


class TestDeepFind(unittest.TestCase):
    """2.1: 숨긴 영상 주소 찾기 (base64·iframe·Referer·브라우저 깊게 찾기)."""
    def _serve(self, files, need_referer=()):
        import http.server, threading
        d = tempfile.mkdtemp()
        for name, data in files.items():
            fp = os.path.join(d, name); os.makedirs(os.path.dirname(fp), exist_ok=True)
            with open(fp, "wb") as f:
                f.write(data if isinstance(data, bytes) else data.encode())
        class H(http.server.SimpleHTTPRequestHandler):
            def __init__(s, *a, **k): super().__init__(*a, directory=d, **k)
            def log_message(s, *a): pass
            def do_GET(s):
                if any(s.path.startswith(p) for p in need_referer) and "/page" not in (s.headers.get("Referer") or ""):
                    s.send_response(403); s.send_header("Content-Length", "0"); s.end_headers(); return
                return super().do_GET()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}", d

    MP4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 4000

    def test_base64_candidates(self):
        got = core._b64_media_candidates('a=atob("L2hscy9pbmRleC5tM3U4"); b="aHR0cHM6Ly9jZG4uZXhhbXBsZS5jb20vdi5tcDQ="; '
                                         'c="bm90aGluZyBoZXJl"; d="aHR0cHM6Ly9leGFtcGxlLmNvbS9wYWdl"')
        self.assertEqual(got, ["/hls/index.m3u8", "https://cdn.example.com/v.mp4"])

    def test_iframe_player_and_referer_download(self):
        base, d = self._serve({
            "page.html": '<iframe src="/player/page-embed.html"></iframe><iframe src="http://10.0.0.9/x.html"></iframe>',
            "player/page-embed.html": '<video src="/protected/v.mp4"></video>',
            "protected/v.mp4": self.MP4}, need_referer=("/protected/",))
        st = core.validate_settings({"out_dir": d + "/out", "cookies": "none"})
        items, note = core.scan_page(base + "/page.html", st, deep=False)
        self.assertEqual([i["url"] for i in items], [base + "/protected/v.mp4"], note)
        self.assertEqual(items[0]["referer"], base + "/player/page-embed.html")
        # Referer 없이는 서버가 거부하고, 찾은 Referer를 붙이면 받는다
        bad = core.download_one(items[0]["url"], st)
        self.assertFalse(bad.ok)
        ok = core.download_one(items[0]["url"], {**st, "referer": items[0]["referer"]})
        self.assertTrue(ok.ok, ok.message)

    def test_referer_setting_rules(self):
        self.assertEqual(core.validate_settings({"referer": "javascript:alert(1)"})["referer"], "")
        self.assertEqual(core.validate_settings({"referer": "https://a.com/x\r\nX: y"})["referer"], "")
        o = core.build_opts(core.validate_settings({"out_dir": tempfile.mkdtemp(), "referer": "https://a.com/p"}))
        self.assertEqual(o["http_headers"], {"Referer": "https://a.com/p"})
        saved = core._clean_queue_items([{"url": "https://a.com/v.mp4",
                                          "settings": {"referer": "https://a.com/p?token=abcdef123456789"}}], 10)
        self.assertEqual(saved[0]["settings"]["referer"], "")  # 토큰 든 페이지 주소는 저장 안 함

    def test_browser_sniff_finds_script_built_url(self):
        import sniff
        _saved = os.environ.pop("VD_NO_SNIFF", None)
        if _saved is not None:
            self.addCleanup(lambda: os.environ.__setitem__("VD_NO_SNIFF", _saved))
        if not sniff.find_browser():
            self.skipTest("브라우저 없음")
        base, d = self._serve({
            "page.html": '<title>숨김</title><video id="v"></video><script>'
                         'const p=["/me","dia/cl","ip.m","p4"];setTimeout(()=>{const v=document.getElementById("v");'
                         'v.src=p.join("");v.muted=true;v.play().catch(()=>{})},200);</script>',
            "media/clip.mp4": self.MP4})
        st = core.validate_settings({"out_dir": d, "cookies": "none"})
        items, note = core.scan_page(base + "/page.html", st, deep="auto")
        self.assertIn(base + "/media/clip.mp4", [i["url"] for i in items], note)
        it = next(i for i in items if i["url"].endswith("clip.mp4"))
        self.assertEqual(it["source"], "브라우저")
        self.assertEqual(it["referer"], base + "/page.html")


class TestYtdlpUpdate(unittest.TestCase):
    """2.2: yt-dlp 최신 유지 (공식 릴리스 zipapp, 해시 검증, 불량 시 기본으로)."""
    def setUp(self):
        import ytdlp_update, http.server, threading, zipfile, io, hashlib
        self.u = ytdlp_update
        self.d = tempfile.mkdtemp()
        self._saved = (ytdlp_update.DIR, ytdlp_update.STATE, ytdlp_update.RELEASE)
        ytdlp_update.DIR = Path(self.d) / "ytdlp"
        ytdlp_update.STATE = ytdlp_update.DIR / "state.json"
        self.addCleanup(self._restore)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("yt_dlp/__init__.py", "")
            z.writestr("yt_dlp/version.py", "__version__ = '2099.01.02'\n")
        self.zipdata = b"#!/usr/bin/env python3\n" + buf.getvalue()
        self.sha = hashlib.sha256(self.zipdata).hexdigest()
        site = {"/SHA2-256SUMS": (self.sha + "  yt-dlp\n" + "0" * 64 + "  yt-dlp.exe\n").encode(),
                "/yt-dlp": self.zipdata}
        self.site = site
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(s, *a): pass
            def do_GET(s):
                body = site.get(s.path)
                if body is None:
                    s.send_response(404); s.send_header("Content-Length", "0"); s.end_headers(); return
                s.send_response(200); s.send_header("Content-Length", str(len(body))); s.end_headers(); s.wfile.write(body)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        ytdlp_update.RELEASE = f"http://127.0.0.1:{srv.server_port}/"

    def _restore(self):
        self.u.DIR, self.u.STATE, self.u.RELEASE = self._saved

    def test_download_verify_and_skip_when_latest(self):
        r = self.u.check_and_download({}, force=True)
        self.assertEqual(r["status"], "updated", r)
        self.assertEqual(r["version"], "2099.01.02")
        st = self.u._load_state()
        self.assertEqual(st["sha256"], self.sha)
        self.assertTrue((self.u.DIR / st["file"]).is_file())
        self.assertEqual(self.u.check_and_download({}, force=False)["status"], "skipped")  # 하루 한 번
        self.assertEqual(self.u.check_and_download({}, force=True)["status"], "latest")

    def test_hash_mismatch_rejected(self):
        self.site["/yt-dlp"] = self.zipdata + b"tampered"
        r = self.u.check_and_download({}, force=True)
        self.assertEqual(r["status"], "error")
        self.assertIn("해시", r["message"])
        self.assertFalse(self.u._load_state().get("file"))

    def test_older_than_running_not_used(self):
        self.site["/SHA2-256SUMS"] = (self.sha + "  yt-dlp\n").encode()
        saved = self.u.active_info
        self.u.active_info = lambda: {"version": "2100.01.01", "source": "기본"}
        self.addCleanup(lambda: setattr(self.u, "active_info", saved))
        r = self.u.check_and_download({}, force=True)
        self.assertEqual(r["status"], "latest")
        self.assertFalse(list(self.u.DIR.glob("*.pyz")))

    def test_activate_rejects_changed_file(self):
        self.u.check_and_download({}, force=True)
        st = self.u._load_state()
        with open(self.u.DIR / st["file"], "ab") as f:
            f.write(b"x")
        self.assertIsNone(self.u.activate())  # 이미 yt_dlp가 import됐거나 해시가 달라 쓰지 않음

    def test_version_compare(self):
        self.assertGreater(self.u._vt("2026.12.12.1"), self.u._vt("2026.12.12"))
        self.assertEqual(self.u._vt("nightly"), ())


class TestFilenameStyle(unittest.TestCase):
    """2.2: 파일 이름 규칙 (제목만 / 제목 (날짜) / 제목 [ID]), 덮어쓰기 없음, 자막도 같이."""
    def _make(self, d, name, data=b"x"):
        p = Path(d) / name
        p.write_bytes(data)
        return str(p)

    def test_title_only_and_conflict(self):
        d = tempfile.mkdtemp()
        f = self._make(d, "고양이 브이로그 [abc_123].mp4")
        self._make(d, "고양이 브이로그 [abc_123].ko.srt")
        self._make(d, "고양이 브이로그.mp4", b"old")  # 이미 같은 이름 파일
        out = core._apply_filename_style(f, {"id": "abc_123"}, "title")
        self.assertEqual(Path(out).name, "고양이 브이로그 (2).mp4")
        self.assertEqual(Path(d, "고양이 브이로그.mp4").read_bytes(), b"old")  # 덮어쓰지 않음
        self.assertTrue(Path(d, "고양이 브이로그 (2).ko.srt").is_file())

    def test_title_date_and_redownload_suffix(self):
        d = tempfile.mkdtemp()
        f = self._make(d, "영상 [v1] (다시 받음 a1b2c3).mp4")
        out = core._apply_filename_style(f, {"id": "v1", "upload_date": "20240131"}, "title_date")
        self.assertEqual(Path(out).name, "영상 (2024-01-31).mp4")

    def test_title_id_keeps_name_and_unknown_id(self):
        d = tempfile.mkdtemp()
        f = self._make(d, "영상 [v1].mp4")
        self.assertEqual(core._apply_filename_style(f, {"id": "v1"}, "title_id"), f)
        self.assertEqual(core._apply_filename_style(f, {"id": "other"}, "title"), f)  # 표식이 안 맞으면 그대로
        self.assertEqual(core.validate_settings({"filename_style": ["x"]})["filename_style"], "title")
        self.assertEqual(core.validate_settings({"filename_style": "title_date"})["filename_style"], "title_date")

    def test_download_result_reports_files(self):
        import http.server, threading
        d = tempfile.mkdtemp()
        Path(d, "v.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 4000)
        class H(http.server.SimpleHTTPRequestHandler):
            def __init__(s, *a, **k): super().__init__(*a, directory=d, **k)
            def log_message(s, *a): pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        out = tempfile.mkdtemp()
        r = core.download_one(f"http://127.0.0.1:{srv.server_port}/v.mp4",
                              core.validate_settings({"out_dir": out, "cookies": "none"}))
        self.assertTrue(r.ok, r.message)
        self.assertEqual([Path(f).name for f in r.files], ["v.mp4"])


class TestQualityTable(unittest.TestCase):
    """2.2: 정보 확인의 화질별 예상 용량."""
    def test_rows_sizes_and_progressive(self):
        info = {"duration": 100, "formats": [
            {"format_id": "a", "vcodec": "none", "acodec": "mp4a", "abr": 128, "filesize": 1_600_000},
            {"format_id": "v1080", "vcodec": "avc1", "acodec": "none", "height": 1080, "filesize": 50_000_000, "tbr": 4000},
            {"format_id": "v720", "vcodec": "avc1", "acodec": "none", "height": 720, "tbr": 2000},  # 크기 없음: tbr×길이
            {"format_id": "p360", "vcodec": "avc1", "acodec": "mp4a", "height": 360, "filesize": 9_000_000},
        ]}
        qt = core._quality_table(info)
        rows = {r["label"]: r for r in qt["rows"]}
        self.assertEqual(rows["최고화질"]["height"], 1080)
        self.assertAlmostEqual(rows["1080p"]["size"], 51_600_000)
        self.assertAlmostEqual(rows["720p"]["size"], 2000 * 1000 / 8 * 100 + 1_600_000)
        self.assertEqual(rows["480p"]["height"], 360)
        self.assertAlmostEqual(rows["360p"]["size"], 9_000_000)  # 소리 포함 단일 파일은 소리를 더하지 않음
        self.assertEqual(qt["max_height"], 1080)
        self.assertEqual(qt["audio_size"], 1_600_000)

    def test_no_formats(self):
        self.assertIsNone(core._quality_table({"formats": []}))
        self.assertEqual(core._quality_table({"formats": [{"vcodec": "none", "acodec": "opus", "abr": 1}]})["rows"], [])



class TestHardSitesUnit(unittest.TestCase):
    """2.3: 헤더·쿠키 다시 보내기, 응답 내용으로 재생목록 찾기, 재생 녹화 조립 (브라우저 없이)."""

    def test_clean_req_headers(self):
        h = core._clean_req_headers({"cookie": "a=b", "Host": "x", "range": "bytes=0-", ":authority": "x",
                                     "sec-fetch-mode": "cors", "x-auth": "tok", "user-agent": "UA",
                                     "Origin": "https://a.com", "bad name": "v", "X-Inject": "a\r\nB: c",
                                     "referer": "https://a.com/p", "X-Num": 5, "X-Bool": True})
        self.assertEqual(h, {"X-Auth": "tok", "User-Agent": "UA", "Origin": "https://a.com",
                             "Referer": "https://a.com/p", "X-Num": "5"})
        self.assertEqual(len(core._clean_req_headers({f"x-h{i}": "v" for i in range(40)})), 24)
        self.assertEqual(core._clean_req_headers("nope"), {})
        st = core.validate_settings({"req_headers": {"X-Auth": "t", "Cookie": "s=1"}, "capture": "record",
                                     "page_url": "javascript:alert(1)", "app_profile": 1})
        self.assertEqual(st["req_headers"], {"X-Auth": "t"})
        self.assertEqual((st["capture"], st["page_url"], st["app_profile"]), ("record", "", True))
        self.assertEqual(core.validate_settings({"capture": "rm -rf"})["capture"], "")

    def test_build_opts_sends_browser_headers(self):
        o = core.build_opts(core.validate_settings({"out_dir": tempfile.mkdtemp(), "referer": "https://a.com/p",
                                                    "req_headers": {"X-Auth": "t", "User-Agent": "UA1",
                                                                    "Referer": "https://ignored/"}}))
        self.assertEqual(o["http_headers"], {"X-Auth": "t", "User-Agent": "UA1", "Referer": "https://a.com/p"})

    def test_session_cookie_file(self):
        d = tempfile.mkdtemp()
        saved = core.SESSION_DIR
        core.SESSION_DIR = Path(d) / "sessions"
        self.addCleanup(setattr, core, "SESSION_DIR", saved)
        fp = core.write_session_cookies([
            {"name": "s2", "value": "abc", "domain": "127.0.0.1", "path": "/", "secure": False, "httpOnly": True,
             "expires": -1, "session": True},
            {"name": "keep", "value": "1", "domain": ".example.com", "path": "/", "secure": True,
             "httpOnly": False, "expires": 4102444800.5, "session": False},
            {"name": "bad\tname", "value": "x", "domain": "a.com"}, "junk"])
        self.assertTrue(fp)
        text = Path(fp).read_text(encoding="utf-8")
        self.assertIn("#HttpOnly_127.0.0.1\tFALSE\t/\tFALSE\t0\ts2\tabc", text)
        self.assertIn(".example.com\tTRUE\t/\tTRUE\t4102444800\tkeep\t1", text)
        self.assertNotIn("bad", text)
        self.assertEqual(core.validate_cookie_file(fp), "")
        if os.name == "posix":
            self.assertEqual(os.stat(fp).st_mode & 0o777, 0o600)
        self.assertEqual(core.write_session_cookies([]), "")
        self.assertIn(core.UA["User-Agent"][:20], core.UA["User-Agent"])  # 기본 UA는 그대로

    def test_queue_does_not_store_secret_headers(self):
        saved = core._clean_queue_items([{"url": "https://a.com/v.m3u8", "settings": {
            "req_headers": {"X-Auth": "t", "Authorization": "Bearer x", "User-Agent": "UA", "X-Signature": "s",
                            "Accept": "*/*"},
            "page_url": "https://a.com/watch?token=abcdef0123456789", "cookie_file": "/tmp/ck.txt"}}], 10)
        st = saved[0]["settings"]
        self.assertEqual(st["req_headers"], {"User-Agent": "UA", "Accept": "*/*"})
        self.assertEqual((st["cookie_file"], st["page_url"]), ("", ""))

    def test_sniff_items_record_and_extra(self):
        res = {"items": [{"url": "https://cdn.a.com/m.m3u8", "kind": "manifest", "headers": {"X-Auth": "t",
               "Referer": "https://a.com/p"}, "referer": "https://a.com/p"},
               {"url": "http://10.0.0.5/x.mp4", "kind": "file", "headers": {}}],
               "title": "제목", "cookies": [], "final_url": "https://a.com/p", "recordable": True}
        items, note = core._sniff_items("https://a.com/p", res)
        self.assertEqual([i["url"] for i in items], ["https://cdn.a.com/m.m3u8"])  # 내부망 주소 제외
        ex = items[0]["extra"]
        self.assertEqual((ex["referer"], ex["req_headers"], ex["page_url"]), ("https://a.com/p", {"X-Auth": "t"},
                                                                             "https://a.com/p"))
        items, note = core._sniff_items("https://a.com/p", {**res, "items": [], "user_agent": "UA9"}, app_profile=True)
        self.assertEqual(items[0]["kind"], "record")
        self.assertEqual(items[0]["extra"]["capture"], "record")
        self.assertEqual(items[0]["extra"]["req_headers"], {"User-Agent": "UA9"})
        self.assertIn("재생 녹화", note)

    def _watch(self):
        import sniff, types
        return sniff._Watch(types.SimpleNamespace(cdp=None), "sniff")

    def test_body_detects_manifest_behind_api(self):
        w = self._watch()
        w._on_body(("s", "r1", "https://a.com/api/play?id=4", "text/plain"),
                   {"result": {"body": "﻿\n#EXTM3U\n#EXTINF:2,\nhttps://a.com/s0.ts\n"}})
        w._on_body(("s", "r2", "https://a.com/api/dash", "application/xml"),
                   {"result": {"body": "<?xml version='1.0'?><MPD xmlns='urn:mpeg:dash'></MPD>"}})
        import base64 as _b64
        w._on_body(("s", "r3", "https://a.com/api/info", "application/json"),
                   {"result": {"base64Encoded": True, "body": _b64.b64encode(
                       b'{"src":"https:\\/\\/cdn.a.com\\/v\\/1080.mp4?sig=1\\u0026e=2","poster":"https://a.com/p.jpg"}').decode()}})
        w._on_body(("s", "r4", "https://a.com/api/x", "text/plain"), {"result": {"body": "hello"}})
        got = {k: v["kind"] for k, v in w.found.items()}
        self.assertEqual(got, {"https://a.com/api/play?id=4": "manifest", "https://a.com/api/dash": "manifest",
                               "https://cdn.a.com/v/1080.mp4?sig=1&e=2": "file"})

    def test_bind_ignores_garbage(self):
        w = self._watch()
        for payload in ("x" * (9 * 1024 * 1024), "{", "[1,2]", '{"t":"ab","sb":1,"n":"many"}',
                        '{"t":"eme","ks":"com.widevine.alpha"}'):
            w._on_bind(payload)
        self.assertEqual(w.drm, "com.widevine.alpha")
        self.assertEqual(w.mse_bytes, 0)

    def test_recorder_orders_and_skips(self):
        import sniff, base64 as _b64
        d = tempfile.mkdtemp()
        rec = sniff._Recorder(d)
        rec.meta("f:1", "f:1", "video/mp4")
        b = lambda x: _b64.b64encode(x).decode()
        rec.feed({"sb": "f:1", "ms": "f:1", "seq": 2, "part": 0, "parts": 1, "b64": b(b"BB"), "tso": 0})
        whole = b(b"A1A2")  # 페이지는 base64 문자열 하나를 잘라 보낸다
        rec.feed({"sb": "f:1", "ms": "f:1", "seq": 1, "part": 1, "parts": 2, "b64": whole[4:], "tso": 0})
        rec.feed({"sb": "f:1", "ms": "f:1", "seq": 1, "part": 0, "parts": 2, "b64": whole[:4], "tso": 1.5})
        rec.skip({"sb": "f:1", "seq": 3})
        rec.feed({"sb": "f:1", "ms": "f:1", "seq": 4, "part": 0, "parts": 1, "b64": b(b"DD")})
        rec.feed({"sb": "f:1", "ms": "f:1", "seq": "x", "part": 0, "parts": 1, "b64": b(b"ZZ")})
        rec.feed({"sb": "f:1", "ms": "f:1", "seq": 9, "part": 5, "parts": 2, "b64": b(b"ZZ")})
        tracks = rec.close()
        self.assertEqual(len(tracks), 1)
        self.assertEqual(Path(tracks[0]["path"]).read_bytes(), b"A1A2BBDD")
        self.assertEqual([x[:2] for x in tracks[0]["index"]], [[0, 4], [4, 2], [6, 2]])
        self.assertEqual(tracks[0]["index"][0][2], 1.5)
        self.assertTrue(Path(tracks[0]["path"]).name.startswith("track"))  # 이름은 우리가 정한 번호만

    def test_overwrite_rules(self):
        import mserec
        F = lambda a, b, k, o: mserec.Frag(0, 1, a, b, k, o)
        kept = []
        for f in (F(0, 2, "lo", 1), F(2, 4, "lo", 2), F(4, 6, "hi", 3), F(0, 2, "hi", 4), F(2, 4, "hi", 5)):
            mserec.overwrite(kept, f)
        self.assertEqual(sorted((k.t0, k.key) for k in kept), [(0, "hi"), (2, "hi"), (4, "hi")])

    @staticmethod
    def _fmp4(path, size, dur=4, seed=1):
        import subprocess, shutil as _sh
        ff = _sh.which("ffmpeg")
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=24:duration={dur}",
                        "-f", "lavfi", "-i", f"sine=frequency={300 + seed}:duration={dur}", "-c:v", "libx264",
                        "-preset", "ultrafast", "-g", "24", "-keyint_min", "24", "-sc_threshold", "0", "-c:a", "aac",
                        "-map", "0:v", "-movflags", "frag_keyframe+empty_moov+default_base_moof", path], check=True)
        return Path(path).read_bytes()

    def _split(self, data):
        import mserec
        tops = list(mserec._children(data, 0, len(data)))
        init = b"".join(data[i:i + sz] for t, i, sz, hl in tops if t in (b"ftyp", b"moov"))
        frags, cur = [], b""
        for t, i, sz, hl in tops:
            if t == b"moof":
                if cur:
                    frags.append(cur)
                cur = data[i:i + sz]
            elif t == b"mdat":
                cur += data[i:i + sz]
        frags.append(cur)
        return init, frags

    def test_assemble_mixed_renditions(self):
        import shutil as _sh, subprocess, mserec, sniff
        if not _sh.which("ffmpeg"):
            self.skipTest("ffmpeg 없음")
        d = tempfile.mkdtemp()
        lo_i, lo_f = self._split(self._fmp4(os.path.join(d, "lo.mp4"), "320x180"))
        hi_i, hi_f = self._split(self._fmp4(os.path.join(d, "hi.mp4"), "640x360"))
        self.assertGreaterEqual(len(hi_f), 4)
        # 플레이어 흉내: 낮은 화질 1조각 → 높은 화질로 바뀜 → 되감아서 앞부분을 높은 화질로 다시 넣음
        appends = [lo_i, lo_f[0], hi_i] + hi_f[1:] + [hi_f[0]]
        rec = sniff._Recorder(os.path.join(d, "rec"))
        rec.meta("a:1", "a:1", 'video/mp4; codecs="avc1"')
        import base64 as _b64
        for n, a in enumerate(appends, 1):
            rec.feed({"sb": "a:1", "ms": "a:1", "seq": n, "part": 0, "parts": 1, "b64": _b64.b64encode(a).decode()})
        lt = rec.live[1]
        self.assertIsNone(lt.low_range())  # 실시간 분석: 낮은 화질 구간이 모두 덮였다
        res = {"tracks": rec.close(), "main_ms": "a:1"}
        out, info = mserec.assemble(res, os.path.join(d, "out"), _sh.which("ffmpeg"))
        self.assertFalse(info["reencoded"])
        self.assertEqual((info["width"], info["height"]), (640, 360))
        pr = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", out],
                            capture_output=True, text=True).stdout
        self.assertAlmostEqual(float(pr), 4.0, delta=0.15)
        # 덮이지 않으면(되감기 안 통함) 한 해상도로 다시 인코딩
        rec2 = sniff._Recorder(os.path.join(d, "rec2"))
        rec2.meta("b:1", "b:1", "video/mp4")
        for n, a in enumerate([lo_i, lo_f[0], hi_i] + hi_f[1:], 1):
            rec2.feed({"sb": "b:1", "ms": "b:1", "seq": n, "part": 0, "parts": 1, "b64": _b64.b64encode(a).decode()})
        self.assertEqual(rec2.live[1].low_range()[0], 0.0)
        out2, info2 = mserec.assemble({"tracks": rec2.close(), "main_ms": "b:1"}, os.path.join(d, "out2"),
                                      _sh.which("ffmpeg"))
        self.assertTrue(info2["reencoded"])
        pr = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height:format=duration",
                             "-of", "csv=p=0", out2], capture_output=True, text=True).stdout.split()
        self.assertEqual(pr[0], "640,360")
        self.assertAlmostEqual(float(pr[1]), 4.0, delta=0.15)

    def test_encrypted_is_refused(self):
        import mserec
        d = tempfile.mkdtemp()
        if not __import__("shutil").which("ffmpeg"):
            self.skipTest("ffmpeg 없음")
        init, frags = self._split(self._fmp4(os.path.join(d, "a.mp4"), "320x180", dur=2))
        enc = init.replace(b"avc1", b"encv", 1)
        p = os.path.join(d, "t.bin")
        Path(p).write_bytes(enc + frags[0])
        with self.assertRaises(mserec.DRMError):
            mserec.scan_file(p, [[0, len(enc), 0]])
        lt = mserec.LiveTrack()
        lt.feed(enc, 0, 0)
        self.assertTrue(lt.enc)


class TestHardSitesBrowser(unittest.TestCase):
    """2.3: 실제 브라우저로 '만만치 않은' 사이트 흉내 페이지를 뚫는다 (브라우저·ffmpeg 없으면 건너뜀)."""

    @classmethod
    def setUpClass(cls):
        import sniff, shutil as _sh, subprocess, http.server, threading, hmac, hashlib, time as _t, json as _j
        cls._saved_env = os.environ.pop("VD_NO_SNIFF", None)
        cls.browser = sniff.find_browser()
        cls.ff = _sh.which("ffmpeg")
        if not cls.browser or not cls.ff:
            return
        d = cls.d = tempfile.mkdtemp()
        # 6초짜리 fMP4(영상·소리 따로) 조각
        subprocess.run([cls.ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=6",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=6:sample_rate=48000",
                        "-c:v", "libx264", "-preset", "ultrafast", "-profile:v", "high", "-g", "48",
                        "-keyint_min", "48", "-sc_threshold", "0", "-c:a", "aac", "-shortest",
                        os.path.join(d, "src.mp4")], check=True)
        dd = os.path.join(d, "dash"); os.makedirs(dd)
        subprocess.run([cls.ff, "-v", "error", "-y", "-i", os.path.join(d, "src.mp4"), "-map", "0:v", "-map", "0:a",
                        "-c", "copy", "-f", "dash", "-seg_duration", "2", "-use_template", "1", "-use_timeline", "0",
                        "-init_seg_name", "init-$RepresentationID$.m4s",
                        "-media_seg_name", "c-$RepresentationID$-$Number$.m4s", os.path.join(dd, "m.mpd")], check=True)
        nseg = len([f for f in os.listdir(dd) if f.startswith("c-0-")])
        key = b"k-test"
        tokens = {}
        player = """<title>숨긴 플레이어</title><div id="ov" style="width:640px;height:360px;background:#222;cursor:pointer"></div>
<video id="v" width="640" height="360" muted style="display:none"></video><script>
async function sig(s){const k=await crypto.subtle.importKey('raw',new TextEncoder().encode('k-te'+'st'),{name:'HMAC',hash:'SHA-256'},false,['sign']);
return Array.from(new Uint8Array(await crypto.subtle.sign('HMAC',k,new TextEncoder().encode(s)))).map(x=>x.toString(16).padStart(2,'0')).join('');}
async function seg(r,n){const q=`r=${r}&n=${n}&ts=${Math.floor(Date.now()/1000)}`;const b=new Uint8Array(await (await fetch(`/seg?${q}&sig=${await sig(q)}`)).arrayBuffer());
for(let i=0;i<b.length;i++)b[i]^=0x5a;return b;}
const ap=(sb,d)=>new Promise(r=>{sb.addEventListener('updateend',r,{once:true});sb.appendBuffer(d);});
async function go(){__DRM__ const v=document.getElementById('v');const ms=new MediaSource();v.src=URL.createObjectURL(ms);
await new Promise(r=>ms.addEventListener('sourceopen',r,{once:true}));
const a=ms.addSourceBuffer('video/mp4; codecs="avc1.64001e"'),b=ms.addSourceBuffer('audio/mp4; codecs="mp4a.40.2"');
await ap(a,await seg(0,0));await ap(b,await seg(1,0));v.play().catch(()=>{});
for(let n=1;n<=__N__;n++){await ap(a,await seg(0,n));await ap(b,await seg(1,n));}ms.endOfStream();}
document.getElementById('ov').addEventListener('click',e=>{if(!e.isTrusted)return;e.currentTarget.remove();document.getElementById('v').style.display='';go();});
</script>""".replace("__N__", str(nseg))
        drm = """try{await navigator.requestMediaKeySystemAccess('org.w3.clearkey',[{initDataTypes:['cenc'],videoCapabilities:[{contentType:'video/mp4; codecs="avc1.64001e"'}]}]);}catch(e){}"""
        cls_ref = cls

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(s, *a): pass
            def _send(s, code, body, ctype="text/html; charset=utf-8", hdr=None):
                body = body.encode() if isinstance(body, str) else body
                s.send_response(code); s.send_header("Content-Type", ctype); s.send_header("Content-Length", str(len(body)))
                for k, v in (hdr or {}).items():
                    s.send_header(k, v)
                s.end_headers(); s.wfile.write(body)
            def do_POST(s):
                if s.path == "/token":
                    tok, ck = os.urandom(6).hex(), os.urandom(6).hex(); tokens[ck] = tok
                    return s._send(200, _j.dumps({"token": tok}), "application/json", {"Set-Cookie": f"sid={ck}; Path=/; HttpOnly"})
                s._send(404, "")
            def do_GET(s):
                from urllib.parse import urlparse as _u, parse_qs as _q
                u = _u(s.path); q = _q(u.query)
                ck = dict(p.strip().split("=", 1) for p in (s.headers.get("Cookie") or "").split(";") if "=" in p)
                if u.path == "/rec": return s._send(200, player.replace("__DRM__", ""))
                if u.path == "/drm": return s._send(200, player.replace("__DRM__", drm))
                if u.path == "/seg":
                    r, n, ts, sg = (q.get(k, [""])[0] for k in ("r", "n", "ts", "sig"))
                    want = hmac.new(key, f"r={r}&n={n}&ts={ts}".encode(), hashlib.sha256).hexdigest()
                    if not ts.isdigit() or abs(_t.time() - int(ts)) > 30 or not hmac.compare_digest(want, sg):
                        return s._send(403, "sig")
                    name = f"init-{r}.m4s" if n == "0" else f"c-{r}-{n}.m4s"
                    data = Path(dd, name).read_bytes()
                    return s._send(200, bytes(b ^ 0x5A for b in data), "application/octet-stream")
                if u.path == "/tok":  # 토큰 헤더 + HttpOnly 쿠키가 둘 다 맞아야 영상을 준다
                    return s._send(200, "<title>토큰 페이지</title><video id=v muted></video><script>fetch('/token',{method:'POST'})"
                                   ".then(r=>r.json()).then(j=>fetch('/api/src',{headers:{'X-Auth':j.token}})).then(r=>r.text())"
                                   ".then(t=>{});document.addEventListener('click',()=>{});</script>"
                                   "<script>setTimeout(()=>{fetch('/token',{method:'POST'}).then(r=>r.json()).then(j=>{"
                                   "fetch('/media/v.mp4',{headers:{'X-Auth':j.token,'Range':'bytes=0-'}}).then(r=>r.blob())"
                                   ".then(b=>{const v=document.getElementById('v');v.src=URL.createObjectURL(b);v.play().catch(()=>{});});});},300);</script>")
                if u.path == "/api/src":
                    return s._send(200, "{}", "application/json")
                if u.path == "/media/v.mp4":
                    if tokens.get(ck.get("sid")) != s.headers.get("X-Auth"):
                        return s._send(403, "token")
                    return s._send(200, Path(d, "src.mp4").read_bytes(), "video/mp4")
                if u.path == "/cross":  # 다른 출처 iframe 안 플레이어: 진짜 클릭이어야 재생
                    return s._send(200, f'<title>교차 출처</title><iframe src="http://localhost:{cls_ref.port2}/p" width=640 height=360></iframe>')
                if u.path == "/media/x.mp4":
                    if not (s.headers.get("Referer") or "").startswith(f"http://localhost:{cls_ref.port2}/"):
                        return s._send(403, "referer")
                    return s._send(200, Path(d, "src.mp4").read_bytes(), "video/mp4")
                if u.path == "/p":
                    return s._send(200, '<div id=o style="position:absolute;inset:0;cursor:pointer"></div><video id=v muted width=640 height=360></video>'
                                   f"<script>o.addEventListener('click',e=>{{if(!e.isTrusted)return;o.remove();v.src='http://127.0.0.1:{cls_ref.port}/media/x.mp4';v.play().catch(()=>{{}})}});</script>")
                s._send(404, "")
        subprocess.run([cls.ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10:duration=61",
                        "-c:v", "libx264", "-preset", "ultrafast", "-movflags", "+faststart",
                        os.path.join(d, "main61.mp4")], check=True)
        subprocess.run([cls.ff, "-v", "error", "-y", "-f", "lavfi", "-i", "smptebars=size=160x90:rate=10:duration=3",
                        "-c:v", "libx264", "-preset", "ultrafast", "-movflags", "+faststart",
                        os.path.join(d, "p1.mp4")], check=True)
        _orig_get = H.do_GET
        def _get(s):
            if s.path == "/preroll":
                return s._send(200, "<title>광고 뒤 본 영상</title><video id=v muted autoplay></video><script>"
                               "const v=document.getElementById('v');v.src=['','media','p1.mp4'].join('/');"
                               "v.addEventListener('ended',()=>{v.src=['','media','main61.mp4'].join('/');v.play().catch(()=>{});},{once:true});"
                               "v.play().catch(()=>{});</script>")
            if s.path in ("/media/p1.mp4", "/media/main61.mp4"):
                return s._send(200, Path(d, s.path.rsplit("/", 1)[1]).read_bytes(), "video/mp4")
            return _orig_get(s)
        H.do_GET = _get
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        cls.srv2 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        cls.port, cls.port2 = cls.srv.server_port, cls.srv2.server_port
        for sv in (cls.srv, cls.srv2):
            threading.Thread(target=sv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for sv in (getattr(cls, "srv", None), getattr(cls, "srv2", None)):
            if sv:
                sv.shutdown()
        if cls._saved_env is not None:
            os.environ["VD_NO_SNIFF"] = cls._saved_env

    def setUp(self):
        if not self.browser or not self.ff:
            self.skipTest("브라우저 또는 ffmpeg 없음")
        self.out = tempfile.mkdtemp()
        self.st = core.validate_settings({"out_dir": self.out, "cookies": "none"})

    def _probe(self, f):
        import subprocess
        return subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration",
                               "-of", "csv=p=0", f], capture_output=True, text=True).stdout.split()

    def test_cross_origin_iframe_needs_real_click(self):
        import sniff
        r = sniff.sniff(f"http://127.0.0.1:{self.port}/cross", timeout=25)
        self.assertEqual([i["url"] for i in r["items"]], [f"http://127.0.0.1:{self.port}/media/x.mp4"], r["error"])
        self.assertTrue(r["items"][0]["headers"]["Referer"].startswith(f"http://localhost:{self.port2}/"))

    def test_token_header_and_cookie_replay(self):
        r = core.download_one(f"http://127.0.0.1:{self.port}/tok", self.st)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(len(r.files), 1)
        self.assertAlmostEqual(float(self._probe(r.files[0])[-1]), 6.0, delta=0.2)

    def test_record_signed_obfuscated_segments(self):
        r = core.download_one(f"http://127.0.0.1:{self.port}/rec", self.st)
        self.assertTrue(r.ok, r.message)
        self.assertIn("재생 녹화", r.message)
        self.assertFalse(r.partial, r.message)
        self.assertEqual(Path(r.files[0]).name, "숨긴 플레이어.mp4")
        info = self._probe(r.files[0])
        self.assertEqual(sorted(info[:2]), ["audio", "video"])
        self.assertAlmostEqual(float(info[-1]), 6.0, delta=0.2)
        self.assertEqual([n for n in os.listdir(self.out) if n.startswith(".vd-rec")], [])  # 임시 폴더 정리

    def test_drm_page_is_refused_and_nothing_saved(self):
        r = core.download_one(f"http://127.0.0.1:{self.port}/drm", self.st)
        self.assertFalse(r.ok)
        self.assertEqual(r.category, "drm")
        self.assertEqual(os.listdir(self.out), [])

    def test_preroll_ad_is_skipped(self):
        r = core.download_one(f"http://127.0.0.1:{self.port}/preroll", self.st)
        self.assertTrue(r.ok, r.message)
        self.assertEqual(Path(r.files[0]).name, "광고 뒤 본 영상.mp4")
        self.assertAlmostEqual(float(self._probe(r.files[0])[-1]), 61.0, delta=0.5)

    def test_record_can_be_turned_off(self):
        r = core.download_one(f"http://127.0.0.1:{self.port}/rec", {**self.st, "record_fallback": False})
        self.assertFalse(r.ok)



class TestFailureReport(unittest.TestCase):
    """2.3: 다운로드가 실패하면 원인 분석용 기록 파일을 만든다(비밀은 지움)."""
    def setUp(self):
        import http.server, threading
        self.d = tempfile.mkdtemp()
        self._saved = core.FAILURE_DIR
        core.FAILURE_DIR = Path(self.d) / "failure-logs"
        self.addCleanup(setattr, core, "FAILURE_DIR", self._saved)
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(s, *a): pass
            def do_GET(s):
                body = b"<html><title>empty</title><p>no video here</p></html>"
                s.send_response(200); s.send_header("Content-Type", "text/html"); s.send_header("Content-Length", str(len(body)))
                s.end_headers(); s.wfile.write(body)
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_port}"

    def test_failure_writes_redacted_report(self):
        st = core.validate_settings({"out_dir": self.d + "/out", "cookies": "none",
                                     "req_headers": {"X-Auth": "SECRETHEADERVALUE"}})
        r = core.download_one(self.base + "/page?token=SECRETTOKEN123456789", st)
        self.assertFalse(r.ok)
        self.assertTrue(r.log_file and os.path.isfile(r.log_file), r.log_file)
        text = Path(r.log_file).read_text(encoding="utf-8-sig")
        for sec in ("실패 기록", "== 환경 ==", "== 진행 기록 ==", "X-Auth", "token=***"):
            self.assertIn(sec, text)
        self.assertNotIn("SECRET", text)
        self.assertIn("[yt-dlp", text)  # yt-dlp가 어디서 멈췄는지도 남는다
        if os.name == "posix":
            self.assertEqual(os.stat(r.log_file).st_mode & 0o777, 0o600)

    def test_success_and_cancel_write_nothing_and_keep_cap(self):
        r = core.download_one(self.base + "/page", core.validate_settings({"out_dir": self.d + "/out"}),
                              cancel_flag=lambda: True)
        self.assertTrue(r.cancelled or not r.log_file)
        self.assertFalse(r.log_file)
        core.FAILURE_DIR.mkdir(parents=True, exist_ok=True)
        for i in range(core.FAILURE_KEEP + 5):
            p = core.FAILURE_DIR / f"old{i}.txt"
            p.write_text("x"); os.utime(p, (1000 + i, 1000 + i))
        core._TRACE.lines, core._TRACE.notes = ["a"], []
        try:
            fp = core.write_failure_report("https://a.com/v", {}, core.DownloadResult(False, "x"))
        finally:
            core._TRACE.lines = core._TRACE.notes = None
        names = {p.name for p in core.FAILURE_DIR.glob("*.txt")}
        self.assertEqual(len(names), core.FAILURE_KEEP)
        self.assertIn(Path(fp).name, names)
        self.assertNotIn("old0.txt", names)



class TestBrowserLaunchFallback(unittest.TestCase):
    """2.3.1: 첫 브라우저가 바로 꺼지면 다른 방식·다른 브라우저로, 실패 이유(종료 코드·출력)는 기록에."""
    def setUp(self):
        if os.name != "posix":
            self.skipTest("가짜 브라우저 스크립트는 posix에서만")
        self.fake = os.path.join(tempfile.mkdtemp(), "fakeedge")
        Path(self.fake).write_text("#!/bin/sh\necho 'FATAL: fake browser refused' >&2\nexit 21\n")
        os.chmod(self.fake, 0o755)

    def test_failure_reason_is_recorded(self):
        import sniff
        saved = os.environ.pop("VD_NO_SNIFF", None)
        self.addCleanup(lambda: saved is not None and os.environ.__setitem__("VD_NO_SNIFF", saved))
        r = sniff.sniff("http://127.0.0.1:9/", browser=self.fake, timeout=5)
        self.assertIn("종료 코드 21", r["error"])
        self.assertIn("fake browser refused", r["error"])
        self.assertIn("headless=old", r["error"])  # 예전 headless 방식으로도 한 번 더 시도

    def test_falls_back_to_next_browser(self):
        import sniff
        saved = os.environ.pop("VD_NO_SNIFF", None)
        self.addCleanup(lambda: saved is not None and os.environ.__setitem__("VD_NO_SNIFF", saved))
        os.environ["VD_BROWSER"] = self.fake
        self.addCleanup(os.environ.pop, "VD_BROWSER", None)
        cands = sniff.find_browsers()
        self.assertEqual(cands[0], self.fake)
        if len(cands) < 2:
            self.skipTest("실제 브라우저 없음")
        logs = []
        res = {}
        br = sniff._launch(res, None, log=logs.append)
        self.assertIsNotNone(br, res.get("error"))
        try:
            self.assertNotEqual(br.exe, self.fake)
            self.assertTrue(any("성공" in m for m in logs))
        finally:
            br.close()

    def test_generic_page_without_video_message(self):
        cat, msg = core._match_error("ERROR: [generic] 949564: No video formats found!; please report this issue")
        self.assertEqual(cat, "not_found")
        self.assertNotIn("파일 종류", msg)
        self.assertEqual(core._match_error("ERROR: [youtube] x: Requested format is not available")[0], "format")



class TestFfmpegFirstRun(unittest.TestCase):
    """2.3.2: exe에 ffmpeg를 넣지 않고 처음 실행 때 한 번 받는다(해시 검증, 반쯤 깨진 설치 없음)."""
    def setUp(self):
        import ffmpeg_fetch, zipfile, io, hashlib, http.server, threading
        self.ff = ffmpeg_fetch
        self.d = tempfile.mkdtemp()
        self._app = core.APP_DIR
        core.APP_DIR = Path(self.d) / "app"
        self.addCleanup(setattr, core, "APP_DIR", self._app)
        big = b"MZ" + b"\0" * (11 * 1024 * 1024)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("ffmpeg-master-latest-win64-lgpl/bin/ffmpeg.exe", big)
            z.writestr("ffmpeg-master-latest-win64-lgpl/bin/ffprobe.exe", big)
            z.writestr("ffmpeg-master-latest-win64-lgpl/LICENSE.txt", "LGPL")
        self.zip = buf.getvalue()
        self.sums = f"{hashlib.sha256(self.zip).hexdigest()}  {ffmpeg_fetch.ZIP}\n"
        outer = self
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(s, *a): pass
            def do_GET(s):
                body = outer.sums.encode() if s.path.endswith("checksums.sha256") else outer.zip
                s.send_response(200); s.send_header("Content-Length", str(len(body))); s.end_headers()
                s.wfile.write(body)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_port}/"
        import urllib.request
        def _open(url, proxy, cancel_flag):
            return urllib.request.urlopen(url.replace(ffmpeg_fetch.BASE, base), timeout=10)
        saved = ffmpeg_fetch._open
        ffmpeg_fetch._open = _open
        self.addCleanup(setattr, ffmpeg_fetch, "_open", saved)

    def test_installs_verified_build(self):
        prog = []
        ok, msg = self.ff.ensure(force=True, on_progress=lambda g, t: prog.append((g, t)))
        self.assertTrue(ok, msg)
        d = self.ff.target_dir()
        self.assertTrue(self.ff.installed())
        self.assertEqual(sorted(p.name for p in d.iterdir()),
                         ["FFMPEG-NOTICE.txt", "LICENSE.txt", "ffmpeg.exe", "ffprobe.exe"])
        self.assertEqual([p.name for p in d.parent.iterdir() if "download" in p.name or "new" in p.name], [])
        self.assertFalse(self.ff.busy())

    def test_hash_mismatch_installs_nothing(self):
        self.sums = "0" * 64 + f"  {self.ff.ZIP}\n"
        ok, msg = self.ff.ensure(force=True)
        self.assertFalse(ok)
        self.assertIn("해시", msg)
        self.assertFalse(self.ff.target_dir().exists())
        self.assertEqual(list(core.APP_DIR.iterdir()), [])  # 받다 만 파일도 남지 않음

    def test_missing_binaries_and_cancel(self):
        import zipfile, io, hashlib
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("x/bin/ffmpeg.exe", b"MZ" + b"\0" * 100)
        self.zip = buf.getvalue()
        self.sums = f"{hashlib.sha256(self.zip).hexdigest()}  {self.ff.ZIP}\n"
        ok, msg = self.ff.ensure(force=True)
        self.assertFalse(ok)
        self.assertFalse(self.ff.installed())
        ok, msg = self.ff.ensure(force=True, cancel_flag=lambda: True)
        self.assertEqual((ok, msg), (False, "취소됨"))

    def test_wait_and_needed(self):
        self.assertTrue(self.ff.wait())  # 받는 중이 아니면 바로 통과
        self.ff._busy.set()
        try:
            self.assertFalse(self.ff.wait(cancel_flag=lambda: True))
        finally:
            self.ff._busy.clear()
        import sys as _sys
        if _sys.platform != "win32":
            self.assertFalse(self.ff.needed())  # 윈도우가 아니면 받지 않는다



class TestPrerollAds(unittest.TestCase):
    """2.3.2: 본 영상 앞 광고(프리롤)를 받지 않는다."""
    def test_ad_url_rules(self):
        import sniff
        for u in ("https://pubads.g.doubleclick.net/x.mp4", "https://cdn.site.com/ads/preroll.mp4",
                  "https://a.com/vast/123.mp4", "https://imasdk.googleapis.com/js/x.mp4",
                  "https://s.magsrv.com/v.mp4", "https://a.com/v.mp4?ad_tag=1"):
            self.assertTrue(sniff._AD_URL.search(u), u)
        for u in ("https://cdn.site.com/videos/720/index.m3u8", "https://a.com/download/movie.mp4",
                  "https://a.com/headline/clip.mp4", "https://a.com/v/upload_ad.m3u8x"):
            self.assertFalse(sniff._AD_URL.search(u), u)

    def _watch(self):
        import sniff, types
        w = sniff._Watch(types.SimpleNamespace(cdp=None, alive=lambda: False), "sniff")
        return w

    def test_short_video_ranked_after_main_and_flagged(self):
        w = self._watch()
        w._add("https://a.com/media/p1.mp4", "file", "video/mp4", 900000, "s", "r1", "network", 200)
        w._add("https://a.com/v/main.m3u8", "manifest", "application/vnd.apple.mpegurl", None, "s", "r2", "network", 200)
        self.assertTrue(w.has_main())                    # 길이를 모르면 본 영상일 수 있다
        w._on_bind('{"t":"p","v":"a:1","cur":1,"dur":3.0,"ended":false,"paused":false,"blob":false,"src":"https://a.com/media/p1.mp4"}')
        w._on_body(("s", "r2", "https://a.com/v/main.m3u8", "application/vnd.apple.mpegurl"),
                   {"result": {"body": "#EXTM3U\n" + "#EXTINF:10.0,\ns.ts\n" * 12 + "#EXT-X-ENDLIST\n"}})
        res = {}
        w.finish(res)
        self.assertEqual([(i["url"].rsplit("/", 1)[-1], i["ad"], i["duration"]) for i in res["items"]],
                         [("main.m3u8", False, 120.0), ("p1.mp4", True, 3.0)])

    def test_only_short_video_is_not_main(self):
        w = self._watch()
        w._add("https://a.com/media/p1.mp4", "file", "video/mp4", None, "s", "r1", "network", 200)
        w._on_bind('{"t":"p","v":"a:1","cur":1,"dur":3.0,"ended":false,"paused":false,"blob":false,"src":"https://a.com/media/p1.mp4"}')
        self.assertFalse(w.has_main())                   # 광고가 끝나고 본 영상이 나올 때까지 더 기다린다
        w.ad_urls.add("https://a.com/v/main.mp4")
        self.assertTrue(w.is_ad("https://a.com/v/main.mp4?x=1"))  # VAST에 적힌 주소

    def test_vast_media_files_marked(self):
        w = self._watch()
        w._on_body(("s", "r", "https://a.com/vast", "application/xml"), {"result": {"body":
                   '<?xml version="1.0"?><VAST version="3.0"><Ad><InLine><Creatives><Creative><Linear><MediaFiles>'
                   '<MediaFile type="video/mp4"><![CDATA[https://cdn.x.com/c/77.mp4?t=1]]></MediaFile>'
                   '</MediaFiles></Linear></Creative></Creatives></InLine></Ad></VAST>'}})
        self.assertIn("https://cdn.x.com/c/77.mp4", w.ad_urls)
        self.assertTrue(w.is_ad("https://cdn.x.com/c/77.mp4"))

    def test_sniff_download_skips_ads(self):
        res = {"items": [{"url": "https://cdn.a.com/ads/pre.mp4", "kind": "file", "ad": True, "duration": 3.0}],
               "title": "t", "cookies": [], "final_url": "https://a.com/p", "recordable": False}
        items, note = core._sniff_items("https://a.com/p", {**res, "items": res["items"] + [
            {"url": "https://cdn.a.com/v/main.m3u8", "kind": "manifest", "duration": 600.0}]})
        self.assertEqual([i["ad"] for i in items], [False, True])  # 찾기 목록: 광고는 맨 뒤
        self.assertEqual(items[0]["duration"], 600.0)



class TestGluedUrls(unittest.TestCase):
    """2.3.2: 띄어쓰기 없이 이어 붙은 주소 나누기 (사용자 실패 기록: 같은 주소가 두 번 붙음)."""
    def test_split_and_keep(self):
        self.assertEqual(core.split_urls("https://a.com/video/1/x/https://a.com/video/1/x/"),
                         ["https://a.com/video/1/x/"])  # 같은 주소 두 번 → 하나
        self.assertEqual(core.split_urls("https://a.com/v/1https://b.com/v/2"),
                         ["https://a.com/v/1", "https://b.com/v/2"])
        self.assertEqual(core.split_urls("https://a.com/v/1/https://a.com/v/2"),
                         ["https://a.com/v/1/", "https://a.com/v/2"])
        for keep in ("https://a.com/r?u=https://b.com/v.mp4",
                     "https://web.archive.org/web/20200101000000/https://example.com/v",
                     "https://a.com/p#https://b.com/x"):
            self.assertEqual(core.split_urls(keep), [keep])


class TestV24Music(unittest.TestCase):
    """2.4: 음악 탭(음원만 추출) 설정과 yt-dlp 옵션."""
    def test_job_settings_for_mode(self):
        base = core.validate_settings({"out_dir": "/tmp/v", "music_dir": "/tmp/m", "format": "webm",
                                       "mode": "music", "music_format": "m4a", "audio_quality": "256",
                                       "music_cover": False, "music_tags": True, "subtitles": True})
        m = core.job_settings_for_mode(base)
        self.assertTrue(m["audio_only"]); self.assertEqual(m["format"], "m4a")
        self.assertEqual(os.path.normpath(m["out_dir"]), os.path.normpath(os.path.abspath("/tmp/m")))
        self.assertFalse(m["embed_cover"]); self.assertTrue(m["add_metadata"]); self.assertFalse(m["subtitles"])
        v = core.job_settings_for_mode({**base, "mode": "video"})
        self.assertFalse(v["audio_only"]); self.assertEqual(v["format"], "webm")
        self.assertEqual(os.path.normpath(v["out_dir"]), os.path.normpath(os.path.abspath("/tmp/v")))
        # 영상 탭인데 저장된 형식이 음원이면 mp4로
        self.assertEqual(core.job_settings_for_mode({**base, "mode": "video", "format": "mp3"})["format"], "mp4")
        # 음악 폴더를 안 정했으면 기본 음악 폴더
        self.assertEqual(core.job_settings_for_mode({**base, "music_dir": ""})["out_dir"], str(core.DEFAULT_MUSIC_OUT))

    def test_old_audio_only_settings_move_to_music_tab(self):
        s = core.validate_settings({"audio_only": True, "format": "m4a"})
        self.assertEqual(s["mode"], "music"); self.assertEqual(s["music_format"], "m4a")
        self.assertEqual(core.validate_settings({"format": "mp4"})["mode"], "video")
        # 이미 탭을 고른 설정은 건드리지 않는다
        self.assertEqual(core.validate_settings({"audio_only": True, "mode": "video"})["mode"], "video")
        self.assertEqual(core.validate_settings({"mode": "음악"})["mode"], "video")
        self.assertEqual(core.validate_settings({"music_format": "aac", "audio_quality": "999"})["music_format"], "mp3")

    def _pps(self, **kw):
        st = core.job_settings_for_mode(core.validate_settings({"mode": "music", "cookies": "none", **kw}))
        opts = {}
        core._apply_format_opts(opts, st, "/usr/bin/ffmpeg")
        return opts, {p["key"]: p for p in opts.get("postprocessors", [])}

    def test_audio_postprocessors(self):
        opts, pp = self._pps(music_format="mp3", audio_quality="320")
        self.assertEqual(pp["FFmpegExtractAudio"]["preferredcodec"], "mp3")
        self.assertEqual(pp["FFmpegExtractAudio"]["preferredquality"], "320")
        self.assertIn("FFmpegMetadata", pp)  # 곡 정보 기본 켜짐
        self.assertIn("EmbedThumbnail", pp); self.assertTrue(opts.get("writethumbnail"))
        _, pp = self._pps(music_format="m4a", audio_quality="best")
        self.assertEqual(pp["FFmpegExtractAudio"]["preferredquality"], "0")
        _, pp = self._pps(music_format="flac", audio_quality="128")
        self.assertNotIn("preferredquality", pp["FFmpegExtractAudio"])  # 무손실은 비트레이트 없음
        opts, pp = self._pps(music_format="wav")
        self.assertNotIn("EmbedThumbnail", pp)  # WAV는 커버를 못 넣는다
        opts, pp = self._pps(music_format="mp3", music_cover=False, music_tags=False)
        self.assertNotIn("EmbedThumbnail", pp); self.assertNotIn("FFmpegMetadata", pp)
        self.assertFalse(opts.get("writethumbnail"))
        _o = {}
        core._apply_format_opts(_o, core.validate_settings({"format": "opus", "audio_only": True}), None)
        self.assertTrue(core.format_selector("최고화질", True, True, "opus").startswith("bestaudio[acodec^=opus]"))

    def test_opus_cover_needs_mutagen(self):
        from unittest import mock
        with mock.patch.object(core, "_has_mutagen", return_value=False):
            opts, pp = self._pps(music_format="opus")
            self.assertNotIn("EmbedThumbnail", pp)  # 없으면 실패 대신 커버 없이 저장
            opts, pp = self._pps(music_format="mp3")
            self.assertIn("EmbedThumbnail", pp)  # mp3는 ffmpeg로 넣는다
        with mock.patch.object(core, "_has_mutagen", return_value=True):
            _, pp = self._pps(music_format="opus")
            self.assertIn("EmbedThumbnail", pp)
        with mock.patch.object(core, "_has_mutagen", return_value=False), \
                mock.patch.object(core, "_probe_beside", return_value=False):
            _, pp = self._pps(music_format="m4a")
            self.assertNotIn("EmbedThumbnail", pp)  # m4a는 mutagen이나 ffprobe 중 하나는 있어야
        with mock.patch.object(core, "_has_mutagen", return_value=False), \
                mock.patch.object(core, "_probe_beside", return_value=True):
            _, pp = self._pps(music_format="m4a")
            self.assertIn("EmbedThumbnail", pp)


class TestV24Trash(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "윈도우 휴지통은 셸 API")
    def test_move_to_trash_freedesktop(self):
        d = tempfile.mkdtemp()
        old = os.environ.get("XDG_DATA_HOME")
        os.environ["XDG_DATA_HOME"] = str(Path(d) / "share")
        self.addCleanup(lambda: os.environ.pop("XDG_DATA_HOME") if old is None else os.environ.__setitem__("XDG_DATA_HOME", old))
        a = Path(d) / "노래.mp3"; a.write_bytes(b"x")
        b = Path(d) / "sub"; b.mkdir(); b2 = b / "노래.mp3"; b2.write_bytes(b"y")
        moved, failed = core.move_to_trash([str(a), str(b2), str(a), str(Path(d) / "없음.mp4")])
        self.assertEqual((moved, failed), (2, []))
        self.assertFalse(a.exists()); self.assertFalse(b2.exists())
        files = sorted(p.name for p in (Path(d) / "share" / "Trash" / "files").iterdir())
        self.assertEqual(files, ["노래 (2).mp3", "노래.mp3"])  # 같은 이름은 번호를 붙여 덮어쓰지 않는다
        info = (Path(d) / "share" / "Trash" / "info" / "노래.mp3.trashinfo").read_text(encoding="utf-8")
        self.assertIn("Path=", info); self.assertIn("DeletionDate=", info)
        self.assertEqual(core.move_to_trash([]), (0, []))


class TestV24AutoFind(unittest.TestCase):
    """2.4: 받기에 실패하면 사이트에서 영상 찾기를 자동으로 돌려 대표 영상을 받는다."""
    def setUp(self):
        from unittest import mock
        self.d = tempfile.mkdtemp()
        p = mock.patch.object(core, "FAILURE_DIR", Path(self.d) / "fl"); p.start(); self.addCleanup(p.stop)
        os.environ["VD_NO_SNIFF"] = "1"
        self.calls = []
        def core_dl(url, settings, *a, **k):
            self.calls.append((url, settings.get("referer"), settings.get("title_hint")))
            if url.endswith(".m3u8"):
                return core.DownloadResult(True, "완료: 페이지 영상")
            return core.DownloadResult(False, "연결이 끊겼습니다 (10054)", category=self.cat)
        self.scans = []
        def scan(url, settings, **k):
            self.scans.append((url, k.get("deep")))
            return ([{"url": "https://ads.example/vast/preroll.mp4", "title": "광고", "ad": True},
                     {"url": "https://cdn.example/v/index.m3u8", "title": "본 영상", "referer": url,
                      "save_title": "페이지 제목", "extra": {"req_headers": {"Origin": "https://site.example"}}}], "")
        for name, fn in (("_download_one_core", core_dl), ("scan_page", scan)):
            p = mock.patch.object(core, name, side_effect=fn); p.start(); self.addCleanup(p.stop)
        self.cat = "network"

    def test_failure_falls_back_to_page_scan(self):
        st = core.validate_settings({"out_dir": self.d, "cookies": "none"})
        r = core.download_one("https://site.example/watch/1", st)
        self.assertTrue(r.ok, r.message)
        self.assertIn("자동으로 사이트에서 찾아 받음", r.message)
        self.assertEqual(self.scans, [("https://site.example/watch/1", "auto")])
        self.assertEqual(self.calls[-1], ("https://cdn.example/v/index.m3u8", "https://site.example/watch/1", "페이지 제목"))
        self.assertFalse(any("ads.example" in c[0] for c in self.calls))  # 광고는 받지 않는다

    def test_auto_find_can_be_turned_off(self):
        st = core.validate_settings({"out_dir": self.d, "cookies": "none", "auto_find": False})
        r = core.download_one("https://site.example/watch/2", st)
        self.assertFalse(r.ok); self.assertEqual(self.scans, [])

    def test_hard_refusals_do_not_scan(self):
        for cat in ("drm", "private", "disk", "rate_limited"):
            self.cat, self.scans = cat, []
            r = core.download_one("https://site.example/watch/3", core.validate_settings({"out_dir": self.d}))
            self.assertFalse(r.ok); self.assertEqual(self.scans, [], cat)

    def test_direct_media_url_does_not_scan(self):
        r = core.download_one("https://cdn.example/file.mp4", core.validate_settings({"out_dir": self.d}))
        self.assertFalse(r.ok); self.assertEqual(self.scans, [])

    def test_nothing_found_keeps_original_message(self):
        from unittest import mock
        with mock.patch.object(core, "scan_page", return_value=([], "못 찾음")):
            r = core.download_one("https://site.example/watch/4", core.validate_settings({"out_dir": self.d}))
        self.assertFalse(r.ok); self.assertIn("10054", r.message)
        self.assertTrue(r.log_file and "자동 영상 찾기" in Path(r.log_file).read_text(encoding="utf-8-sig"))


def _tk_root():
    try:
        import tkinter as tk
        r = tk.Tk(); r.withdraw()
        return r
    except Exception as e:
        raise unittest.SkipTest(f"화면 없음: {e}")


class TestV24Widgets(unittest.TestCase):
    """2.4: 둥근 버튼·드롭다운·체크박스·탭 막대가 tk 위젯처럼 동작한다."""
    def setUp(self):
        self.root = _tk_root(); self.addCleanup(self.root.destroy)

    def test_round_button(self):
        import widgets
        hits = []
        b = widgets.RoundButton(self.root, "받기", lambda: hits.append(1))
        b.invoke(); self.assertEqual(hits, [1])
        b.config(state="disabled"); b.invoke(); self.assertEqual(hits, [1])
        self.assertEqual(str(b.cget("state")), "disabled")
        b.config(text="다시 받기", state="normal"); self.assertEqual(b.cget("text"), "다시 받기")
        b["text"] = "x"; self.assertEqual(b["text"], "x")

    def test_dropdown_and_checkbox(self):
        import widgets, tkinter as tk
        got = []
        d = widgets.Dropdown(self.root, ["mp3", "m4a", "flac"], labels={"flac": "FLAC (무손실)"})
        d.pack(); self.root.deiconify(); self.root.update()
        d.bind("<<ComboboxSelected>>", lambda e: got.append(d.get()))
        d.set("flac"); self.assertEqual(d.get(), "flac"); self.assertIn("FLAC", d.cget("text"))
        d.current(1); self.assertEqual(d.get(), "m4a")
        d._choose("mp3"); self.root.update(); self.assertEqual(got, ["mp3"])
        d.config(values=["a", "b"]); self.assertEqual(d.cget("values"), ("a", "b")); self.assertEqual(d.get(), "a")
        d.config(state="disabled"); self.assertEqual(d.cget("state"), "disabled")
        d.config(state="readonly"); self.assertEqual(d.cget("state"), "readonly")
        v = tk.BooleanVar(master=self.root, value=False)
        c = widgets.CheckBox(self.root, "앨범 커버", v)
        c.invoke(); self.assertTrue(v.get())
        c.config(state="disabled"); c.invoke(); self.assertTrue(v.get())

    def test_tabbar_and_segmented(self):
        import widgets
        sel = []
        t = widgets.TabBar(self.root, [("all", "전체"), ("done", "완료")], sel.append, font=("TkDefaultFont", 10),
                           font_sel=("TkDefaultFont", 10, "bold"), panel="#222", fg="#fff", muted="#999",
                           hover="#333", border="#444", accent="#6c5ce7")
        t.set_counts({"done": 3}); t.select("done", notify=True)
        self.assertEqual((t.selected(), sel), ("done", ["done"]))
        t._step(1); self.assertEqual(t.selected(), "all")
        s = widgets.Segmented(self.root, [("video", "영상"), ("music", "음악")], sel.append, font=("TkDefaultFont", 10),
                              track="#222", fg="#fff", muted="#999", accent="#6c5ce7")
        s.select("music", notify=True); self.assertEqual((s.get(), sel[-1]), ("music", "music"))

    def test_pretendard_font_files(self):
        import widgets
        names = sorted(p.name for p in widgets.font_dir().glob("Pretendard-*.ttf"))
        self.assertEqual(names, ["Pretendard-Bold.ttf", "Pretendard-Regular.ttf", "Pretendard-SemiBold.ttf"])
        self.assertTrue((widgets.font_dir() / "OFL.txt").is_file())
        fam, semi, ok = widgets.pick_fonts(self.root)
        self.assertTrue(fam)


class TestV24Gui(unittest.TestCase):
    """2.4 화면: 음악 탭·저장 위치·목록 탭별 버튼·완료 파일 삭제."""
    def setUp(self):
        from unittest import mock
        try:
            import tkinter as tk
            tk.Tk().destroy()
        except Exception as e:
            self.skipTest(f"화면 없음: {e}")
        self.home = tempfile.mkdtemp()
        for name, val in (("SETTINGS_FILE", Path(self.home) / "settings.json"),):
            p = mock.patch.object(core, name, val); p.start(); self.addCleanup(p.stop)
        import gui
        p = mock.patch.object(gui.App, "_welcome", lambda self: None); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(gui.App, "_ffmpeg_first_run", lambda self: None); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(gui.App, "_startup_update_checks", lambda self: None); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(gui.App, "_restore_queue", lambda self: None); p.start(); self.addCleanup(p.stop)
        self.app = gui.App(); self.app.withdraw()
        self.addCleanup(lambda: (setattr(self.app, "_closed", True), self.app.destroy()))
        self.app.update()

    def test_music_mode_job_settings(self):
        from unittest import mock
        app = self.app
        app._set_mode("music"); app.mfmt.set("flac")
        with mock.patch("gui.filedialog.askdirectory", return_value=str(Path(self.home) / "music")):
            app.change_folder()  # 음악 탭에서 바꾸면 음악 폴더만 바뀐다
        st = app.collect_settings()
        self.assertTrue(st["audio_only"]); self.assertEqual(st["format"], "flac")
        self.assertEqual(os.path.normpath(st["out_dir"]), os.path.normpath(str(Path(self.home) / "music")))
        self.assertEqual(app._dl_btn.cget("text"), "음원 받기")
        self.assertIn("music", app._folder_text()); self.assertNotIn(self.home, app._folder_text())
        app._set_mode("video")
        st = app.collect_settings()
        self.assertFalse(st["audio_only"]); self.assertIn(st["format"], core.VIDEO_FORMATS)
        self.assertNotEqual(st["out_dir"], str(Path(self.home) / "music"))
        # 저장 설정 자체의 영상 폴더는 음악 폴더로 바뀌지 않는다
        self.assertNotEqual(core.load_settings().get("out_dir"), str(Path(self.home) / "music"))

    def test_tab_actions_follow_selected_tab(self):
        app = self.app
        shown = lambda: {w.cget("text") for w in app._srow.pack_slaves() + app._srowb.pack_slaves()
                         if hasattr(w, "invoke")}
        app._tabbar.select("done", notify=True); app.update()
        self.assertTrue({"폴더 열기", "완료 파일 삭제", "완료 목록 지우기"} <= shown())
        app._tabbar.select("failed", notify=True); app.update()
        self.assertTrue({"실패 모두 다시 받기", "실패 목록 지우기"} <= shown())
        app._tabbar.select("queued", notify=True); app.update()
        self.assertTrue({"순서 편집", "대기열 비우기"} <= shown())

    def test_delete_done_files_moves_to_trash(self):
        from unittest import mock
        app = self.app
        f = Path(self.home) / "v.mp4"; f.write_bytes(b"x")
        app._recent_add("https://e.com/v", {"out_dir": self.home}, "ok", "완료", title="v", files=[str(f)])
        app._recent_add("https://e.com/w", {"out_dir": self.home}, "failed", "실패", title="w")
        app._render_cards(force=True)
        self.assertEqual(str(app._b_del_done.cget("state")), "normal")
        with mock.patch("gui.messagebox.askyesno", return_value=True), \
                mock.patch("core.move_to_trash", return_value=(1, [])) as mt:
            app._delete_done_files()
        mt.assert_called_once_with([str(f)])
        self.assertEqual([r["state"] for r in app._recent], ["failed"])  # 완료 카드만 지움
        self.assertEqual(str(app._b_del_done.cget("state")), "disabled")

    def test_search_filters_cards(self):
        app = self.app
        app._recent_add("https://e.com/a", {}, "ok", "완료", title="고양이 영상")
        app._recent_add("https://e.com/b", {}, "ok", "완료", title="강아지 노래")
        app._search_var.set("강아지"); app.update()
        titles = [c["title"].cget("text") for k, c in app._cards.items() if c["frame"].winfo_manager()]
        self.assertEqual(titles, ["강아지 노래"])
        app._search_var.set(""); app.update()

    def test_queue_card_reorder(self):
        import threading
        app = self.app
        app.jobs.set_paused(True)
        for i in range(3):
            app.jobs.put(f"https://e.com/q{i}", app.collect_settings(), threading.Event()); app.pending += 1
        ids = [it["id"] for it in app.jobs.snapshot()]
        app._card_move(ids[2], -1)
        self.assertEqual([it["id"] for it in app.jobs.snapshot()], [ids[0], ids[2], ids[1]])
        app._card_move(ids[0], 10 ** 6)
        self.assertEqual([it["id"] for it in app.jobs.snapshot()][-1], ids[0])
        app._sync_resume_btn()
        self.assertEqual(app.resume_btn.cget("text"), "대기열 다시 시작")


class TestV242Theme(unittest.TestCase):
    """2.4.2: 밝게(기본)/어둡게 테마 × 포인트 색, 설정에서 바꾸면 창을 닫지 않고 다시 그림."""
    def test_settings_validate(self):
        s = core.validate_settings({})
        self.assertEqual((s["theme"], s["accent"]), ("light", "blue"))
        s = core.validate_settings({"theme": "dark", "accent": "teal"})
        self.assertEqual((s["theme"], s["accent"]), ("dark", "teal"))
        s = core.validate_settings({"theme": "neon", "accent": "#ff0000"})
        self.assertEqual((s["theme"], s["accent"]), ("light", "blue"))

    def test_apply_theme_palette(self):
        try:
            import gui
        except Exception as e:
            self.skipTest(f"gui 불러오기 실패: {e}")
        self.addCleanup(gui.apply_theme, "light", "blue")
        gui.apply_theme("dark", "purple")
        self.assertEqual((gui.THEME, gui.ACCENT, gui.BG), ("dark", "#6c5ce7", gui.THEMES["dark"]["BG"]))
        dark_focus = gui.FOCUS
        gui.apply_theme("light", "orange")
        self.assertEqual((gui.THEME, gui.ACCENT, gui.BG), ("light", "#e8710a", gui.THEMES["light"]["BG"]))
        self.assertEqual(gui.STATE_COLORS["active"], gui.PROG)
        import widgets
        self.assertEqual(widgets.FOCUS, gui.FOCUS)
        self.assertNotEqual(dark_focus, gui.FOCUS)
        gui.apply_theme("없는테마", "없는색")  # 이상한 값은 밝게·파랑
        self.assertEqual((gui.THEME, gui.ACCENT), ("light", "#2f6fed"))
        # 두 테마 모두 같은 색 이름을 가진다 (한쪽에만 있으면 바꿀 때 옛 색이 남는다)
        self.assertEqual(set(gui.THEMES["light"]), set(gui.THEMES["dark"]))
        # 글자와 바탕 대비 (WCAG 4.5:1 이상)
        def lum(c):
            r, g, b = (int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))
            f = lambda x: x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
            return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)
        def ratio(a, b):
            la, lb = sorted((lum(a), lum(b)), reverse=True)
            return (la + 0.05) / (lb + 0.05)
        for t in ("light", "dark"):
            p = gui.THEMES[t]
            self.assertGreaterEqual(ratio(p["FG"], p["CARD"]), 7, t)
            self.assertGreaterEqual(ratio(p["MUTED"], p["CARD"]), 4.5, t)
        for k, (_, col) in gui.ACCENTS.items():  # 포인트 색 버튼의 흰 글자
            self.assertGreaterEqual(ratio("#ffffff", col), 3.0, k)

    def test_live_rebuild_keeps_list_and_input(self):
        from unittest import mock
        try:
            import tkinter as tk
            tk.Tk().destroy()
        except Exception as e:
            self.skipTest(f"화면 없음: {e}")
        import gui
        home = tempfile.mkdtemp()
        for name, val in (("SETTINGS_FILE", Path(home) / "settings.json"),):
            p = mock.patch.object(core, name, val); p.start(); self.addCleanup(p.stop)
        for meth in ("_welcome", "_ffmpeg_first_run", "_startup_update_checks", "_restore_queue"):
            p = mock.patch.object(gui.App, meth, lambda self, *a, **k: None); p.start(); self.addCleanup(p.stop)
        self.addCleanup(gui.apply_theme, "light", "blue")
        app = gui.App(); app.withdraw()
        self.addCleanup(lambda: (setattr(app, "_closed", True), app.destroy()))
        self.assertEqual(gui.THEME, "light")
        app._recent_add("https://e.com/a", {}, "ok", "완료", title="고양이")
        app._recent_add("https://e.com/b", {}, "failed", "실패", title="강아지")
        app._url_var.set("https://e.com/new")
        app._tabbar.select("failed", notify=True)
        app.write("기록 한 줄")
        old_card = app._input_card
        gui.apply_theme("dark", "teal"); app._rebuild_ui(); app.update()
        self.assertFalse(old_card.winfo_exists())
        self.assertEqual(app._input_card.cget("bg"), gui.THEMES["dark"]["CARD"])
        self.assertEqual([r["title"] for r in app._recent], ["고양이", "강아지"])
        self.assertEqual(app._url_var.get(), "https://e.com/new")
        self.assertEqual(app._tabbar.selected(), "failed")
        self.assertIn("기록 한 줄", app.logbox.get("1.0", "end"))
        self.assertEqual(app._dl_btn.cget("bg"), "#0f9a8c")
        self.assertEqual(len([w for w in app.winfo_children() if isinstance(w, tk.Menu)]), 1)  # 메뉴는 하나만


class TestV25Bridge(unittest.TestCase):
    """2.5: 브라우저 연동 - 우리 확장(Origin)과 같은 PC 토큰만 받고, 웹페이지·외부 Host는 거절."""
    def setUp(self):
        import bridge
        from unittest import mock
        self.bridge = bridge
        self.home = tempfile.mkdtemp()
        p = mock.patch.object(bridge, "info_path", lambda: Path(self.home) / "bridge.json"); p.start(); self.addCleanup(p.stop)
        self.jobs, self.shown = [], []
        self.b = bridge.Bridge(lambda job: (self.jobs.append(job), {"message": "ok"})[1], version="1.2.3",
                               on_show=lambda: self.shown.append(1))
        # 실제 포트와 겹치지 않게 테스트용 포트
        self.assertTrue(self.b.start(ports=(47391, 47392, 47393)), self.b.error)
        self.addCleanup(self.b.stop)
        self.ext = f"chrome-extension://{bridge.EXT_ID}"

    def req(self, method, path, body=None, headers=None, host=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.b.port, timeout=5)
        h = {"Host": host or f"127.0.0.1:{self.b.port}"}
        h.update(headers or {})
        data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
        if data is not None:
            h.setdefault("Content-Type", "application/json")
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = r.read()
        c.close()
        try:
            return r.status, json.loads(out or b"{}"), r.getheader("Access-Control-Allow-Origin")
        except ValueError:
            return r.status, {}, r.getheader("Access-Control-Allow-Origin")

    def test_extension_id_matches_manifest_key(self):
        m = json.loads(Path("browser-extension/manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m["key"], self.bridge.EXT_PUBLIC_KEY)
        self.assertEqual(self.bridge.extension_id_from_key(m["key"]), self.bridge.EXT_ID)
        self.assertEqual(m["manifest_version"], 3)
        for f in ("background.js", "popup.html", "popup.js", "popup.css", "icons/icon128.png"):
            self.assertTrue((Path("browser-extension") / f).is_file(), f)
        # 확장 포트 목록과 앱 포트 목록이 같아야 서로 찾는다
        js = Path("browser-extension/background.js").read_text(encoding="utf-8")
        self.assertIn("const PORTS = [" + ", ".join(map(str, self.bridge.PORTS)) + "]", js)

    def test_extension_js_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node 없음")
        for f in ("background.js", "popup.js"):
            r = subprocess.run([node, "--check", str(Path("browser-extension") / f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_ping(self):
        st, j, acao = self.req("GET", "/ping", headers={"Origin": self.ext})
        self.assertEqual((st, j["app"], j["version"], acao), (200, "video-downloader", "1.2.3", self.ext))
        # 확장 서비스 워커의 GET (크롬은 Origin 없이 Sec-Fetch-Site: none, 실측)
        st, j, _ = self.req("GET", "/ping", headers={"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "cors"})
        self.assertEqual(st, 200)
        self.assertTrue(self.b.last_ext_seen > 0)

    def test_rejects_web_pages_and_foreign_hosts(self):
        good = {"url": "https://www.youtube.com/watch?v=x"}
        for hdr in ({"Origin": "https://evil.example"}, {"Origin": "http://127.0.0.1:8080"}, {},
                    {"Origin": "chrome-extension://abcdefghijklmnopabcdefghijklmnop"},
                    {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "cors"},  # POST는 Origin이 꼭 있어야
                    {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "no-cors"}):
            st, _, acao = self.req("POST", "/add", good, headers=hdr)
            self.assertEqual(st, 403, hdr); self.assertIsNone(acao)
        st, _, _ = self.req("GET", "/ping", headers={"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"})
        self.assertEqual(st, 403)  # 주소창 입력
        st, _, _ = self.req("GET", "/ping", headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        # DNS 리바인딩: 다른 Host 이름
        st, _, _ = self.req("POST", "/add", good, headers={"Origin": self.ext}, host=f"evil.example:{self.b.port}")
        self.assertEqual(st, 403)
        # 사전 확인(OPTIONS)도 우리 확장만
        st, _, acao = self.req("OPTIONS", "/add", headers={"Origin": "https://evil.example",
                                                           "Access-Control-Request-Method": "POST"})
        self.assertEqual((st, acao), (403, None))
        st, _, acao = self.req("OPTIONS", "/add", headers={"Origin": self.ext, "Access-Control-Request-Method": "POST"})
        self.assertEqual((st, acao), (204, self.ext))
        self.assertEqual(self.jobs, [])

    def test_add_validates_input(self):
        H = {"Origin": self.ext}
        st, j, _ = self.req("POST", "/add", {"url": "https://m.example/watch?v=1", "mode": "music",
                                             "page_url": "https://m.example/p", "title": "제목\x00",
                                             "user_agent": "Mozilla/5.0 Test", "source": "video",
                                             "cookies": [{"name": "s", "value": "1", "domain": "m.example", "hostOnly": False,
                                                          "path": "/", "httpOnly": True, "expirationDate": 2e9},
                                                         {"name": "bad\t", "value": "x", "domain": "m.example"}]}, headers=H)
        self.assertEqual((st, j.get("ok")), (200, True))
        job = self.jobs[-1]
        self.assertEqual((job["urls"], job["mode"], job["title"], job["source"]),
                         (["https://m.example/watch?v=1"], "music", "제목", "video"))
        self.assertEqual([(c["domain"], c["name"], c["httpOnly"]) for c in job["cookies"]], [(".m.example", "s", True)])
        for bad in ({"url": "javascript:alert(1)"}, {"url": "file:///etc/passwd"}, {"url": ""}, {"urls": []},
                    {"url": "https://" + "a" * 9000}):
            st, _, _ = self.req("POST", "/add", bad, headers=H)
            self.assertEqual(st, 400, bad)
        st, _, _ = self.req("POST", "/add", b"url=https://x.example", headers={**H, "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(st, 415)
        st, _, _ = self.req("POST", "/add", b"{", headers=H)
        self.assertEqual(st, 400)
        st, _, _ = self.req("POST", "/add", b"x" * (self.bridge.MAX_BODY + 1), headers=H)
        self.assertEqual(st, 413)
        many = self.bridge.parse_add({"urls": [f"https://e.example/{i}" for i in range(80)] + ["https://e.example/0"]})
        self.assertEqual(len(many["urls"]), self.bridge.MAX_URLS)
        self.assertEqual(self.bridge.parse_add({"url": "https://e.example", "mode": "x"})["mode"], "video")

    def test_second_launch_brings_window_forward_with_token(self):
        info = json.loads((Path(self.home) / "bridge.json").read_text(encoding="utf-8"))
        self.assertEqual(info["port"], self.b.port)
        if os.name != "nt":
            self.assertEqual(os.stat(Path(self.home) / "bridge.json").st_mode & 0o777, 0o600)
        st, _, _ = self.req("POST", "/show", {}, headers={"X-VD-Token": "wrong"})
        self.assertEqual(st, 403)
        self.assertEqual(self.bridge.call_running("/show"), {"ok": True})
        self.assertEqual(self.shown, [1])
        self.b.stop()
        self.assertFalse((Path(self.home) / "bridge.json").exists())
        self.assertIsNone(self.bridge.call_running("/show"))  # 꺼져 있으면 None → 새로 실행

    def test_protocol_helpers(self):
        self.assertTrue(self.bridge.launched_by_protocol(["app", "videodl://open"]))
        self.assertFalse(self.bridge.launched_by_protocol(["app", "https://x"]))
        self.assertIn('"%1"', self.bridge.launch_command())
        if os.name != "nt":
            self.assertFalse(self.bridge.register_protocol())

    def test_install_extension_files_copies_to_stable_folder(self):
        from unittest import mock
        with mock.patch.object(self.bridge, "_app_dir", lambda: Path(self.home)):
            d = self.bridge.install_extension_files()
            self.assertEqual(d, Path(self.home) / "browser-extension")
            self.assertTrue((d / "manifest.json").is_file() and (d / "icons" / "icon48.png").is_file())
            (d / "popup.js").write_text("// 옛 파일", encoding="utf-8")
            self.bridge.install_extension_files()  # 바뀐 파일은 다시 덮어쓴다 (앱 업데이트로 확장도 갱신)
            self.assertNotIn("옛 파일", (d / "popup.js").read_text(encoding="utf-8"))


class TestV25BrowserToQueue(unittest.TestCase):
    """2.5: 확장이 보낸 주소가 앱 대기열로 (영상/음원, 쿠키·Referer·제목은 그 항목에만)."""
    def setUp(self):
        from unittest import mock
        try:
            import tkinter as tk
            tk.Tk().destroy()
        except Exception as e:
            self.skipTest(f"화면 없음: {e}")
        import gui
        self.home = tempfile.mkdtemp()
        for name, val in (("SETTINGS_FILE", Path(self.home) / "settings.json"), ("SESSION_DIR", Path(self.home) / "sess")):
            p = mock.patch.object(core, name, val); p.start(); self.addCleanup(p.stop)
        for meth in ("_welcome", "_ffmpeg_first_run", "_startup_update_checks", "_restore_queue"):
            p = mock.patch.object(gui.App, meth, lambda self, *a, **k: None); p.start(); self.addCleanup(p.stop)
        self.app = gui.App(); self.app.withdraw()
        self.addCleanup(lambda: (setattr(self.app, "_closed", True), self.app.destroy()))
        self.app.jobs.set_paused(True)  # 테스트 중 실제로 받지 않게

    def test_music_with_cookies_and_referer(self):
        import bridge
        job = bridge.parse_add({"url": "https://cdn.m.example/a.mp4", "mode": "music", "page_url": "https://m.example/p",
                                "title": "노래 제목", "source": "video", "user_agent": "Mozilla/5.0 X",
                                "cookies": [{"name": "s", "value": "1", "domain": "m.example", "path": "/"}]})
        r = self.app._add_from_browser(job)
        self.assertEqual(r["added"], 1)
        it = self.app.jobs.snapshot()[0]
        self.assertTrue(it["audio_only"])
        self.assertEqual(self.app.jobs._items[0]["settings"]["referer"], "https://m.example/p")
        self.assertIn("음원", self.app.status.cget("text") + self.app.logbox.get("1.0", "end"))
        # 같은 주소를 또 보내면 중복
        self.assertEqual(self.app._add_from_browser(job)["added"], 0)

    def test_job_settings_detail(self):
        import bridge
        seen = []
        orig = self.app.jobs.put
        self.app.jobs.put = lambda u, s, e: (seen.append((u, s)), orig(u, s, e))[1]
        self.app._add_from_browser(bridge.parse_add({
            "url": "https://cdn.m.example/b.mp4", "mode": "music", "page_url": "https://m.example/p", "title": "노래",
            "source": "video", "user_agent": "Mozilla/5.0 X",
            "cookies": [{"name": "s", "value": "1", "domain": "m.example", "path": "/"}]}))
        self.app._add_from_browser(bridge.parse_add({"url": "https://www.youtube.com/watch?v=abc", "mode": "video",
                                                     "page_url": "https://www.youtube.com/watch?v=abc", "source": "popup"}))
        (u1, s1), (u2, s2) = seen
        self.assertTrue(s1["audio_only"]); self.assertEqual(s1["referer"], "https://m.example/p")
        self.assertEqual(s1["title_hint"], "노래"); self.assertEqual(s1["req_headers"], {"User-Agent": "Mozilla/5.0 X"})
        ck = Path(s1["cookie_file"]).read_text(encoding="utf-8")
        self.assertIn("m.example\tTRUE\t/\tFALSE\t0\ts\t1", ck)
        self.assertFalse(s2["audio_only"]); self.assertFalse(s2.get("referer"))  # 자기 페이지면 Referer 안 붙임
        self.assertFalse(s2.get("cookie_file")); self.assertFalse(s2.get("title_hint"))


class TestV25ExtensionInChrome(unittest.TestCase):
    """2.5: 실제 크롬에 확장을 올려 앱 연결까지 (크롬 없으면 건너뜀)."""
    def test_real_extension_round_trip(self):
        import bridge, sniff
        exe = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        if not exe:
            self.skipTest("크롬 없음")
        from unittest import mock
        home = tempfile.mkdtemp()
        with mock.patch.object(bridge, "info_path", lambda: Path(home) / "bridge.json"):
            got = []
            b = bridge.Bridge(lambda job: (got.append(job), {"message": "ok"})[1], version="t")
            self.assertTrue(b.start())
            self.addCleanup(b.stop)
            prof = tempfile.mkdtemp()
            ext = str(Path("browser-extension").resolve())
            proc = subprocess.Popen([exe, "--headless=new", f"--user-data-dir={prof}", "--remote-debugging-port=0",
                                     "--no-first-run", "--disable-gpu", f"--load-extension={ext}",
                                     f"--disable-extensions-except={ext}",
                                     "--disable-features=DisableLoadExtensionCommandLineSwitch", "about:blank"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(proc.kill)
            pf = Path(prof) / "DevToolsActivePort"
            for _ in range(150):
                if pf.is_file() and pf.read_text().strip():
                    break
                time.sleep(0.1)
            port, path = pf.read_text().split()[:2]
            cdp = sniff._CDP(sniff._WS(int(port), path))
            sw = None
            for _ in range(60):
                tl = cdp.call("Target.getTargets")["result"]["targetInfos"]
                sw = next((t for t in tl if t["type"] == "service_worker"
                           and t["url"].startswith(f"chrome-extension://{bridge.EXT_ID}/")), None)
                if sw:
                    break
                time.sleep(0.2)
            if not sw:
                self.skipTest("이 크롬은 명령줄 확장 불러오기를 막음")
            sid = cdp.call("Target.attachToTarget", {"targetId": sw["targetId"], "flatten": True})["result"]["sessionId"]
            for _ in range(50):  # 서비스 워커 스크립트가 다 실행될 때까지 (붙자마자 부르면 self.vd가 아직 없다)
                rr = cdp.call("Runtime.evaluate", {"expression": "typeof self.vd", "returnByValue": True}, session=sid)
                if rr.get("result", {}).get("result", {}).get("value") == "object":
                    break
                time.sleep(0.1)
            cdp.call("Storage.setCookies", {"cookies": [{"name": "k", "value": "v", "domain": ".example.com", "path": "/"},
                                                        {"name": "o", "value": "x", "domain": "other.test", "path": "/"}]})
            r = cdp.call("Runtime.evaluate", {"expression": 'self.vd.sendToApp({url: "https://www.example.com/v", '
                                              'page: "https://www.example.com/v", source: "popup"}, "music", {launch: false})',
                                              "awaitPromise": True, "returnByValue": True}, session=sid, timeout=20)
            val = r["result"]["result"].get("value")
            self.assertTrue(val and val["ok"], r)
            self.assertEqual(got[-1]["mode"], "music")
            self.assertEqual([c["name"] for c in got[-1]["cookies"]], ["k"])


class TestV25AppBridgeLifecycle(unittest.TestCase):
    def test_app_opens_and_frees_port(self):
        from unittest import mock
        import socket
        try:
            import tkinter as tk
            tk.Tk().destroy()
        except Exception as e:
            self.skipTest(f"화면 없음: {e}")
        import gui, bridge
        home = tempfile.mkdtemp()
        for obj, name, val in ((core, "SETTINGS_FILE", Path(home) / "settings.json"),
                               (bridge, "info_path", lambda: Path(home) / "bridge.json")):
            p = mock.patch.object(obj, name, val); p.start(); self.addCleanup(p.stop)
        for meth in ("_welcome", "_ffmpeg_first_run", "_startup_update_checks", "_restore_queue"):
            p = mock.patch.object(gui.App, meth, lambda self, *a, **k: None); p.start(); self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"VD_NO_BRIDGE": ""}); p.start(); self.addCleanup(p.stop)
        app = gui.App(); app.withdraw()
        port = app._bridge.port if app._bridge else None
        if port is None:
            app.destroy(); self.skipTest("연동 포트가 모두 사용 중")
        self.assertIn(port, bridge.PORTS)
        self.assertEqual(bridge.call_running("/show"), {"ok": True})
        app._closed = True; app.destroy()
        s2 = socket.socket()
        try:
            s2.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s2.bind(("127.0.0.1", port))  # 창이 사라지면 포트가 풀려 있어야 한다
        finally:
            s2.close()


class TestV26Installer(unittest.TestCase):
    """2.5: 설치형 배포 - 설치 프로그램 매니페스트, 조용한 설치 업데이트, 설치형 판별, Inno 스크립트 일관성."""
    def _m(self, **inst):
        base = {"version": "2.6.0", "url": "https://e.example/v.exe", "sha256": "a" * 64, "size": 10}
        if inst is not None:
            base["installer"] = {"url": "https://e.example/setup.exe", "sha256": "b" * 64, "size": 20, **inst}
        return base

    def test_manifest_installer_entry(self):
        import updater
        m = updater.parse_manifest(self._m())
        self.assertEqual(m["installer"]["url"], "https://e.example/setup.exe")
        self.assertEqual(m["installer"]["version"], "2.6.0")
        for bad in ({"sha256": "zz"}, {"url": "https://e.example/a b.exe"}, {"size": -1}, {"size": "20"}, {"url": ""}):
            self.assertNotIn("installer", updater.parse_manifest(self._m(**bad)), bad)  # 이상하면 단일 exe로
        no = self._m(); no.pop("installer")
        self.assertNotIn("installer", updater.parse_manifest(no))
        no["installer"] = "x"
        self.assertNotIn("installer", updater.parse_manifest(no))

    def test_download_installer_verifies_hash(self):
        import updater, hashlib
        d = Path(tempfile.mkdtemp())
        setup = d / "src-setup.exe"; setup.write_bytes(b"MZ" + b"x" * 100)
        good = hashlib.sha256(setup.read_bytes()).hexdigest()
        m = {"version": "2.6.0", "url": str(d / "nope.exe"), "sha256": "a" * 64,
             "installer": {"url": str(setup), "sha256": good, "size": setup.stat().st_size}}
        out = updater.download_update(m, dest_dir=d / "upd", allow_local=True, installer=True)
        self.assertEqual(out.name, "video-downloader-setup-2.6.0.exe")
        self.assertEqual(out.read_bytes(), setup.read_bytes())
        m["installer"]["sha256"] = "c" * 64
        with self.assertRaises(updater.UpdateError):
            updater.download_update(m, dest_dir=d / "upd2", allow_local=True, installer=True)
        self.assertEqual(list((d / "upd2").glob("*.exe")), [])
        m.pop("installer")
        with self.assertRaises(updater.UpdateError):
            updater.download_update(m, dest_dir=d / "upd3", allow_local=True, installer=True)

    def test_installer_helper_script(self):
        import updater
        s = updater.windows_installer_script(r"C:\U\upd\setup 100%.exe", 4242, silent=True, relaunch=r"C:\P\app.exe")
        self.assertIn("set PID=4242", s)
        self.assertIn('start "" /wait "C:\\U\\upd\\setup 100%%.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART', s)
        self.assertIn('start "" "C:\\P\\app.exe"', s)  # 조용히 설치한 뒤 다시 켠다
        self.assertLess(s.index("/VERYSILENT"), s.index('start "" "C:\\P\\app.exe"'))
        s2 = updater.windows_installer_script(r"C:\U\setup.exe", 1, silent=False, relaunch=r"C:\P\app.exe")
        self.assertNotIn("/VERYSILENT", s2); self.assertNotIn("app.exe", s2)  # 설치 화면을 보여 주고, 켜기는 설치 프로그램이
        self.assertIn("\r\n", s2)
        d = Path(tempfile.mkdtemp())
        h = updater.schedule_installer(d / "setup.exe", silent=False, pid=7, dest_dir=d)
        self.assertTrue(h.is_file() and "set PID=7" in h.read_text(encoding="utf-8"))

    def test_is_installed(self):
        import updater, sys as _sys
        from unittest import mock
        self.assertFalse(updater.is_installed())  # 스크립트 실행
        d = Path(tempfile.mkdtemp())
        exe = d / "영상다운로드로더.exe"; exe.write_bytes(b"MZ")
        with mock.patch.object(_sys, "frozen", True, create=True), mock.patch.object(_sys, "executable", str(exe)):
            self.assertFalse(updater.is_installed())  # 휴대용 exe
            (d / "install.ini").write_text("[install]\ntype=setup\n", encoding="utf-8")
            self.assertTrue(updater.is_installed())

    def test_inno_script_matches_code(self):
        import build_exe, bridge
        raw = Path("installer.iss").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "Inno Setup이 한글을 읽으려면 UTF-8 BOM")
        iss = raw.decode("utf-8-sig")
        self.assertIn("PrivilegesRequired=lowest", iss)  # 관리자 권한 없이
        self.assertIn(f"OutputBaseFilename={Path(build_exe.SETUP_ASSET).stem}", iss)
        self.assertIn(f'#define AppExe "{build_exe.EXE_NAME}.exe"', iss)
        self.assertIn('Filename: "{app}\\install.ini"', iss)  # updater.is_installed가 보는 표시
        self.assertIn(f'Subkey: "Software\\Classes\\{bridge.PROTOCOL}', iss)
        self.assertIn("AppId={{B6C4E7E2-8F0B-4C55-9B33-5A1E2F0C9D41}", iss)  # 바뀌면 업데이트가 새 프로그램으로 깔린다
        self.assertIn("skipifsilent", iss)

    def test_build_commands(self):
        import build_exe
        one = build_exe.pyinstaller_args("onefile")
        dirm = build_exe.pyinstaller_args("onedir")
        self.assertIn("--onefile", one); self.assertNotIn("--distpath", one)
        self.assertIn("--onedir", dirm); self.assertIn("--distpath", dirm)
        for args in (one, dirm):
            joined = " ".join(args)
            for need in ("bridge", "widgets", "browser-extension", "fonts", "ffmpeg_fetch"):
                self.assertIn(need, joined, need)
        if os.name != "nt" and not shutil.which("iscc"):
            self.assertIsNone(build_exe.find_iscc())

    def test_portable_menu_item(self):
        from unittest import mock
        try:
            import tkinter as tk
            tk.Tk().destroy()
        except Exception as e:
            self.skipTest(f"화면 없음: {e}")
        import gui
        home = tempfile.mkdtemp()
        p = mock.patch.object(core, "SETTINGS_FILE", Path(home) / "settings.json"); p.start(); self.addCleanup(p.stop)
        for meth in ("_welcome", "_ffmpeg_first_run", "_startup_update_checks", "_restore_queue"):
            p = mock.patch.object(gui.App, meth, lambda self, *a, **k: None); p.start(); self.addCleanup(p.stop)
        def labels(app):
            mb = app.nametowidget(app.cget("menu"))
            out = []
            for i in range(mb.index("end") + 1):
                if mb.type(i) != "cascade":
                    continue
                sub = app.nametowidget(mb.entrycget(i, "menu"))
                out += [sub.entrycget(j, "label") for j in range(sub.index("end") + 1) if sub.type(j) == "command"]
            return out
        for portable in (False, True):
            with mock.patch.object(gui.App, "_portable_exe", staticmethod(lambda p=portable: p)):
                app = gui.App(); app.withdraw()
                try:
                    has = any("설치형으로 바꾸기" in l for l in labels(app))
                    self.assertEqual(has, portable)
                    self.assertTrue(any("브라우저 연동" in l for l in labels(app)))
                finally:
                    app._closed = True; app.destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)
