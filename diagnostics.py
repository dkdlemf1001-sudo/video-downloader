"""윈도우 실기 주요 사이트 검증 진단.

사용자 PC에서 한 번 실행하면 공개 샘플 URL로 정보 추출(기본)과
소량 다운로드(옵션)를 자동 테스트하고 결과를 텍스트 파일로 남긴다.
로그인·유료·DRM 콘텐츠는 테스트하지 않는다. 샘플은 공개 영상이지만
사이트 정책/보관 기간에 따라 사라질 수 있어, 결과는 "그 PC·그 시점"
기준이며 성공을 보장하지 않는다. 샘플 URL은 교체할 수 있다.
"""
import platform, sys
from datetime import datetime
from pathlib import Path

import core

# 공개 샘플 (2026-12-14 웹 조사). 치지직/SOOP은 길이가 길어 정보 추출만 권장.
SAMPLE_SITES = [
    ("YouTube", "https://www.youtube.com/watch?v=jNQXAC9IVRw"),
    ("Instagram", "https://www.instagram.com/reel/DTQXTbvjp4y/"),
    ("TikTok", "https://www.tiktok.com/@tiktok/video/7106594312292453675"),
    ("X", "https://x.com/NASA/status/2042756933686337713"),
    ("Facebook", "https://www.facebook.com/NASA/videos/2408047472966921/"),
    ("Vimeo", "https://vimeo.com/90509568"),
    ("네이버TV", "https://tv.naver.com/v/81652"),
    ("치지직", "https://chzzk.naver.com/video/1754"),
    ("SOOP", "https://vod.sooplive.co.kr/player/96753363"),
]
LONG_SAMPLE_SITES = {"치지직", "SOOP"}  # 전체 다운로드 검증 부적합(수 시간 분량)

_VERDICTS = {
    "cookie": "로그인 필요", "bot": "차단(봇 검사)", "paid": "유료/구독 전용",
    "unsupported": "추출기 깨짐/미지원", "gone": "영상 없음/삭제", "geo": "지역 제한",
    "live": "라이브", "rate": "차단(요청 제한)", "network": "네트워크 오류",
    "ffmpeg": "ffmpeg 문제", "format": "포맷 문제",
}


_KO_KEYS = [
    ("로그인 필요", ("로그인", "sign in", "login required", "쿠키")),
    ("차단(봇 검사)", ("봇", "not a bot", "captcha")),
    ("차단(요청 제한)", ("429", "요청이 너무 많", "rate limit")),
    ("유료/구독 전용", ("유료", "구독", "premium", "members-only", "paid")),
    ("추출기 깨짐/미지원", ("지원하지 않", "unsupported", "추출에 실패", "사이트 구조")),
    ("영상 없음/삭제", ("삭제", "찾을 수 없", "not available", "404", "410")),
    ("지역 제한", ("지역", "geo", "country")),
    ("라이브", ("라이브", "실시간 방송", "live")),
    ("ffmpeg 문제", ("ffmpeg",)),
    ("네트워크 오류", ("연결", "network", "timeout", "시간 초과")),
]

def classify(message: str) -> str:
    """실패 안내 문구를 판정으로. 성공은 호출 쪽에서 따로 표시한다.
    fetch_metadata는 한국어로 번역된 안내를 돌려주므로 한국어 키워드를
    먼저 보고, 원문 오류는 core 분류를 쓴다."""
    low = (message or "").lower()
    for verdict, keys in _KO_KEYS:
        if any(k in low for k in keys):
            return verdict
    return _VERDICTS.get(core.error_category(message or ""), "기타 실패")


def environment_lines() -> list:
    try:
        import yt_dlp
        yv = yt_dlp.version.__version__
    except Exception:
        yv = "미설치"
    ff = core.ffmpeg_path()
    return [
        f"실행 시각: {datetime.now():%Y-%m-%d %H:%M:%S}",
        f"운영체제: {platform.platform()}",
        f"앱 버전: v{core.VERSION} ({'exe' if getattr(sys, 'frozen', False) else '스크립트 실행'})",
        f"Python: {platform.python_version()}",
        f"yt-dlp: {yv}",
        f"ffmpeg: {ff or '없음'} ({'번들' if core.is_bundled_ffmpeg() else '시스템 PATH'})",
        f"ffmpeg 실행 확인: {'정상' if core.has_ffmpeg() else '실패'}",
    ]


def run_diagnostics(sites=None, settings=None, download=False, out_path=None,
                    fetcher=None, downloader=None, progress=None) -> tuple:
    """사이트별 검증 실행. 반환 (결과 줄 목록, 보고서 파일 경로).

    fetcher(url, settings) -> (info|None, 안내) 주입 가능(테스트용).
    download=True면 정보 추출 성공 사이트만 360p로 소량 다운로드 시도
    (긴 샘플은 건너뜀)."""
    sites = list(sites) if sites else list(SAMPLE_SITES)
    settings = core.validate_settings(settings or core.load_settings())
    settings = {**settings, "playlist": False, "quality": "360p",
                "subtitles": False, "thumbnail": False, "embed_chapters": False}
    fetcher = fetcher or core.fetch_metadata
    lines = ["영상 다운로드 로더 실기 검증 결과", "=" * 40, *environment_lines(), ""]
    ok_count = 0
    for name, url in sites:
        if progress:
            progress(f"{name} 확인 중...")
        try:
            info, msg = fetcher(url, settings)
        except Exception as e:  # 진단 자체가 죽으면 나머지 사이트를 못 본다
            info, msg = None, core.translate_error(e)
        if info:
            ok_count += 1
            title = core.sanitize_text(info.get("title") or "(제목 없음)")[:80]
            lines.append(f"[{name}] 정보 추출 성공 - {title}")
            if download and name not in LONG_SAMPLE_SITES:
                dl = downloader or core.download_one
                try:
                    r = dl(url, settings)
                    lines.append(f"[{name}] 다운로드 {'성공' if r.ok else '실패: ' + classify(r.message)}"
                                 f" - {core.sanitize_text(r.message)[:160]}")
                except Exception as e:
                    lines.append(f"[{name}] 다운로드 실패: {classify(str(e))} - {core.sanitize_text(e)[:160]}")
            elif download:
                lines.append(f"[{name}] 다운로드 건너뜀 (긴 샘플이라 정보 추출만 확인)")
        else:
            lines.append(f"[{name}] {classify(msg)} - {core.sanitize_text(msg)[:200]}")
        lines.append(f"  주소: {url}")
    lines += ["", f"요약: 정보 추출 성공 {ok_count}/{len(sites)}개 사이트",
              "이 결과는 이 PC·이 시점 기준입니다. 로그인 필요/차단은 쿠키 설정에 따라 달라질 수 있습니다."]
    if out_path is None:
        out_path = Path.home() / "Downloads" / f"영상다운로더-검증결과-{datetime.now():%Y%m%d-%H%M%S}.txt"
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")  # 메모장 한글 깨짐 방지
    return lines, out_path
