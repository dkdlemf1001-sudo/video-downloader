"""영상 다운로드 로더 - 프로그램형 UI (대기열/설정저장/클립보드 감지)"""
import contextlib, os, queue, re, subprocess, sys, threading, tkinter as tk
from tkinter import ttk, messagebox, filedialog, font as tkfont
from pathlib import Path
from core import (QUALITIES, VERSION, ffmpeg_hint, Cancelled, DownloadQueue, HostCooldown, _valid_proxy, backup_settings, download_one,
                  canonical_url_key, fetch_metadata, fetch_thumbnail_png, has_ffmpeg, host_of, human_eta, human_size, is_rate_limited, acquire_instance_lock, _url_has_secret, load_queue_state, load_settings_with_status, log, read_log_tail, reset_settings, redact_url, save_queue_state,
                  save_settings, search_history, split_urls, delete_history, scan_page, error_category, browse_page,
                  VIDEO_FORMATS, AUDIO_FORMATS, AUDIO_QUALITIES, job_settings_for_mode)
from widgets import RoundButton, Dropdown, CheckBox, TabBar, Segmented, ThinBar, draw_round, load_private_fonts, pick_fonts

# ---------- 테마 (2.4.2): 밝게(기본)/어둡게 × 포인트 색. 설정에서 바꾸면 바로 다시 그린다 ----------
THEMES = {
    "light": dict(BG="#f2f3f6", CARD="#ffffff", FG="#1c2028", MUTED="#687083", HEADER="#ffffff", SURFACE="#f1f3f7",
                  BORDER="#e0e3ea", BTN="#eef0f4", BTN_HOVER="#e3e6ec", BTN_PRESS="#d7dbe3", BTN_DISABLED="#f4f5f8",
                  BTN_DISABLED_FG="#a7adb9", CARD_ITEM="#ffffff", CARD_ITEM_BORDER="#e6e8ee", PLACEHOLDER="#9aa1ae",
                  ICON_MUTED="#b9bfca", PILL_BG="#eef0f4", PILL_FG="#4f5869", TAB_HOVER="#e7e9ee", TAB_PILL="#e2e5eb",
                  GHOST_HOVER="#f1f2f5", GHOST_PRESS="#e6e8ec", TIP_BG="#2a2e36", TIP_FG="#f5f6f8", DANGER="#d23a2f",
                  CHECK_BORDER="#c4c9d2", DISABLED_FG="#9aa1ae", SCROLL="#d5d9e0", SCROLL_HOVER="#c3c8d1",
                  STATE=dict(queued="#8b93a1", paused="#c98500", cooldown="#c98500", ok="#1a9b55",
                             partial="#c98500", failed="#d93a2f", cancelled="#8b93a1")),
    "dark": dict(BG="#17171f", CARD="#22222d", FG="#ececf3", MUTED="#a3a3b8", HEADER="#121219", SURFACE="#2b2b38",
                 BORDER="#33333f", BTN="#30303e", BTN_HOVER="#3a3a4a", BTN_PRESS="#28283a", BTN_DISABLED="#272733",
                 BTN_DISABLED_FG="#6e6e84", CARD_ITEM="#272733", CARD_ITEM_BORDER="#34343f", PLACEHOLDER="#8a8aa4",
                 ICON_MUTED="#6f6f88", PILL_BG="#363646", PILL_FG="#c9c9da", TAB_HOVER="#26263a", TAB_PILL="#34344a",
                 GHOST_HOVER="#262634", GHOST_PRESS="#1e1e2a", TIP_BG="#3a3a52", TIP_FG="#ececf3", DANGER="#ffb4b4",
                 CHECK_BORDER="#4a4a5e", DISABLED_FG="#a8a8c0", SCROLL="#30303e", SCROLL_HOVER="#3a3a4a",
                 STATE=dict(queued="#c2c2d4", paused="#f9d77e", cooldown="#f9d77e", ok="#7ee2a8",
                            partial="#f9d77e", failed="#ff9b9b", cancelled="#c2c2d4")),
}
ACCENTS = {"blue": ("파랑", "#2f6fed"), "purple": ("보라", "#6c5ce7"), "teal": ("청록", "#0f9a8c"),
           "orange": ("주황", "#e8710a"), "pink": ("분홍", "#d6457a")}
THEME_NAMES = {"light": "밝게", "dark": "어둡게"}


def _mix(a, b, t):
    """색 a와 b를 t(0~1) 비율로 섞는다."""
    ra, ga, ba = (int(a[i:i + 2], 16) for i in (1, 3, 5))
    rb, gb, bb = (int(b[i:i + 2], 16) for i in (1, 3, 5))
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in ((ra, rb), (ga, gb), (ba, bb)))


def apply_theme(theme="light", accent="blue"):
    """모듈 색 이름(BG, CARD, ACCENT …)을 고른 테마로 바꾼다. 위젯은 만들 때 이 이름을 읽는다."""
    g = globals()
    pal = THEMES.get(theme) or THEMES["light"]
    acc = (ACCENTS.get(accent) or ACCENTS["blue"])[1]
    light = pal is THEMES["light"]
    for k, v in pal.items():
        if k != "STATE":
            g[k] = v
    g["THEME"] = "light" if light else "dark"
    g["ACCENT"] = acc
    g["ON_ACCENT"] = "#ffffff"
    g["ACCENT_HOVER"] = _mix(acc, "#ffffff", 0.14) if not light else _mix(acc, "#000000", 0.08)
    g["ACCENT_PRESS"] = _mix(acc, "#000000", 0.16)
    g["ACCENT_DISABLED"] = _mix(acc, pal["BG"], 0.55)
    # 어두운 바탕에서는 포인트 색을 밝게 띄워야 읽힌다 (진행 막대·포커스 테두리·묶음 제목)
    g["FOCUS"] = acc if light else _mix(acc, "#ffffff", 0.35)
    g["PROG"] = acc if light else _mix(acc, "#ffffff", 0.25)
    g["ACCENT_TEXT"] = _mix(acc, "#000000", 0.1) if light else _mix(acc, "#ffffff", 0.45)
    g["STATE_COLORS"] = dict(pal["STATE"], active=g["PROG"])
    with contextlib.suppress(Exception):
        import widgets as _w
        _w.FOCUS = g["FOCUS"]


apply_theme()
FONT = "맑은 고딕"
FONT_SEMI = None  # Pretendard SemiBold가 따로 잡히면 그 이름 (App 시작 때 정함)

def _raise(w):
    """창 쌓임 순서를 위로 (Canvas는 lift가 도형 올리기라 Tk 명령을 직접 쓴다)."""
    with contextlib.suppress(Exception):
        w.tk.call("raise", w._w)


class Tooltip:
    """마우스/키보드 포커스 설명 툴팁. 포커스는 지연 표시해 시작 화면을 가리지 않는다 (62회차).
    text가 callable이면 표시할 때마다 불러 비활성 이유 같은 현재 상태를 반영한다 (69회차 B)."""
    def __init__(self, widget, text, suppress_initial_focus=False):
        self.widget, self.text, self.tip, self._after = widget, text, None, None
        self._suppress_focus = suppress_initial_focus  # 시작 시 자동 포커스 툴팁 억제 (69회차 B)
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<FocusIn>", self._show_delayed, add="+")
        widget.bind("<FocusOut>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<KeyPress>", self._hide, add="+")  # 타이핑 중 툴팁이 입력을 가리지 않게
    def _show_delayed(self, _=None):
        if self._suppress_focus == "always":
            return  # 프로그램이 포커스를 자주 돌려주는 칸(주소 칸): 마우스를 올릴 때만
        if self._suppress_focus:
            self._suppress_focus = False  # 첫 포커스(시작 자동 포커스)만 억제
            return
        if self._after:
            self.widget.after_cancel(self._after)
        self._after = self.widget.after(700, self._show)
    def _show(self, _=None):
        if self.tip:
            return
        # 비활성 위젯도 왜 잠겼는지 볼 수 있게 툴팁은 허용한다 (68회차 B)
        self._after = None
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        with contextlib.suppress(Exception):
            self.tip.attributes("-topmost", bool(self.widget.winfo_toplevel().attributes("-topmost")))
        _text = self.text() if callable(self.text) else self.text
        tk.Label(self.tip, text=_text, bg=TIP_BG, fg=TIP_FG, font=(FONT, getattr(self.widget, "_fs", 10)),
                 padx=8, pady=4, relief="solid", borderwidth=1, wraplength=360, justify="left").pack()
        self.tip.update_idletasks()
        x = min(self.widget.winfo_rootx() + 8,
                self.widget.winfo_screenwidth() - self.tip.winfo_reqwidth() - 8)
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        if y + self.tip.winfo_reqheight() > self.widget.winfo_screenheight() - 8:
            y = max(0, self.widget.winfo_rooty() - self.tip.winfo_reqheight() - 4)
        self.tip.wm_geometry(f"+{max(0, x)}+{y}")
    def _hide(self, _=None):
        if self._after:
            self.widget.after_cancel(self._after); self._after = None
        if self.tip:
            self.tip.destroy(); self.tip = None

def _clamp_window_pos(x, y, w, h, vx, vy, vw, vh):
    """저장된 창 위치를 가상 화면(다중 모니터 포함) 안으로 끌어온다.
    모니터를 뺀 뒤 창이 화면 밖에 떠서 못 찾는 것을 막되, 최소 80px은
    보이게 남긴다 (66회차)."""
    return (max(vx - w + 80, min(x, vx + vw - 80)),
            max(vy, min(y, vy + vh - 40)))

def _is_maximized(win):
    with contextlib.suppress(Exception):
        if win.state() == "zoomed":  # Windows
            return True
    with contextlib.suppress(Exception):
        return bool(win.attributes("-zoomed"))  # X11
    return False

def _set_maximized(win, on):
    if os.name == "nt":
        with contextlib.suppress(Exception):
            win.state("zoomed" if on else "normal")
    else:
        with contextlib.suppress(Exception):
            win.attributes("-zoomed", bool(on))

def _default_manifest_url():
    """GitHub Actions로 빌드한 exe는 자기 저장소의 릴리스 매니페스트 주소를 안다 (_build_info)."""
    try:
        import _build_info
        u = str(getattr(_build_info, "UPDATE_MANIFEST_URL", "") or "")
        return u if u.startswith("https://") else ""
    except Exception:
        return ""


class App(tk.Tk):
    def __init__(self):
        global FONT, FONT_SEMI
        load_private_fonts()  # 윈도우: 프로그램에 든 Pretendard를 이 프로세스에서만 등록
        super().__init__()
        with contextlib.suppress(Exception):
            _fam, _semi, _ = pick_fonts(self)
            FONT, FONT_SEMI = _fam, _semi
            for _n in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkTooltipFont"):
                with contextlib.suppress(Exception):
                    tkfont.nametofont(_n).configure(family=FONT)
        self.settings, self._settings_state = load_settings_with_status()
        apply_theme(self.settings.get("theme", "light"), self.settings.get("accent", "blue"))
        self._settings_base = dict(self.settings)  # stale 덮어쓰기 방지용 기준점
        self.fs = 13 if self.settings.get("large_font") else 10  # 큰 글씨 모드
        self.title(f"영상 다운로드 로더 v{VERSION}")
        # 작은 화면/높은 배율(1366x768@150% 등)에서 창이 화면보다 커지지 않게 클램프
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        try:
            _scale = max(1.0, min(2.0, float(self.tk.call("tk", "scaling")) / 1.333))
        except Exception:
            _scale = 1.0
        self._ui_scale = _scale  # 배율에서 폰트만 커지고 창이 고정이라 버튼이 잘리던 것 (62회차)
        want_w, want_h = (int(940*_scale), int(900*_scale)) if self.fs > 10 else (int(800*_scale), int(780*_scale))
        min_w, min_h = (int(640*_scale), int(520*_scale)) if self.fs > 10 else (int(560*_scale), int(480*_scale))
        saved_w = int(self.settings.get("window_width") or 0)
        saved_h = int(self.settings.get("window_height") or 0)
        self._saved_window = (saved_w, saved_h)  # 작은 화면 클램프로 원래 크기 소실 방지 (65회차 B)
        if saved_w >= min_w:
            want_w = saved_w
        if saved_h >= min_h:
            want_h = saved_h
        _geo_w, _geo_h = min(want_w, max(320, sw - 40)), min(want_h, max(320, sh - 80))
        _pos = ""
        _sx, _sy = self.settings.get("window_x"), self.settings.get("window_y")
        if type(_sx) is int and type(_sy) is int:
            with contextlib.suppress(Exception):
                _cx, _cy = _clamp_window_pos(
                    _sx, _sy, _geo_w, _geo_h,
                    self.winfo_vrootx(), self.winfo_vrooty(),
                    self.winfo_vrootwidth(), self.winfo_vrootheight())
                _pos = f"+{_cx}+{_cy}"
        self.geometry(f"{_geo_w}x{_geo_h}{_pos}")
        self.minsize(min(min_w, max(320, sw - 40)), min(min_h, max(320, sh - 80)))
        if self.settings.get("window_maximized"):
            _set_maximized(self, True)
        self.configure(bg=BG)
        if self.settings.get("topmost"):
            self.attributes("-topmost", True)
        self._configure_styles()

        self.jobs = DownloadQueue()  # 순서 변경/개별 삭제 가능
        self.events = queue.Queue()
        self.cancel = threading.Event()  # 현재 작업 취소 (작업별 이벤트로 교체됨)
        self._current_cancel = None
        self._cancel_next_id = None  # 취소 토큰은 대상 항목 id에 묶음
        self._worker_current = None  # (job_id, cancel_event) 워커가 아는 최신 작업
        self._current_url = None
        self._cooldown = HostCooldown()  # 호스트별 429 쿨다운 (다른 사이트는 안 쉼)
        self._skip_backoff = threading.Event()
        self._backoff_waiting = False
        self._session_total = 0  # 이번 묶음 전체 개수 (전체 진행 표시용)
        self._session_done = 0
        self._failed = []  # (url, settings, reason) 실패 항목 - 다시 받기용, 최대 100개
        self._tombstones = {}  # 순서 있는 집합(상한 pruning용)  # 이 세션에서 완료/삭제/비운 키 (세대 충돌 병합 부활 방지)
        self._queue_generation = None  # 다른 인스턴스 stale 스냅샷 덮어쓰기 방지
        self._persist_dirty = False  # 저장 실패/미저장 변경 추적 (종료 경고용)
        self._persist_hash = None
        self._persist_after = None
        self._job_by_cancel = {}  # 취소 이벤트 id -> (url, settings)
        self._closed = False
        self.busy = False
        self.pending = 0  # 대기+실행 개수 (메인 스레드에서 즉시 반영)
        self._preview_gen = 0
        self._last_progress = 0.0
        self.last_clip = ""  # 클립보드 지문(해시)만 보관: 큰 텍스트 재파싱·비밀 잔존 방지
        self.auto_filled = ""
        self._build()
        def _scroll_init():
            self._scroll_canvas.yview_moveto(0)  # 시작은 맨 위부터
            self._scroll_ready = True
        self.after(300, _scroll_init)  # 첫 포커스/레이아웃 이벤트가 지나간 뒤
        self._restore_queue()
        self._start_bridge()
        threading.Thread(target=self._worker, daemon=True).start()
        self.after(100, self._poll)
        self.after(1500, self._watch_clipboard)
        self.after(5000, self._startup_update_checks)
        self.after(1500, self._ffmpeg_first_run)
        def _ff_note():  # ffmpeg 확인은 프로그램을 한 번 실행해 봐서 느리다: 창을 먼저 띄운 뒤 백그라운드에서
            if not has_ffmpeg():
                self.events.put(("log", f"안내: ffmpeg가 없어 단일 파일 화질로 받습니다. 최고화질/음원 변환은 {ffmpeg_hint()}"))
        self.after(600, lambda: threading.Thread(target=_ff_note, daemon=True).start())
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._icon(); self._menu(); self._shortcuts()
        self.write("영상 URL을 붙여넣고 [다운로드]를 누르세요. 여러 개를 한 번에 넣으면 순서대로 받습니다.")
        self.write("단축키: Enter/Ctrl+Enter 다운로드 · Esc 취소 · Ctrl+O 폴더 · Ctrl+L 주소 칸 · Ctrl+Q 종료 · F1 도움말")
        if self.playlist.get():
            self.write("안내: '재생목록 전체'가 켜져 있습니다 (지난 설정이 기억됨). 영상 1개만 받으려면 끄세요.")
        if not (Path.home() / ".video-downloader" / ".welcomed").exists():
            self.after(400, self._welcome)

    # ---------- 화면 ----------
    def _rebuild_ui(self):
        """테마를 바꾸면 창을 닫지 않고 화면만 새로 그린다. 목록·받는 중 진행·입력 중인 주소·로그는 그대로."""
        with contextlib.suppress(Exception):
            self.collect_settings()
        keep = {k: getattr(self, k) for k in ("_recent", "_recent_seq", "_active_meta", "_current_job_id",
                                                "_active_pct", "_active_text", "_card_tab") if hasattr(self, k)}
        url, search = self._url_var.get(), self._search_var.get()
        log_text, log_shown = self.logbox.get("1.0", "end-1c"), self._log_shown
        status, stats, bar = self.status.cget("text"), self._footer_stats.cget("text"), self.bar["value"]
        y = self._scroll_canvas.yview()[0]
        for w in list(self.winfo_children()):
            if not isinstance(w, (tk.Toplevel, tk.Menu)):
                w.destroy()
        self._cards, self._tab_counts, self._card_order = {}, None, ()
        self._configure_styles()
        self._build()
        for k, v in keep.items():
            setattr(self, k, v)
        self._suppress_auto_preview = True
        try:
            self._url_var.set(url)
        finally:
            self._suppress_auto_preview = False
        self._search_var.set(search)
        if log_text:
            self.logbox.insert("1.0", log_text + "\n"); self.logbox.see("end")
        if log_shown:
            self._toggle_log()
        self.status.config(text=status); self._footer_stats.config(text=stats); self.bar["value"] = bar
        self._tabbar.select(self._card_tab)
        self._show_tab_actions()
        self._render_cards(force=True)
        with contextlib.suppress(Exception):
            self._sync_cancel_btn(); self._sync_resume_btn()
        self._scroll_ready = True
        self.after(50, lambda: self._scroll_canvas.yview_moveto(y))

    def _configure_styles(self):
        """ttk 모양을 현재 테마 색으로 (테마를 바꾸면 다시 부른다)."""
        style = ttk.Style(self); style.theme_use("clam")
        style.configure("Thin.Horizontal.TProgressbar", troughcolor=SURFACE, background=PROG, thickness=6,
                        bordercolor=HEADER, lightcolor=PROG, darkcolor=PROG)
        style.configure("Vertical.TScrollbar", troughcolor=BG, background=SCROLL, bordercolor=BG, arrowcolor=MUTED,
                        lightcolor=SCROLL, darkcolor=SCROLL, gripcount=0)
        style.map("Vertical.TScrollbar", background=[("active", SCROLL_HOVER)])
        # 요즘 프로그램처럼 화살표 없는 얇은 스크롤바 (가로 막대도 같은 모양)
        for _o in ("Vertical", "Horizontal"):
            with contextlib.suppress(Exception):
                style.layout(f"{_o}.TScrollbar", [(f"{_o}.Scrollbar.trough", {"sticky": "ns" if _o == "Vertical" else "ew",
                              "children": [(f"{_o}.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
            style.configure(f"{_o}.TScrollbar", troughcolor=BG, background=SCROLL, bordercolor=BG, lightcolor=SCROLL,
                            darkcolor=SCROLL, gripcount=0, arrowsize=10, relief="flat")
            style.map(f"{_o}.TScrollbar", background=[("active", SCROLL_HOVER), ("pressed", SCROLL_HOVER)])
            # 카드색 창(설정·기록 등) 안의 스크롤바: 홈 색을 창 바탕과 맞춘다
            with contextlib.suppress(Exception):
                style.layout(f"Card.{_o}.TScrollbar", style.layout(f"{_o}.TScrollbar"))
            style.configure(f"Card.{_o}.TScrollbar", troughcolor=CARD, background=SCROLL, bordercolor=CARD,
                            lightcolor=SCROLL, darkcolor=SCROLL, gripcount=0, arrowsize=10, relief="flat")
            style.map(f"Card.{_o}.TScrollbar", background=[("active", SCROLL_HOVER), ("pressed", SCROLL_HOVER)])
        style.configure("TProgressbar", troughcolor=CARD, background=PROG, thickness=14,  # 트랙 대비 3:1 이상 (70회차 B)
                        bordercolor=BORDER, lightcolor=PROG, darkcolor=PROG)
        style.configure("TCheckbutton", background=BG, foreground=FG, font=(FONT, self.fs))
        style.configure("Card.TCheckbutton", background=CARD, foreground=FG, font=(FONT, self.fs))
        style.map("Card.TCheckbutton", background=[("active", BTN_HOVER)], foreground=[("disabled", DISABLED_FG)])
        style.configure("Card.Horizontal.TProgressbar", troughcolor=SURFACE, background=PROG, thickness=8,
                        bordercolor=SURFACE, lightcolor=PROG, darkcolor=PROG)
        style.configure("Ok.Horizontal.TProgressbar", troughcolor=SURFACE, background=STATE_COLORS["ok"], thickness=8)
        self.option_add("*TCombobox*Listbox.font", (FONT, self.fs))  # 드롭다운 목록도 큰 글씨
        self.option_add("*Menu.font", (FONT, self.fs))
        style.configure("TCombobox", fieldbackground=CARD, background=CARD, foreground=FG, arrowcolor=FG, font=(FONT, self.fs))
        style.map("TCombobox", fieldbackground=[("disabled", BTN_DISABLED), ("readonly", CARD)],
                  foreground=[("disabled", DISABLED_FG), ("readonly", FG)],
                  selectbackground=[("readonly", CARD)], selectforeground=[("readonly", FG)],
                  arrowcolor=[("disabled", CHECK_BORDER)])

        self.option_add("*Menu.background", CARD)
        self.option_add("*Menu.foreground", FG)
        self.option_add("*Menu.activeBackground", BTN_HOVER)
        self.option_add("*Menu.activeForeground", FG)
        self.option_add("*Menu.selectColor", ACCENT)
        self.configure(bg=BG)

    def _f(self, d=0, w="normal"):
        """글꼴: d=기본 크기에서 더하고 뺄 값, w=normal/semi/bold. semi는 Pretendard SemiBold가 있으면 그것."""
        size = max(8, self.fs + d)
        if w == "semi":
            return (FONT_SEMI, size) if FONT_SEMI else (FONT, size, "bold")
        return (FONT, size, "bold") if w == "bold" else (FONT, size)

    def _btn(self, parent, text, cmd, accent=False, ghost=None, small=False, danger=False):
        """둥근 버튼 공통 모양. accent=주 동작, ghost=배경에 녹는 도구 버튼, small=판 안 작은 버튼."""
        if accent:
            kw = dict(bg=ACCENT, fg=ON_ACCENT, activebackground=ACCENT_HOVER, pressbackground=ACCENT_PRESS,
                      disabledbackground=ACCENT_DISABLED, font=self._f(0, "semi"), padx=18, pady=8)
        elif ghost:
            kw = dict(bg=ghost, fg=FG, activebackground=GHOST_HOVER, pressbackground=GHOST_PRESS,
                      font=self._f(), padx=12, pady=6)
        else:
            kw = dict(bg=BTN, fg=DANGER if danger else FG, activebackground=BTN_HOVER, pressbackground=BTN_PRESS,
                      disabledbackground=BTN_DISABLED, font=self._f(-1) if small else self._f(),
                      padx=11 if small else 14, pady=5 if small else 8)
        b = RoundButton(parent, text, cmd, radius=7, disabledforeground=BTN_DISABLED_FG, **kw)
        return b

    @staticmethod
    def _tab_order(widgets):
        """Tab 순서를 화면 순서로 강제. tkraise만으로는 부모가 섞인 위젯 순서가 안 맞았다 (63회차 B)."""
        ws = [w for w in widgets if w is not None]
        def _focusable(w):
            try:
                return str(w.cget("state")) != "disabled"
            except Exception:
                return True
        def _step(cur, delta):
            i = ws.index(cur)
            for _ in range(len(ws)):
                i = (i + delta) % len(ws)
                if _focusable(ws[i]):
                    ws[i].focus_set(); return
        for w in ws:
            w.bind("<Tab>", lambda e, c=w: (_step(c, 1), "break")[1])
            w.bind("<Shift-Tab>", lambda e, c=w: (_step(c, -1), "break")[1])
            w.bind("<ISO_Left_Tab>", lambda e, c=w: (_step(c, -1), "break")[1])

    def _apply_main_tab_order(self):
        """Tab 순서를 화면 순서대로 (모드·접힘 상태 반영)."""
        if getattr(self, "_tabbar", None) is None:
            return
        music = self._mode() == "music"
        order = [self._b_web, self._b_hist, self._b_adv, self._b_help, self.mode_seg, self.folder_lbl,
                 self.url, self._b_paste, self._dl_btn]
        order += ([self.mfmt, self.aq, self.cookies, self._cb_play_m, self._cb_cover, self._cb_tags] if music
                  else [self.quality, self.fmt, self.cookies, self._cb_play, self._cb_subs])
        order += list(self._row2_left)
        order += [self._tabbar]
        if getattr(self, "_search_wrapped", False):
            order += [self._search]
        else:
            order.insert(order.index(self._tabbar) + 1, self._search)
        order += [w for w in self._srow.pack_slaves() + self._srowb.pack_slaves() if isinstance(w, RoundButton)]
        order.append(self._log_toggle)
        if getattr(self, "_log_shown", True):
            order.append(self.logbox)  # 접힌 기록 칸에는 Tab이 가지 않게
        self._tab_order(order)

    def _text_with_scroll(self, parent, **kw):
        """세로 스크롤바가 붙은 Text. 도움말/로그/기록 칸에서 스크롤 위치를 눈으로 확인 가능."""
        frame = tk.Frame(parent, bg=BG)
        box = tk.Text(frame, bg=CARD, fg=FG, relief="flat", font=(FONT, self.fs), **kw)
        yscroll = ttk.Scrollbar(frame, orient="vertical", command=box.yview)
        box.config(yscrollcommand=yscroll.set)
        yscroll.pack(side="right", fill="y")
        box.pack(side="left", fill="both", expand=True)
        box._scroll_frame = frame
        return box

    def _polish(self, win, title=None):
        """하위 창을 메인과 같은 모양으로: 카드색 바탕, 테두리 있는 목록·글 상자(선택은 포인트 색),
        회색 입력 칸, 맨 위 제목. 창을 다 만든 뒤 한 번 부른다."""
        def walk(w):
            yield w
            for c in w.winfo_children():
                if not isinstance(c, tk.Toplevel):
                    yield from walk(c)
        with contextlib.suppress(Exception):
            win.configure(bg=CARD)
        for w in walk(win):
            cls = w.winfo_class()
            with contextlib.suppress(Exception):
                if cls in ("Frame", "Label", "Canvas") and str(w.cget("bg")) == BG:
                    w.configure(bg=CARD)
                if cls in ("Frame",) and int(str(w.cget("highlightthickness") or 0)) and str(w.cget("highlightbackground")) == BG:
                    w.configure(highlightbackground=CARD)
                if isinstance(w, RoundButton):
                    w.configure(highlightbackground=CARD)
                if cls == "TScrollbar":
                    w.configure(style=f"Card.{'Vertical' if str(w.cget('orient')) == 'vertical' else 'Horizontal'}.TScrollbar")
                if cls == "Listbox":
                    w.configure(bg=CARD_ITEM, fg=FG, selectbackground=ACCENT, selectforeground=ON_ACCENT,
                                highlightthickness=1, highlightbackground=BORDER, highlightcolor=FOCUS,
                                activestyle="none", relief="flat", bd=0, selectborderwidth=0, font=self._f(1))
                elif cls == "Text":
                    w.configure(bg=CARD_ITEM, fg=FG, highlightthickness=1, highlightbackground=BORDER,
                                highlightcolor=FOCUS, padx=14, pady=12, relief="flat", bd=0,
                                insertbackground=FG, selectbackground=ACCENT, selectforeground=ON_ACCENT)
                elif cls == "Entry":
                    w.configure(bg=SURFACE, fg=FG, insertbackground=FG, highlightthickness=1,
                                highlightbackground=BORDER, highlightcolor=FOCUS, relief="flat")
        if title:
            first = next(iter(win.pack_slaves()), None)
            lbl = tk.Label(win, text=title, bg=CARD, fg=FG, font=self._f(4, "bold"), anchor="w")
            if first is not None:
                lbl.pack(fill="x", padx=16, pady=(16, 0), before=first)
            else:
                lbl.pack(fill="x", padx=16, pady=(16, 0))
            win._title_lbl = lbl

    def _format_help(self, box):
        """사용법: '· 항목: 설명' 줄마다 항목 이름을 굵게, 줄 사이 간격, 줄바꿈 들여쓰기."""
        with contextlib.suppress(Exception):
            box.tag_configure("head", font=self._f(0, "semi"), foreground=FG)
            box.tag_configure("item", spacing1=2, spacing3=10, lmargin1=0, lmargin2=12, foreground=MUTED)
            box.tag_raise("head")
            n = int(box.index("end-1c").split(".")[0])
            for i in range(1, n + 1):
                line = box.get(f"{i}.0", f"{i}.end")
                if not line.strip():
                    continue
                box.tag_add("item", f"{i}.0", f"{i}.end+1c")
                if line.startswith("· "):
                    m = re.match(r"· ([^:：]{1,40})[:：]", line)
                    if m:
                        box.tag_add("head", f"{i}.0", f"{i}.{m.end()}")

    def _fit(self, win, want_w, want_h, min_w=420, min_h=320):
        """하위 창 크기를 글자 크기에 맞춰 키우고 화면 안으로 클램프.
        큰 글씨에서 버튼 행이 창 밖으로 밀려 안 보이는 것 방지."""
        scale = (1.35 if self.fs > 10 else 1.0) * getattr(self, "_ui_scale", 1.0)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(int(want_w * scale), max(320, sw - 40))
        h = min(int(want_h * scale), max(320, sh - 80))
        win.geometry(f"{w}x{h}")
        win.minsize(min(int(min_w * scale), w), min(int(min_h * scale), h))

    def _build(self):
        F = lambda d=0, w="normal": self._f(d, w)
        # ---------- 하단 상태줄 (스크롤과 무관하게 항상 보임) ----------
        footer = tk.Frame(self, bg=HEADER, highlightthickness=1, highlightbackground=BORDER, highlightcolor=BORDER)
        footer.pack(side="bottom", fill="x")
        self._footer = footer
        self.bar = ThinBar(footer, track=SURFACE if THEME == "dark" else BORDER, fill=PROG, height=4, bg=HEADER)
        self.bar.pack(fill="x", padx=16, pady=(10, 8))
        _frow = tk.Frame(footer, bg=HEADER); _frow.pack(fill="x", padx=16, pady=(0, 10))
        self._footer_stats = tk.Label(_frow, text="", bg=HEADER, fg=MUTED, font=F(-1), anchor="e")
        self._footer_stats.pack(side="right")
        self.status = tk.Label(_frow, text="대기 중", bg=HEADER, fg=FG, anchor="w", font=F(),
                               wraplength=520, justify="left")
        self.status.pack(side="left", fill="x", expand=True)
        # 큰 글씨+작은 화면에서 아래쪽(기록 칸 등)이 잘리지 않게 메인 영역 전체를 스크롤 가능하게
        canvas = tk.Canvas(self, bg=BG, highlightthickness=0, yscrollincrement=24)
        vscroll = ttk.Scrollbar(self, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vscroll.set)
        vscroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        root = tk.Frame(canvas, bg=BG)
        win_id = canvas.create_window((0, 0), window=root, anchor="nw")
        self._scroll_canvas = canvas
        self._scroll_ready = False  # 첫 레이아웃 전 포커스 이벤트 무시
        def _sync(_e=None):
            # 내용이 창보다 짧으면 창 높이에 맞춰 채움 (기록 칸이 남는 공간 차지)
            h = max(root.winfo_reqheight(), canvas.winfo_height())
            canvas.itemconfigure(win_id, width=canvas.winfo_width(), height=h)
            canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), h))
        self._scroll_sync = _sync
        self._scroll_root = root
        root.bind("<Configure>", _sync)
        canvas.bind("<Configure>", _sync)
        def _wheel(e):
            try:
                if e.widget.winfo_toplevel() is not self:
                    return  # 하위 창(기록/대기열 등) 스크롤을 가로채지 않음
            except Exception:
                return
            if e.widget.winfo_class() in ("TCombobox", "Text", "Listbox"):
                return  # 콤보 값 변경/로그 이중 스크롤 방지 (61회차 재현)
            if getattr(e, "num", None) == 4:
                canvas.yview_scroll(-3, "units")
            elif getattr(e, "num", None) == 5:
                canvas.yview_scroll(3, "units")
            elif getattr(e, "delta", 0):
                canvas.yview_scroll(-3 if e.delta > 0 else 3, "units")
        self.bind_all("<MouseWheel>", _wheel)
        self.bind_all("<Button-4>", _wheel)
        self.bind_all("<Button-5>", _wheel)
        def _focus_visible(e):
            # Tab으로 아래쪽 위젯에 포커스가 가면 스크롤해서 보이게
            try:
                w = e.widget
                if w.winfo_toplevel() is not self or w is canvas:
                    return
                if not self._scroll_ready or canvas.winfo_height() < 50 or w.winfo_height() <= 1:
                    return  # 레이아웃 전 포커스 이벤트로 엉뚱하게 스크롤하지 않음
                y, node = 0, w
                while node is not root and node is not self:
                    y += node.winfo_y(); node = node.master
                if node is not root:
                    return
                top = canvas.canvasy(0); bottom = top + canvas.winfo_height()
                if y < top:
                    canvas.yview_moveto(max(0.0, (y - 16) / max(1, root.winfo_height())))
                elif y + w.winfo_height() > bottom:
                    canvas.yview_moveto(max(0.0, (y + w.winfo_height() + 16 - canvas.winfo_height()) / max(1, root.winfo_height())))
            except Exception:
                pass
        self.bind_all("<FocusIn>", _focus_visible)
        # ---------- 헤더 ----------
        header = tk.Frame(root, bg=HEADER); header.pack(fill="x")
        _hl = tk.Frame(header, bg=HEADER)
        _brand = tk.Frame(_hl, bg=HEADER); _brand.pack(anchor="w")
        _logo = tk.Canvas(_brand, width=30, height=30, bg=HEADER, highlightthickness=0)
        _logo.pack(side="left", padx=(0, 10))
        draw_round(_logo, 0, 0, 30, 30, 8, ACCENT)
        _logo.create_text(15, 15, text="↓", fill=ON_ACCENT, font=F(3, "bold"))
        tk.Label(_brand, text="영상 다운로드 로더", font=F(5, "bold"), bg=HEADER, fg=FG).pack(side="left")
        self._subtitle = tk.Label(_hl, text="영상·음악을 주소 하나로 받습니다", bg=HEADER, fg=MUTED, font=F(-1),
                                  wraplength=520, justify="left")
        self._subtitle.pack(anchor="w", pady=(3, 0))
        _hr = tk.Frame(header, bg=HEADER); _hr.pack(side="right", padx=(0, 14))
        b_hist = self._btn(_hr, "기록", self._history, ghost=HEADER); b_hist.pack(side="left", padx=2)
        b_adv = self._btn(_hr, "설정", self._advanced, ghost=HEADER); b_adv.pack(side="left", padx=2)
        b_web = self._btn(_hr, "브라우저 연동", self._browser_setup, ghost=HEADER); b_web.pack(side="left", padx=2)
        self._b_web = b_web
        b_help = self._btn(_hr, "도움말", self._help, ghost=HEADER); b_help.pack(side="left", padx=2)
        self._b_help = b_help
        self._b_hist, self._b_adv = b_hist, b_adv
        _hl.pack(side="left", padx=20, pady=(14, 14))  # 오른쪽 도구 버튼이 먼저 자리를 잡게 (큰 글씨에서 잘림 방지)
        self._header, self._header_right = header, _hr

        # ---------- 입력 카드 ----------
        card = tk.Frame(root, bg=CARD, highlightthickness=1, highlightbackground=BORDER, highlightcolor=BORDER)
        card.pack(fill="x", padx=16, pady=(14, 0))
        self._input_card = card
        tk.Frame(card, bg=CARD, height=12).pack(side="bottom")  # 카드 아래 여백
        top = tk.Frame(card, bg=CARD); top.pack(fill="x", padx=16, pady=(14, 0))
        self.mode_seg = Segmented(top, [("video", "▶  영상"), ("music", "♪  음악")], self._set_mode,
                                  font=F(0, "semi"), track=SURFACE, fg=FG, muted=MUTED, accent=ACCENT, bg=CARD)
        self.mode_seg.pack(side="left")
        # 저장 위치: 입력 칸 바로 위 오른쪽에 늘 보이게 (시판 다운로더처럼 받기 전에 확인)
        _fw = tk.Frame(top, bg=CARD); _fw.pack(side="right")
        tk.Label(_fw, text="저장 위치", bg=CARD, fg=MUTED, font=F(-1)).pack(side="left", padx=(0, 6))
        self.folder_lbl = self._btn(_fw, self._folder_text(), self._folder_menu, small=True)
        self.folder_lbl.pack(side="left")
        self._b_change = self.folder_lbl
        row = tk.Frame(card, bg=CARD); row.pack(fill="x", padx=16, pady=(12, 10))
        self._url_var = tk.StringVar()
        _ub = tk.Frame(row, bg=SURFACE, highlightthickness=2, highlightcolor=FOCUS, highlightbackground=BORDER)
        _ub.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.url = tk.Entry(_ub, textvariable=self._url_var, font=F(2), bg=SURFACE, fg=FG,
                            insertbackground=FG, relief="flat", highlightthickness=0, bd=0)
        self.url.pack(fill="x", expand=True, ipady=9, padx=(10, 6))
        self.url.bind("<FocusIn>", lambda e: _ub.config(highlightbackground=FOCUS), add="+")
        self.url.bind("<FocusOut>", lambda e: _ub.config(highlightbackground=BORDER), add="+")
        self.url.bind("<Return>", lambda e: None if e.state & 4 else self.add())  # Ctrl+Enter는 bind_all이 처리 (이중 추가 방지)
        self.url.bind("<KeyRelease>", lambda e: self._thumb_url_changed(), add="+")
        self.url.focus_set()
        # 빈 주소 칸 안내문 (입력값에는 들어가지 않는 겹친 라벨)
        self._url_ph = tk.Label(_ub, text="여기에 영상이나 사이트 주소를 붙여넣으세요 (여러 개 가능)",
                                bg=SURFACE, fg=PLACEHOLDER, font=F(1), cursor="xterm")
        self._url_ph.bind("<Button-1>", lambda e: (self.url.focus_set(), self.url.icursor("end"), "break")[2])
        self._url_var.trace_add("write", lambda *_: (self._sync_url_placeholder(), self._auto_preview_soon()))
        self.after_idle(self._sync_url_placeholder)
        b_paste = self._btn(row, "붙여넣기", self.paste); b_paste.pack(side="left", padx=(0, 6))
        self._dl_btn = self._btn(row, "다운로드", self.add, accent=True)
        self._dl_btn.config(padx=22); self._dl_btn.pack(side="left")
        self._b_paste = b_paste

        # 옵션: 영상/음악 탭마다 다른 줄 (좁으면 다음 줄로 흘러내림)
        self.audio = tk.BooleanVar(value=self.settings.get("mode") == "music")
        self.playlist = tk.BooleanVar(value=self.settings.get("playlist", False))
        self.subs = tk.BooleanVar(value=self.settings.get("subtitles", False))
        self.open_done = tk.BooleanVar(value=self.settings.get("open_when_done", False))
        self.large_font = tk.BooleanVar(value=self.settings.get("large_font", False))
        self.music_cover = tk.BooleanVar(value=self.settings.get("music_cover", True))
        self.music_tags = tk.BooleanVar(value=self.settings.get("music_tags", True))
        optwrap = tk.Frame(card, bg=CARD); optwrap.pack(fill="x", padx=16)
        self._optwrap = optwrap
        optwrap.bind("<Configure>", lambda e: self.after_idle(self._layout_options), add="+")
        def _group(parent, label, widget_factory):
            g = tk.Frame(parent, bg=CARD)
            tk.Label(g, text=label, bg=CARD, fg=MUTED, font=F(-1)).pack(side="left", padx=(0, 6))
            w = widget_factory(g); w.pack(side="left")
            return g, w
        self._cookie_labels = {"chrome": "Chrome", "edge": "Edge", "firefox": "Firefox", "none": "사용 안 함"}
        _dd = lambda g, values, labels=None, chars=None: Dropdown(g, values, labels=labels, font=F(), bg=SURFACE, fg=FG,
                                                                  highlightbackground=CARD, menu_font=F(),
                                                                  minwidth_chars=chars, pady=6)
        # 영상 줄
        ov = om = optwrap  # 영상·음악 옵션은 한 판에서 격자로 흘려 놓는다 (_flow_options)
        g_q, self.quality = _group(ov, "화질", lambda g: _dd(g, QUALITIES))
        g_f, self.fmt = _group(ov, "형식", lambda g: _dd(g, list(VIDEO_FORMATS), {"mp4": "MP4", "webm": "WebM", "mkv": "MKV"}))
        g_c, self.cookies = _group(ov, "로그인", lambda g: _dd(g, list(self._cookie_labels.values())))
        self._cb_play = CheckBox(ov, "재생목록 전체", self.playlist, font=F(), fg=FG, bg=CARD, box=SURFACE, accent=ACCENT, border=CHECK_BORDER)
        self._cb_subs = CheckBox(ov, "자막 같이", self.subs, font=F(), fg=FG, bg=CARD, box=SURFACE, accent=ACCENT, border=CHECK_BORDER)
        self.quality.set(self.settings.get("quality", "최고화질"))
        self.fmt.set(self.settings.get("format") if self.settings.get("format") in VIDEO_FORMATS else "mp4")
        self.cookies.set(self._cookie_labels.get(self.settings.get("cookies", "chrome"), "Chrome"))
        self._opt_video_items = [g_q, g_f, g_c, self._cb_play, self._cb_subs]
        # 음악 줄
        _mf_labels = {"mp3": "MP3", "m4a": "M4A (AAC)", "opus": "Opus", "flac": "FLAC (무손실)", "wav": "WAV (무손실)"}
        _aq_labels = {"320": "320kbps", "256": "256kbps", "192": "192kbps", "128": "128kbps", "best": "원본 그대로"}
        g_mf, self.mfmt = _group(om, "형식", lambda g: _dd(g, list(AUDIO_FORMATS), _mf_labels))
        g_aq, self.aq = _group(om, "음질", lambda g: _dd(g, list(AUDIO_QUALITIES), _aq_labels))
        self._cb_play_m = CheckBox(om, "재생목록 전체", self.playlist, font=F(), fg=FG, bg=CARD, box=SURFACE, accent=ACCENT, border=CHECK_BORDER)
        self._cb_cover = CheckBox(om, "앨범 커버 넣기", self.music_cover, font=F(), fg=FG, bg=CARD, box=SURFACE, accent=ACCENT, border=CHECK_BORDER)
        self._cb_tags = CheckBox(om, "곡 정보(제목·가수) 넣기", self.music_tags, font=F(), fg=FG, bg=CARD, box=SURFACE, accent=ACCENT, border=CHECK_BORDER)
        self.mfmt.set(self.settings.get("music_format", "mp3"))
        self.aq.set(self.settings.get("audio_quality", "320"))
        self._opt_music_items = [g_mf, g_aq, g_c, self._cb_play_m, self._cb_cover, self._cb_tags]
        def _aq_state(*_):
            # 무손실 형식은 음질(kbps)을 쓰지 않는다
            self.aq.config(state="disabled" if self.mfmt.get() in ("flac", "wav") else "normal")
        self.mfmt.bind("<<ComboboxSelected>>", _aq_state, add="+")
        _aq_state()
        # 옛 이름 호환 (정보 확인 잠금 등)
        self._cb_audio = None
        self._cb_open = self._cb_large = None
        def _save_soon(*_):
            if getattr(self, "_save_after", None):
                self.after_cancel(self._save_after)
            self._save_after = self.after(600, lambda: self.collect_settings())
        self._save_soon = _save_soon
        for var in (self.playlist, self.subs, self.open_done, self.large_font, self.music_cover, self.music_tags):
            var.trace_add("write", _save_soon)
        for combo in (self.quality, self.cookies, self.fmt, self.mfmt, self.aq):
            combo.bind("<<ComboboxSelected>>", lambda e: _save_soon(), add="+")
        # 정보 확인 뒤 옵션을 바꾸면 캡션·상태줄이 옛 설정 기준이 되지 않게 (69회차 B)
        for var in (self.audio, self.playlist, self.subs):
            var.trace_add("write", lambda *_: self._mark_preview_stale())
        for combo in (self.quality, self.cookies, self.fmt, self.mfmt, self.aq):
            combo.bind("<<ComboboxSelected>>", lambda e: self._mark_preview_stale(), add="+")

        row2 = tk.Frame(card, bg=CARD); row2.pack(fill="x", padx=16, pady=(12, 0))
        b_find = self._btn(row2, "사이트에서 영상 찾기", self._find_videos, small=True); b_find.pack(side="left")
        b_prev = self._btn(row2, "영상 정보 확인", self._preview, small=True); b_prev.pack(side="left", padx=(6, 0))
        self._prev_btn = b_prev
        self._b_find = b_find
        self.adv_lbl = tk.Label(row2, text="", bg=CARD, fg=MUTED, anchor="e", font=F(-1), wraplength=360, justify="right")
        self.adv_lbl.pack(side="right")
        self._sync_adv_label()
        self._row2, self._row2_left, self._row2_right = row2, [b_find, b_prev], []
        self._row2b = tk.Frame(card, bg=CARD)
        self._row2_wrapped = False
        # 썸네일 미리보기 (정보 확인 성공 시에만 표시, 실패하면 조용히 생략)
        self._thumb_frame = tk.Frame(card, bg=CARD)
        self._thumb_lbl = tk.Label(self._thumb_frame, bg=CARD)
        self._thumb_lbl.pack(side="left")
        self._thumb_cap = tk.Label(self._thumb_frame, text="", bg=CARD, fg=MUTED, font=F(),
                                   wraplength=320, justify="left")
        self._thumb_cap.pack(side="left", padx=(10, 0), anchor="n")
        self._thumb_img = None

        # ---------- 다운로드 목록: 크롬식 탭 + 붙은 판 ----------
        dl_head = tk.Frame(root, bg=BG); dl_head.pack(fill="x", padx=16, pady=(20, 0))
        self._card_tab = "all"
        self._tabbar = TabBar(dl_head, [("all", "전체"), ("active", "받는 중"), ("queued", "대기"),
                                        ("done", "완료"), ("failed", "실패")], self._set_card_tab,
                              font=F(), font_sel=F(0, "semi"), panel=CARD, fg=FG, muted=MUTED, hover=TAB_HOVER,
                              border=BORDER, accent=ACCENT, pill=TAB_PILL, bg=BG)
        self._tabbar.pack(side="left", anchor="s")
        _sf = tk.Frame(root, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER, highlightcolor=BORDER)  # 좁으면 판 안으로 옮김
        _sf.pack(in_=dl_head, side="right", pady=(0, 6))
        self._search_frame, self._search_wrapped = _sf, False
        tk.Label(_sf, text="⌕", bg=SURFACE, fg=MUTED, font=F(1)).pack(side="left", padx=(8, 2))
        self._search_var = tk.StringVar()
        self._search = tk.Entry(_sf, textvariable=self._search_var, width=18, font=F(-1), bg=SURFACE, fg=FG,
                                insertbackground=FG, relief="flat", highlightthickness=0, bd=0)
        self._search.pack(side="left", ipady=5, padx=(0, 8))
        _sph = tk.Label(_sf, text="제목·주소 검색", bg=SURFACE, fg=PLACEHOLDER, font=F(-1), cursor="xterm")
        def _sync_sph(*_):
            if not _sph.winfo_exists():
                return  # 테마를 바꿔 화면을 다시 그린 뒤 남은 옛 호출
            if self._search_var.get() or self.focus_get() is self._search:
                _sph.place_forget()
            else:
                _sph.place(in_=self._search, x=1, rely=0.5, anchor="w")
        _sph.bind("<Button-1>", lambda e: (self._search.focus_set(), "break")[1])
        self._search.bind("<FocusIn>", _sync_sph, add="+"); self._search.bind("<FocusOut>", _sync_sph, add="+")
        self._search.bind("<Escape>", lambda e: (self._search_var.set(""), self.url.focus_set(), "break")[2])
        self.after_idle(_sync_sph)
        self._search_var.trace_add("write", lambda *_: (_sync_sph(), self._render_cards(force=True)))
        panel = tk.Frame(root, bg=CARD); panel.pack(fill="x", padx=16)
        self._panel = panel
        _raise(_sf)
        self._search_row = tk.Frame(panel, bg=CARD)
        acts = tk.Frame(panel, bg=CARD); acts.pack(fill="x", padx=12, pady=(12, 4))
        self._srow = acts
        self._srowb = tk.Frame(panel, bg=CARD)
        _sb = lambda text, cmd: self._btn(panel, text, cmd, small=True)  # 판 기준: 둘째 줄로 옮길 수 있게
        self.resume_btn = _sb("대기열 멈춤", lambda: self._toggle_pause(self.resume_btn))
        self.cancel_btn = _sb("현재 항목 취소", self.cancel_current)
        self.cancel_btn.config(state="disabled")
        self._b_queue = _sb("순서 편집", self._queue_window)
        self._b_clear = _sb("대기열 비우기", self.clear_queue)
        self._b_open_dir = _sb("폴더 열기", lambda: self.open_folder())
        self._b_clear_done = _sb("완료 목록 지우기", self._clear_done_list)
        self._b_del_done = _sb("완료 파일 삭제", self._delete_done_files)
        self._b_retry_all = _sb("실패 모두 다시 받기", lambda: (self._retry_failed(lambda: None), self._render_cards(force=True)))
        self._b_clear_failed = _sb("실패 목록 지우기", self._clear_failed_list)
        self._b_faillog = _sb("실패 기록 폴더", self._open_failure_dir)
        self._b_del_done.config(fg=DANGER)
        self._acts_hint = tk.Label(panel, text="", bg=CARD, fg=MUTED, font=F(-1))
        self._tab_actions = {
            "all": ([self.resume_btn, self.cancel_btn], [self._b_clear_done]),
            "active": ([self.cancel_btn, self.resume_btn], []),
            "queued": ([self.resume_btn, self._b_queue], [self._b_clear]),
            "done": ([self._b_open_dir], [self._b_del_done, self._b_clear_done]),
            "failed": ([self._b_retry_all, self._b_faillog], [self._b_clear_failed]),
        }
        self._srow_wrapped = False
        self._srow_move, self._srow_stay = [], []
        self._list = tk.Frame(panel, bg=CARD)
        self._list.pack(fill="x", padx=12, pady=(4, 12))
        self._cards = {}  # key -> {"frame", "sig", ...}
        self._card_order = ()
        self._recent = []  # 끝난 항목 기록(완료/실패/취소), 최근 200개
        self._recent_seq = 0
        self._active_meta = {}
        self._current_job_id = None
        self._active_pct, self._active_text = 0.0, ""
        self._card_empty = tk.Label(self._list, text="", bg=CARD, fg=MUTED, font=F(1), justify="center")
        self._card_more = tk.Label(self._list, text="", bg=CARD, fg=MUTED, font=F(), anchor="w")

        # ---------- 자세한 기록(접힘) ----------
        logrow = tk.Frame(root, bg=BG); logrow.pack(fill="x", padx=16, pady=(14, 2))
        self._log_shown = False
        self._log_toggle = tk.Button(logrow, text="▸ 실행 로그 자세히 보기", relief="flat", bd=0, bg=BG, fg=MUTED,
                                     activebackground=BG, activeforeground=FG, cursor="hand2",
                                     font=F(-1), highlightthickness=2, highlightcolor=FOCUS,
                                     highlightbackground=BG, command=self._toggle_log)
        self._log_toggle.bind("<Return>", lambda e: (self._log_toggle.invoke(), "break")[1])
        self._log_toggle.pack(side="left")
        self.logbox = self._text_with_scroll(root, height=8, width=60, highlightthickness=2, highlightcolor=FOCUS, highlightbackground=BG)
        self._readonly(self.logbox)
        self._log_anchor = logrow
        tk.Frame(root, bg=BG, height=14).pack(side="bottom")

        Tooltip(self.url, "영상 주소(URL)나 영상이 있는 사이트 주소를 붙여넣는 칸입니다. 여러 개를 공백으로 나눠 넣어도 됩니다.",
                suppress_initial_focus="always")  # 칸 안 안내문이 같은 내용을 늘 보여 준다
        Tooltip(self.quality, "받을 화질입니다. 높을수록 파일이 큽니다.")
        Tooltip(self.cookies, lambda: "쿠키 파일을 쓰고 있어 브라우저 선택은 무시됩니다. [설정]에서 쿠키 파일을 비우면 고를 수 있습니다."
                if str(self.settings.get("cookie_file") or "").strip()
                else "브라우저 로그인 상태로 요청합니다. 브라우저에서만 재생되는 영상일 때 필요합니다. 필요 없으면 '사용 안 함'이 더 빠릅니다.")
        Tooltip(self.fmt, "저장할 영상 파일 종류입니다. 보통 MP4면 됩니다.")
        Tooltip(self.mfmt, "음원 파일 종류입니다. 어디서나 재생되는 MP3가 무난하고, M4A·Opus는 원본을 다시 인코딩하지 않아 음질 손실이 없습니다.")
        Tooltip(self.aq, lambda: "무손실 형식은 음질 설정을 쓰지 않습니다." if self.mfmt.get() in ("flac", "wav")
                else "MP3 비트레이트입니다. '원본 그대로'는 M4A·Opus에서 다시 인코딩하지 않고, MP3에서는 최고 VBR로 만듭니다.")
        for w, t in ((self._cb_play, "재생목록 주소면 목록 전체를 받습니다. 끄면 영상 1개만 받습니다."),
                     (self._cb_play_m, "재생목록 주소면 목록 전체를 음원으로 받습니다."),
                     (self._cb_subs, "한국어/영어 자막이 있으면 같이 저장합니다."),
                     (self._cb_cover, "영상 썸네일을 음원 파일의 앨범 커버로 넣습니다 (WAV는 지원 안 됨)."),
                     (self._cb_tags, "제목·가수(채널)·날짜를 음원 파일 정보(태그)에 넣습니다.")):
            w._fs = self.fs; Tooltip(w, t)
        self.folder_lbl._fs = self.fs
        Tooltip(self.folder_lbl, lambda: f"저장 위치: {self._mode_folder()}\n누르면 열기·바꾸기를 고를 수 있습니다.")
        self.adv_lbl._fs = self.fs
        Tooltip(self.adv_lbl, "설정 요약입니다. 오른쪽 위 [설정]에서 바꿉니다.")
        for w in (self.url, self.quality, self.cookies, self.fmt, self.mfmt, self.aq):
            w._fs = self.fs
        for combo in (self.quality, self.cookies, self.fmt, self.mfmt, self.aq):
            # 위젯 바인딩이 클래스 바인딩보다 먼저라 휠 값 변경을 실제로 막는다
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                combo.bind(seq, lambda e: "break")
        root.bind("<Configure>", lambda e: self.after_idle(self._layout_options), add="+")
        self.after_idle(self._layout_options)
        for w, t in ((self._b_paste, "복사한 영상 주소를 붙여넣습니다."),
                     (self._dl_btn, lambda: "영상 정보를 확인하는 중입니다. 끝나면 다운로드를 누르세요."
                      if getattr(self, "_preview_busy", False)
                      else ("음원만 뽑아 음악 폴더에 받습니다." if self._mode() == "music"
                            else "입력한 영상을 대기열에 넣어 받기 시작합니다. 사이트 주소면 그 페이지의 영상을 찾아 받습니다.")),
                     (b_find, "사이트·게시글·채널·재생목록 주소에서 받을 수 있는 영상을 모두 찾아 골라 받습니다."),
                     (b_prev, "받기 전에 제목·길이·용량·썸네일을 확인합니다."),
                     (b_adv, "속도·프록시·쿠키 파일·파일 이름 등 설정을 바꿉니다."),
                     (b_hist, "이전 다운로드 기록을 검색합니다."),
                     (b_web, "크롬·엣지에서 보고 있는 영상을 버튼 한 번으로 이 앱에 보내는 확장 프로그램을 설치합니다."),
                     (b_help, "사용법과 단축키를 봅니다 (F1)."),
                     (self.resume_btn, lambda: "멈춘 대기열을 다시 시작합니다." if self.jobs.is_paused()
                      else "지금 받는 영상이 끝나면 다음 항목으로 넘어가지 않고 멈춥니다."),
                     (self._b_queue, "기다리는 영상을 한 창에서 보고 순서를 바꿉니다."),
                     (self._b_clear, "기다리는 영상을 모두 뺍니다. 받는 중인 영상은 [현재 항목 취소]로 멈춥니다."),
                     (self._b_clear_done, "완료한 항목을 목록에서만 지웁니다. 받은 파일은 그대로 있습니다."),
                     (self._b_del_done, "완료한 영상 파일을 휴지통으로 보내고 목록에서도 지웁니다. 휴지통에서 되살릴 수 있습니다."),
                     (self._b_retry_all, "실패한 영상을 모두 대기열에 다시 넣습니다."),
                     (self._b_clear_failed, "실패한 항목을 목록에서 지웁니다."),
                     (self._b_faillog, "실패할 때마다 만들어진 원인 기록 파일 폴더를 엽니다."),
                     (self.cancel_btn, lambda: "영상 정보를 확인하는 중이라 취소는 정보 확인 취소 버튼으로 합니다."
                      if getattr(self, "_preview_busy", False)
                      else "받는 중인 영상을 취소합니다." if str(self.cancel_btn.cget("state")) != "disabled"
                      else "지금은 취소할 영상이 없습니다.")):
            w._fs = self.fs; Tooltip(w, t)
        self._attach_context_menus()
        self._entry_menu_for(self._search)
        self._set_mode(self.settings.get("mode", "video"), save=False)
        self._show_tab_actions()
        self._apply_main_tab_order()
        self._style_tabs()
        if not getattr(self, "_cards_tick_on", False):  # 테마를 바꿔 다시 그려도 주기 작업은 하나만
            self._cards_tick_on = True
            self.after(300, self._cards_tick)

    # ---------- 모드(영상/음악) ----------
    def _mode(self):
        seg = getattr(self, "mode_seg", None)
        return seg.get() if seg is not None else self.settings.get("mode", "video")

    def _mode_folder(self):
        from core import music_out_dir
        return music_out_dir(self.settings) if self._mode() == "music" else str(self.settings["out_dir"])

    def _set_mode(self, mode, save=True):
        mode = "music" if mode == "music" else "video"
        if getattr(self, "_preview_busy", False) and save:
            self.mode_seg.select(self.settings.get("mode", "video"))
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 바꾸세요."); return
        self.mode_seg.select(mode)
        self.settings["mode"] = mode
        self.audio.set(mode == "music")
        self._opt_items_now = self._opt_music_items if mode == "music" else self._opt_video_items
        self._url_ph.config(text="음원을 뽑을 영상이나 사이트 주소를 붙여넣으세요 (여러 개 가능)" if mode == "music"
                            else "여기에 영상이나 사이트 주소를 붙여넣으세요 (여러 개 가능)")
        self._dl_btn.config(text="음원 받기" if mode == "music" else "다운로드")
        self._sync_folder_chip()
        self._flow_options(force=True)
        self._mark_preview_stale()
        if save:
            self._save_soon()
        self._apply_main_tab_order()

    def _flow_options(self, force=False):
        """옵션 묶음을 창 너비에 맞춰 줄바꿈해서 놓는다(흐름 배치)."""
        items = getattr(self, "_opt_items_now", None)
        wrap = getattr(self, "_optwrap", None)
        if not items or wrap is None:
            return
        avail = wrap.winfo_width()
        if avail <= 1:
            avail = 700
        key = (avail // 8, tuple(id(i) for i in items))
        if not force and key == getattr(self, "_flow_key", None):
            return
        self._flow_key = key
        parent = wrap
        for w in set(self._opt_video_items + self._opt_music_items):
            w.grid_forget()
        x, r, c = 0, 0, 0
        for w in items:
            need = w.winfo_reqwidth() + 14
            if x and x + need > avail:
                r, c, x = r + 1, 0, 0
            w.grid(in_=parent, row=r, column=c, sticky="w", padx=(0, 14), pady=(0, 8))
            c += 1
            x += need

    def _sync_folder_chip(self):
        lbl = getattr(self, "folder_lbl", None)
        if lbl is not None:
            lbl.config(text=self._folder_text())

    def _folder_menu(self):
        m = tk.Menu(self, tearoff=0, font=self._f())
        m.add_command(label="폴더 열기", command=lambda: self.open_folder())
        m.add_command(label="다른 폴더로 바꾸기…", command=self.change_folder)
        m.add_separator()
        m.add_command(label="기본 위치로 되돌리기", command=self._reset_folder)
        try:
            w = self.folder_lbl
            m.tk_popup(w.winfo_rootx(), w.winfo_rooty() + w.winfo_height() + 2)
        finally:
            m.grab_release()

    def _reset_folder(self):
        from core import DEFAULT_OUT
        key = "music_dir" if self._mode() == "music" else "out_dir"
        self.settings[key] = "" if key == "music_dir" else str(DEFAULT_OUT)
        if save_settings(self.settings, base=self._settings_base):
            self._settings_base = dict(self.settings)
        self._sync_folder_chip()
        self.status.config(text=f"저장 위치를 기본 폴더로 되돌렸습니다: {self._mode_folder()}")

    # ---------- 목록 탭별 묶음 동작 ----------
    def _show_tab_actions(self):
        acts = getattr(self, "_srow", None)
        if acts is None:
            return
        for w in acts.pack_slaves() + self._srowb.pack_slaves():
            w.pack_forget()
        self._srowb.pack_forget(); self._srow_wrapped = False
        left, right = self._tab_actions.get(getattr(self, "_card_tab", "all"), ([], []))
        for b in left:
            b.pack(in_=acts, side="left", padx=(0, 6)); _raise(b)
        for b in reversed(right):
            b.pack(in_=acts, side="right", padx=(6, 0)); _raise(b)
        self._acts_hint.pack(in_=acts, side="left", padx=(6, 0)); _raise(self._acts_hint)
        self.after_idle(self._layout_options)
        self._sync_tab_actions()
        self._apply_main_tab_order()

    def _sync_tab_actions(self):
        """묶음 버튼 사용 가능 여부를 목록 상태에서 파생."""
        done = [r for r in self._recent if r.get("state") in ("ok", "partial")]
        failed = [r for r in self._recent if r.get("state") == "failed"]
        has_files = any(os.path.isfile(f) for r in done for f in (r.get("files") or []) if not f.endswith(".txt"))
        self._b_clear_done.config(state="normal" if done else "disabled")
        self._b_del_done.config(state="normal" if has_files else "disabled")
        self._b_retry_all.config(state="normal" if self._failed else "disabled")
        self._b_clear_failed.config(state="normal" if (failed or self._failed) else "disabled")
        self._b_clear.config(state="normal" if len(self.jobs) else "disabled")
        self._b_queue.config(state="normal" if len(self.jobs) else "disabled")
        tab = getattr(self, "_card_tab", "all")
        hint = ""
        if tab == "queued" and len(self.jobs) > 1:
            hint = "카드의 ↑ ↓로 순서를 바꿀 수 있습니다"
        elif tab == "done" and done:
            hint = "두 번 누르면 재생"
        self._acts_hint.config(text=hint)

    def _clear_done_list(self):
        n = sum(1 for r in self._recent if r.get("state") in ("ok", "partial", "cancelled"))
        if not n:
            self.status.config(text="지울 완료 항목이 없습니다."); return
        self._recent = [r for r in self._recent if r.get("state") not in ("ok", "partial", "cancelled")]
        self.status.config(text=f"완료 항목 {n}개를 목록에서 지웠습니다. (받은 파일은 그대로 있습니다)")
        self._render_cards(force=True)

    def _delete_done_files(self):
        from core import move_to_trash
        recs = [r for r in self._recent if r.get("state") in ("ok", "partial")]
        files = [f for r in recs for f in (r.get("files") or []) if os.path.isfile(f) and not f.endswith(".txt")]
        if not files:
            self.status.config(text="지울 완료 파일이 없습니다."); return
        total = 0
        for f in files:
            with contextlib.suppress(OSError):
                total += os.path.getsize(f)
        names = "\n".join("· " + os.path.basename(f) for f in files[:8]) + (f"\n… 외 {len(files) - 8}개" if len(files) > 8 else "")
        if not messagebox.askyesno("완료 파일 삭제",
                                   f"완료한 파일 {len(files)}개({human_size(total)})를 휴지통으로 보낼까요?\n"
                                   f"목록에서도 지웁니다. 휴지통에서 되살릴 수 있습니다.\n\n{names}",
                                   default="no", parent=self):
            return
        moved, failed = move_to_trash(files)
        gone = {f for f in files if f not in failed}
        self._recent = [r for r in self._recent if not (r.get("state") in ("ok", "partial")
                                                         and any(f in gone for f in (r.get("files") or [])))]
        msg = f"{moved}개 파일을 휴지통으로 보냈습니다."
        if failed:
            msg += f" {len(failed)}개는 사용 중이거나 권한이 없어 지우지 못했습니다."
        self.status.config(text=msg); self.write(msg)
        self._render_cards(force=True)

    def _clear_failed_list(self):
        n = sum(1 for r in self._recent if r.get("state") == "failed")
        n_retry = len(self._failed)
        if not (n or n_retry):
            self.status.config(text="지울 실패 항목이 없습니다."); return
        self._recent = [r for r in self._recent if r.get("state") != "failed"]
        if self._failed:
            self._failed = []
            self._persist_queue()
        self.status.config(text=f"실패 항목 {max(n, n_retry)}개를 목록에서 지웠습니다.")
        self._render_cards(force=True)

    def _card_move(self, jid, delta):
        if self.jobs.move(jid, delta):
            self._persist_queue(debounce=True)
            self._render_cards(force=True)

    def _attach_context_menus(self):
        def menu_for(widget, items):
            menu = tk.Menu(widget, tearoff=0)
            for item in items:
                label, cmd = item[0], item[1]
                if label is None:
                    menu.add_separator()
                else:
                    menu.add_command(label=label, command=cmd)
            def show(e):
                try:
                    # 우클릭한 행을 먼저 선택해야 복사/삭제 대상이 어긋나지 않는다 (65회차 B)
                    if isinstance(widget, tk.Listbox) and getattr(e, "y", None) is not None:
                        idx = widget.nearest(e.y)
                        if 0 <= idx < widget.size():
                            widget.selection_clear(0, "end")
                            widget.selection_set(idx); widget.activate(idx)
                    widget.focus_set()
                    for i, item in enumerate(items):
                        if len(item) > 2 and item[2] is not None:
                            with contextlib.suppress(Exception):
                                menu.entryconfig(i, state="normal" if item[2]() else "disabled")
                    menu.tk_popup(e.x_root, e.y_root)
                finally:
                    menu.grab_release()
                return "break"
            widget.bind("<Button-3>", show)
            widget.bind("<Button-2>", show)
            widget.bind("<Shift-F10>", lambda e: show(type("E", (), {
                "x_root": widget.winfo_rootx() + 10, "y_root": widget.winfo_rooty() + 10,
                "y": None})()))
            widget.bind("<Menu>", lambda e: show(type("E", (), {
                "x_root": widget.winfo_rootx() + 10, "y_root": widget.winfo_rooty() + 10,
                "y": None})()))
            return menu
        def copy_text(text):
            self.clipboard_clear(); self.clipboard_append(text)
        menu_for(self.url, [
            ("붙여넣기", self.paste),
            ("복사", lambda: copy_text(self.url.selection_get() if self.url.selection_present() else self.url.get()),
             lambda: bool(self.url.get())),
            ("전체 선택", lambda: self.url.select_range(0, "end")),
            (None, None),
            ("지우기", lambda: (self.url.delete(0, "end"), self._thumb_url_changed())),
        ])
        menu_for(self.logbox, [
            ("복사", lambda: copy_text(self.logbox.selection_get() if self.logbox.tag_ranges("sel") else self.logbox.get("1.0", "end-1c")),
             lambda: bool(self.logbox.tag_ranges("sel"))),
            ("전체 선택", lambda: self.logbox.tag_add("sel", "1.0", "end")),
        ])
        self._context_menu_for = menu_for
        self._copy_text = copy_text
        def entry_menu(entry, on_change=None, allow_copy=True):
            """검색/고급 설정 입력 칸 공통 우클릭 메뉴 (69회차 B).
            비밀번호처럼 가린 칸은 복사 항목을 넣지 않는다."""
            def _changed():
                if on_change:
                    on_change()
            def _paste():
                entry.event_generate("<<Paste>>"); _changed()
            def _clear():
                entry.delete(0, "end"); _changed()
            items = [("붙여넣기", _paste)]
            if allow_copy:
                items.append(("복사", lambda: copy_text(
                    entry.selection_get() if entry.selection_present() else entry.get()),
                    lambda: bool(entry.get())))
            items += [("전체 선택", lambda: entry.select_range(0, "end")),
                      (None, None),
                      ("지우기", _clear, lambda: bool(entry.get()))]
            return menu_for(entry, items)
        self._entry_menu_for = entry_menu

    def _layout_options(self, _e=None):
        """창 너비에 맞춰 옵션을 흘려 놓고, 좁으면 목록 묶음 버튼(오른쪽 묶음)과 검색 칸을 다음 줄로 접는다.
        넓어지면 원래 자리로 (히스테리시스로 경계에서 떨지 않게)."""
        try:
            self._flow_options()
            avail = self._optwrap.winfo_width()
            if avail <= 1:
                return
            _focus = self.focus_get()
            _before = (self._srow_wrapped, getattr(self, "_search_wrapped", False))
            # 목록 탭 막대: 좁으면 탭 여백을 줄인다
            tb, head = self._tabbar, self._tabbar.master
            hw = head.winfo_width()
            if hw > 1:
                pad = tb._st["padx"]
                if pad > 10 and tb.winfo_reqwidth() + 8 > hw:
                    tb._st["padx"] = 10; tb._draw()
                elif pad < 16 and tb.winfo_reqwidth() + 6 * len(tb.keys()) * 2 + 60 < hw:
                    tb._st["padx"] = 16; tb._draw()
            # 검색 칸: 탭 옆에 자리가 없으면 판 안 첫 줄로
            sf, wrapped_s = self._search_frame, getattr(self, "_search_wrapped", False)
            if hw > 1:
                need = tb.winfo_reqwidth() + sf.winfo_reqwidth() + 16
                if not wrapped_s and need > hw:
                    sf.pack_forget()
                    self._search_row.pack(fill="x", padx=12, pady=(12, 0), before=self._srow)
                    sf.pack(in_=self._search_row, side="right"); _raise(sf)
                    self._search_wrapped = True
                elif wrapped_s and need + 40 <= hw:
                    sf.pack_forget(); self._search_row.pack_forget()
                    sf.pack(in_=head, side="right", pady=(0, 6)); _raise(sf)
                    self._search_wrapped = False
            # 묶음 버튼 줄
            acts, actsb = self._srow, self._srowb
            left, right = self._tab_actions.get(self._card_tab, ([], []))
            w_av = acts.winfo_width()
            if w_av > 1 and right:
                need = sum(b.winfo_reqwidth() + 6 for b in left + right) + self._acts_hint.winfo_reqwidth() + 12
                if not self._srow_wrapped and need > w_av:
                    actsb.pack(fill="x", padx=12, pady=(0, 4), after=acts)
                    for b in right:
                        b.pack_forget(); b.pack(in_=actsb, side="left", padx=(0, 6)); _raise(b)
                    self._srow_wrapped = True
                elif self._srow_wrapped and need + 40 <= w_av:
                    for b in reversed(right):
                        b.pack_forget(); b.pack(in_=acts, side="right", padx=(6, 0)); _raise(b)
                    actsb.pack_forget()
                    self._srow_wrapped = False
            # 긴 상태 문구 줄바꿈 폭도 창 너비에 맞춘다 (고정 520은 최소 창에서 넘침)
            wrap = max(240, avail - 4)
            for lbl in (getattr(self, "adv_lbl", None), getattr(self, "_subtitle", None)):
                if lbl is not None and int(lbl.cget("wraplength") or 0) != wrap:
                    lbl.config(wraplength=wrap)
            _st = getattr(self, "status", None)
            if _st is not None:
                _sw = max(200, self._footer.winfo_width() - self._footer_stats.winfo_reqwidth() - 60)
                if int(_st.cget("wraplength") or 0) != _sw:
                    _st.config(wraplength=_sw)
            adv = getattr(self, "adv_lbl", None)
            if adv is not None:
                _aw = max(160, avail - sum(b.winfo_reqwidth() + 8 for b in self._row2_left) - 20)
                if int(adv.cget("wraplength") or 0) != _aw:
                    adv.config(wraplength=_aw)
            _hdr, _hdr_r = getattr(self, "_header", None), getattr(self, "_header_right", None)
            if _hdr is not None and _hdr_r is not None and _hdr.winfo_width() > 1:
                _sw = max(200, _hdr.winfo_width() - _hdr_r.winfo_reqwidth() - 60)
                if int(self._subtitle.cget("wraplength") or 0) != _sw:
                    self._subtitle.config(wraplength=_sw)
            _cap = getattr(self, "_thumb_cap", None)
            if _cap is not None:
                _cw = max(140, avail - 340)
                if int(_cap.cget("wraplength") or 0) != _cw:
                    _cap.config(wraplength=_cw)
            lw = self._list.winfo_width()
            if lw > 1:
                compact = lw < 600
                if compact != getattr(self, "_card_compact", False):
                    self._card_compact = compact
                    for c in list(self._cards.values()):
                        with contextlib.suppress(Exception):
                            c["frame"].destroy()
                    self._cards = {}
                    self._render_cards(force=True)
                elif abs(lw - getattr(self, "_cards_fit_w", lw)) > 24:
                    for c in self._cards.values():
                        if c.get("acts") is not None:
                            self._fit_card_text(c["frame"], c["acts"], c["title"], c["sub"], c["meta"])
                self._cards_fit_w = lw
            if _before != (self._srow_wrapped, getattr(self, "_search_wrapped", False)):
                self._apply_main_tab_order()
                _hist = (getattr(self, "_layout_hist", []) + [(avail, self._srow_wrapped)])[-6:]
                self._layout_hist = _hist
                if _hist.count(_hist[-1]) < 3:  # 진동 감지 시 재예약 중단 (동결 방지)
                    self.after_idle(self._layout_options)
                if _focus is not None and _focus.winfo_exists() and self.focus_get() is None:
                    _focus.focus_set()  # 접히며 잃은 키보드 포커스 복원
        except Exception:
            pass

    def _icon(self):
        try:
            import sys
            base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))  # PyInstaller onefile 대응
            img = tk.PhotoImage(file=str(base / "icon.png"))
            self.iconphoto(True, img); self._icon_img = img
        except Exception:
            pass

    def _menu(self):
        menubar = tk.Menu(self)
        m = tk.Menu(menubar, tearoff=0)
        m.add_command(label="저장 폴더 열기  Ctrl+O", command=self.open_folder)
        m.add_command(label="저장 폴더 변경", command=self.change_folder)
        m.add_separator()
        m.add_command(label="설정 백업", command=self._backup_settings)
        m.add_command(label="설정 복원", command=self._restore_settings)
        m.add_command(label="설정 초기화", command=self._reset_settings)
        m.add_command(label="종료  Ctrl+Q", command=self._close)
        menubar.add_cascade(label="파일(F)", menu=m, underline=3)
        h = tk.Menu(menubar, tearoff=0)
        h.add_command(label="사용법  F1", command=self._help)
        h.add_command(label="브라우저 연동 (크롬·엣지)…", command=self._browser_setup)
        h.add_command(label="로그 보기", command=self._log_viewer)
        h.add_command(label="처음 안내 다시 보기", command=self._welcome)
        h.add_command(label="사이트 검증 실행 (실기 진단)", command=self._run_diagnostics)
        h.add_command(label="앱 업데이트 확인", command=self._check_app_update)
        if self._portable_exe():
            h.add_command(label="설치형으로 바꾸기 (빠른 시작·바로가기)…", command=self._switch_to_installer)
        h.add_command(label="yt-dlp 업데이트 확인", command=lambda: self._update_ytdlp(manual=True))
        h.add_command(label="실패 기록 폴더 열기", command=self._open_failure_dir)
        h.add_command(label="ffmpeg 받기", command=lambda: self._ffmpeg_first_run(manual=True))
        h.add_command(label="정보", command=self._about)
        menubar.add_cascade(label="도움말(H)", menu=h, underline=4)
        self.config(menu=menubar)

    def _run_diagnostics(self):
        """주요 사이트 공개 샘플로 이 PC에서 되는지 검증하고 결과 파일을 남긴다."""
        if getattr(self, "_diag_busy", False):
            self.status.config(text="사이트 검증이 이미 진행 중입니다."); return
        choice = messagebox.askyesnocancel(
            "사이트 검증",
            "주요 사이트(YouTube·Instagram·TikTok·X·Facebook·Vimeo·네이버TV·치지직·SOOP)의\n"
            "공개 샘플 영상으로 정보 추출이 되는지 확인합니다.\n\n"
            "[예] 다운로드까지 확인 (시간이 걸리고 파일이 저장됩니다)\n"
            "[아니요] 정보 추출만 확인\n[취소] 중단")
        if choice is None:
            return
        self._diag_busy = True
        self.status.config(text="사이트 검증 중입니다. 잠시 기다려 주세요...")
        def work():
            try:
                import diagnostics
                lines, path = diagnostics.run_diagnostics(
                    settings=dict(self.settings), download=bool(choice),
                    progress=lambda m: self.after(0, lambda m=m: self.status.config(text=m)))
                summary = lines[-2] if len(lines) >= 2 else ""
                self.after(0, lambda: (self.write(f"사이트 검증 완료: {summary} 결과 파일: {path}"),
                                       self.status.config(text=f"사이트 검증 완료. {summary}"),
                                       messagebox.showinfo("사이트 검증 완료",
                                           f"{summary}\n\n결과 파일:\n{path}\n\n이 파일을 보내 주시면 사이트별 상태를 확정할 수 있습니다.")))
            except Exception as e:
                self.after(0, lambda e=e: messagebox.showwarning("사이트 검증 실패", str(e)))
            finally:
                self._diag_busy = False
        threading.Thread(target=work, daemon=True).start()

    def _check_app_update(self):
        """앱 자체 업데이트 확인 (yt-dlp 업데이트와 별개). 승인 후에만 내려받는다."""
        source = str(self.settings.get("update_manifest_url") or "").strip() or _default_manifest_url()
        if not source:
            messagebox.showinfo("앱 업데이트",
                "업데이트 주소가 설정돼 있지 않습니다.\n[설정]에서 https 매니페스트 주소를 넣어 주세요.")
            return
        if getattr(self, "_update_busy", False):
            return
        self._update_busy = True
        self.status.config(text="앱 업데이트를 확인하는 중입니다...")
        def work():
            try:
                import updater
                manifest, need = updater.check_for_update(source)
                if not need:
                    self.after(0, lambda: (self.status.config(text=f"최신 버전입니다 (v{VERSION})."),
                                           messagebox.showinfo("앱 업데이트", f"최신 버전입니다 (v{VERSION}).")))
                    return
                def ask():
                    notes = manifest.get("notes") or ""
                    if not messagebox.askyesno("앱 업데이트",
                            f"새 버전 v{manifest['version']}이 있습니다. (현재 v{VERSION})\n"
                            + (f"\n{notes}\n" if notes else "")
                            + "\n내려받아 해시를 검증한 뒤 재시작하며 교체할까요?"):
                        self.status.config(text="앱 업데이트를 취소했습니다."); return
                    self.status.config(text="새 버전을 내려받는 중입니다...")
                    def dl():
                        try:
                            import sys as _sys
                            # 설치형(설치 프로그램으로 설치한 앱)은 새 설치 프로그램을 조용히 실행해 업데이트 (v2.5)
                            via_setup = bool(os.name == "nt" and updater.is_installed() and manifest.get("installer"))
                            path = updater.download_update(
                                manifest, allow_local=updater._is_local_source(source), installer=via_setup)
                            if via_setup:
                                updater.schedule_installer(path, silent=True)
                                updater.clear_pending()
                                self.after(0, lambda: (messagebox.showinfo(
                                    "앱 업데이트", "새 버전을 준비했습니다. 프로그램을 종료하면 설치한 뒤 다시 실행됩니다."),
                                    self._close()))
                            elif getattr(_sys, "frozen", False) and os.name == "nt":
                                updater.schedule_windows_replace(path)
                                updater.clear_pending()
                                self.after(0, lambda: (messagebox.showinfo(
                                    "앱 업데이트", "새 버전을 준비했습니다. 프로그램을 종료하면 교체 후 다시 실행됩니다."),
                                    self._close()))
                            else:
                                self.after(0, lambda: messagebox.showinfo(
                                    "앱 업데이트",
                                    f"새 버전을 내려받아 검증했습니다:\n{path}\n\n"
                                    "스크립트 실행 상태에서는 자동 교체하지 않습니다. exe 빌드본에서 실행해 주세요."))
                        except Exception as e:
                            self.after(0, lambda e=e: messagebox.showwarning("앱 업데이트 실패", str(e)))
                    threading.Thread(target=dl, daemon=True).start()
                self.after(0, ask)
            except Exception as e:
                self.after(0, lambda e=e: (self.status.config(text="앱 업데이트 확인에 실패했습니다."),
                                           messagebox.showwarning("앱 업데이트 실패", str(e))))
            finally:
                self._update_busy = False
        threading.Thread(target=work, daemon=True).start()


    @staticmethod
    def _portable_exe():
        """설치 없이 쓰는 단일 exe인지 (윈도우 exe 빌드본 중 설치 프로그램으로 설치하지 않은 것)."""
        try:
            import updater as _upd
            return bool(getattr(sys, "frozen", False) and os.name == "nt" and not _upd.is_installed())
        except Exception:
            return False

    def _switch_to_installer(self):
        """휴대용 exe → 설치형: 최신 설치 프로그램을 받아(해시 검증) 실행하고 이 창은 닫는다.
        설치형은 실행할 때 파일을 풀지 않아 바로 뜨고, 시작 메뉴·바탕화면 바로가기와 제거가 생긴다.
        설정·기록·대기열(사용자 폴더)은 그대로 이어서 쓴다."""
        source = str(self.settings.get("update_manifest_url") or "").strip() or _default_manifest_url()
        if not source:
            messagebox.showinfo("설치형으로 바꾸기", "업데이트 주소가 없어 설치 프로그램을 찾을 수 없습니다."); return
        if not messagebox.askyesno("설치형으로 바꾸기",
                "설치 프로그램을 받아 실행합니다.\n\n"
                "· 실행할 때 파일을 풀지 않아 창이 바로 뜹니다.\n"
                "· 시작 메뉴·바탕화면 바로가기와 '앱 제거'가 생깁니다.\n"
                "· 설정·기록·대기열은 그대로 이어집니다.\n\n"
                "설치 프로그램이 열리면 이 창은 닫힙니다. 설치가 끝나면 지금 쓰는 exe 파일은 지워도 됩니다.\n계속할까요?"):
            return
        self.status.config(text="설치 프로그램을 받는 중입니다...")
        def work():
            try:
                import updater
                manifest = updater.fetch_manifest(source)
                if not manifest.get("installer"):
                    raise updater.UpdateError("최신 릴리스에 설치 프로그램이 없습니다. 잠시 뒤 다시 시도하세요.")
                path = updater.download_update(manifest, allow_local=updater._is_local_source(source), installer=True)
                updater.schedule_installer(path, silent=False)
                updater.clear_pending()
                self.after(0, self._close)
            except Exception as e:
                self.after(0, lambda e=e: (self.status.config(text="설치 프로그램을 받지 못했습니다."),
                                           messagebox.showwarning("설치형으로 바꾸기", str(e))))
        threading.Thread(target=work, daemon=True).start()

    def _ffmpeg_first_run(self, manual=False):
        """윈도우에서 ffmpeg가 없으면 처음 한 번만 받는다(exe가 가볍게 뜨도록 exe에 넣지 않음)."""
        if self._closed:
            return
        try:
            import ffmpeg_fetch
        except Exception:
            return
        if not ffmpeg_fetch.needed():
            if manual:
                self.status.config(text="ffmpeg가 이미 있습니다." if not ffmpeg_fetch.busy() else "ffmpeg를 받는 중입니다.")
            return
        started = ffmpeg_fetch.start_background(
            self.settings, on_progress=lambda got, total: self.events.put(("ffmpeg_fetch", got, total)),
            on_done=lambda ok, msg: self.events.put(("ffmpeg_done", ok, msg)))
        if started:
            self.write("ffmpeg가 없어 처음 한 번만 받습니다(약 100MB). 다 받기 전에 다운로드를 누르면 끝난 뒤 시작합니다.")

    def _startup_update_checks(self):
        """시작 5초 뒤 조용히: yt-dlp 새 버전 받아 두기(하루 한 번), 앱 새 버전 알림(하루 한 번)."""
        if self._closed:
            return
        if self.settings.get("ytdlp_auto_update", True):
            self._update_ytdlp(manual=False)
        source = str(self.settings.get("update_manifest_url") or "").strip() or _default_manifest_url()
        if source and not getattr(self, "_update_busy", False):
            from core import APP_DIR as _app_dir
            _stamp = _app_dir / "app_update_checked"
            def work():
                try:
                    import time as _t
                    if _stamp.exists() and _t.time() - _stamp.stat().st_mtime < 24 * 3600:
                        return
                    _stamp.parent.mkdir(parents=True, exist_ok=True); _stamp.touch()
                    import updater
                    manifest, need = updater.check_for_update(source)
                    if need:
                        self.events.put(("app_update_available", manifest["version"]))
                except Exception as e:
                    log(f"앱 업데이트 자동 확인 실패: {e}")
            threading.Thread(target=work, daemon=True).start()

    def _update_ytdlp(self, manual=False):
        """yt-dlp 새 버전을 공식 릴리스에서 받아 둔다 (다음 실행부터 적용)."""
        if getattr(self, "_ytdlp_busy", False):
            if manual:
                self.status.config(text="yt-dlp 업데이트를 이미 확인하는 중입니다.")
            return
        self._ytdlp_busy = True
        if manual:
            self.status.config(text="yt-dlp 새 버전을 확인하는 중입니다...")
        settings = dict(self.settings)
        def work():
            try:
                import ytdlp_update
                res = ytdlp_update.check_and_download(settings, force=manual)
            except Exception as e:
                res = {"status": "error", "message": f"yt-dlp 업데이트 확인 실패: {e}"}
            finally:
                self._ytdlp_busy = False
            self.events.put(("ytdlp_update", res, manual))
        threading.Thread(target=work, daemon=True).start()

    def _on_ytdlp_update(self, res, manual):
        st, msg = res.get("status"), res.get("message") or ""
        if st == "skipped" and not manual:
            return
        if st in ("updated", "error") or manual:
            self.write(msg)
        if st == "updated":
            self.status.config(text=msg)
            if manual:
                messagebox.showinfo("yt-dlp 업데이트", msg + "\n받는 중인 영상이 없을 때 프로그램을 닫았다가 다시 여세요.")
        elif manual:
            self.status.config(text=msg)
            (messagebox.showwarning if st == "error" else messagebox.showinfo)("yt-dlp 업데이트", msg)

    def _about(self):
        try:
            import yt_dlp; yv = yt_dlp.version.__version__
            import ytdlp_update as _yu
            if _yu.active_info().get("source") == "업데이트":
                yv += ", 자동 업데이트됨"
        except Exception:
            yv = "미설치"
        messagebox.showinfo("정보",
            f"영상 다운로드 로더 v{VERSION} (yt-dlp {yv})\n"
            "공개 영상을 내 컴퓨터에 저장하는 도구입니다.\n"
            "본인이 권리를 가진 영상이나 개인 소장용으로만 사용하세요.\n\n"
            "사용한 오픈소스: yt-dlp(Unlicense), Python(PSF), Pillow(HPND, 썸네일 미리보기), ffmpeg(LGPL, exe에 포함).")

    def _in_dialog(self, modal_only=False):
        try:
            if str(self.tk.call("winfo", "exists", ".__tk__messagebox")) == "1":
                return True  # Tk 메시지박스는 grab_current로 안 잡힘
            try:
                grab = str(self.tk.call("grab", "current") or "")
            except Exception:
                grab = ""
            if grab:
                return True  # 모달/콤보 팝다운/메뉴 grab 중 Esc가 취소를 발화하지 않게
            try:
                focus_name = str(self.tk.call("focus") or "")
            except Exception:
                focus_name = ""
            if ".popdown" in focus_name or ".#" in focus_name:
                return True
            if modal_only:
                return False  # 기록/대기열/로그 비모달 창에서는 F1·Ctrl+L 허용 (64회차)
            try:
                focus = self.focus_get()
            except Exception:
                return True  # 메뉴 포커스 등: Esc가 메뉴 닫기 대신 취소를 발화하지 않게
            return focus is not None and focus.winfo_toplevel() is not self
        except Exception:
            return False
    def _shortcuts(self):
        def guard(fn):
            return lambda e: None if self._in_dialog() else fn()
        self.bind_all("<Control-Return>", guard(self.add))
        self.bind_all("<Escape>", guard(self.cancel_current))
        self.bind_all("<Control-o>", guard(self.open_folder))
        self.bind_all("<Control-O>", guard(self.open_folder))
        def _ctrl_q(e):
            # 기록/대기열 같은 비모달 하위 창에서도 종료 허용 (69회차 B).
            # 고급 설정(모달)·메시지박스·콤보 팝다운 뒤에서는 닫지 않는다.
            if self._in_dialog(modal_only=True):
                return
            self._close()
        self.bind_all("<Control-q>", _ctrl_q)
        self.bind_all("<Control-Q>", _ctrl_q)
        def _f1(e):
            if self._in_dialog(modal_only=True):
                return  # 모달/메시지박스 뒤에 도움말이 열려 닿지 않는 것 방지 (62회차)
            self._help()
        def _ctrl_l(e):
            if self._in_dialog(modal_only=True):
                return
            self.lift(); self.url.focus_set(); self.url.select_range(0, "end")
        self.bind_all("<F1>", _f1)
        self.bind_all("<Control-l>", _ctrl_l)
        self.bind_all("<Control-L>", _ctrl_l)
        self.bind_class("Entry", "<Control-a>", lambda e: (e.widget.select_range(0, "end"), "break")[1])
        self.bind_class("Entry", "<Control-A>", lambda e: (e.widget.select_range(0, "end"), "break")[1])
        def _word_delete(e, forward=False):
            w = e.widget
            try:
                if w.selection_present():
                    w.delete("sel.first", "sel.last"); return "break"
                pos = w.index("insert"); text = w.get()
                if forward:
                    i = pos
                    while i < len(text) and text[i].isspace(): i += 1
                    while i < len(text) and not text[i].isspace(): i += 1
                    w.delete(pos, i)
                else:
                    i = pos
                    while i > 0 and text[i-1].isspace(): i -= 1
                    while i > 0 and not text[i-1].isspace(): i -= 1
                    w.delete(i, pos)
            except Exception:
                pass
            return "break"
        self.bind_class("TCheckbutton", "<Return>",
                        lambda e: (e.widget.invoke(), "break")[1])  # Enter도 토글 (65회차 B)
        self.bind_class("Entry", "<Control-BackSpace>", lambda e: _word_delete(e))
        self.bind_class("Entry", "<Control-Delete>", lambda e: _word_delete(e, forward=True))
        self.bind_class("Entry", "<Control-Shift-V>", lambda e: (e.widget.event_generate("<<Paste>>"), "break")[1])
        self.bind_class("Entry", "<Control-Shift-v>", lambda e: (e.widget.event_generate("<<Paste>>"), "break")[1])
        # 주소 칸 최소 undo 스냅샷. 프로그램적 교체(붙여넣기/자동 채움/기록
        # 선택)도 교체 전 값을 쌓아야 undo가 옛 조각으로 튀지 않는다 (65회차 B).
        self._url_undo = [self.url.get()]
        self._url_redo = []
        self._url_snap_at = 0.0
        self._url_snap_from_key = False  # 그룹핑은 사용자 키 입력끼리만 (69회차 B)
        self._url_restored = None  # undo/redo 복원 직후 KeyRelease가 redo를 지우지 않게
        def _url_snapshot(_e=None):
            import time as _tu
            cur = self.url.get()
            if cur == self._url_restored:
                return  # 복원값 자체는 새 입력이 아니다 (redo 보존)
            self._url_restored = None
            if _e is not None and getattr(_e, "keysym", "") in (
                    "Control_L", "Control_R", "Shift_L", "Shift_R", "Alt_L", "Alt_R"):
                return
            if not self._url_undo or self._url_undo[-1] != cur:
                _from_key = _e is not None
                if _from_key and self._url_snap_from_key \
                        and _tu.monotonic() - self._url_snap_at < 0.8 and len(self._url_undo) > 1:
                    self._url_undo[-1] = cur  # 연속 입력은 한 묶음으로 (68회차 B)
                else:
                    # 자동 채움/붙여넣기 직후 첫 키 입력이 그 스냅샷을 덮지 않게 새 항목으로
                    self._url_undo.append(cur); del self._url_undo[:-50]
                self._url_snap_at = _tu.monotonic()
                self._url_snap_from_key = _from_key
                self._url_redo = []
        self._url_snapshot = _url_snapshot
        def _set_url(text):
            _url_snapshot()
            self.url.delete(0, "end"); self.url.insert(0, text)
            _url_snapshot(); self._thumb_url_changed()
        self._set_url = _set_url
        def _url_undo(_e=None):
            cur = self.url.get()
            while self._url_undo and self._url_undo[-1] == cur:
                self._url_undo.pop()
            if self._url_undo:
                prev = self._url_undo.pop()
                self._url_redo.append(cur)
                self.url.delete(0, "end"); self.url.insert(0, prev); self._thumb_url_changed()
                # 복원값은 사용자가 되살린 수동 입력: 클립보드 감시가 복사만으로 교체하지 않게 (69회차 B)
                self.auto_filled = ""; self._url_snap_from_key = False
                self._url_restored = prev
            return "break"
        def _url_redo(_e=None):
            if self._url_redo:
                nxt = self._url_redo.pop()
                self._url_undo.append(self.url.get())
                self.url.delete(0, "end"); self.url.insert(0, nxt); self._thumb_url_changed()
                self.auto_filled = ""; self._url_snap_from_key = False
                self._url_restored = nxt
            return "break"
        self.url.bind("<KeyRelease>", _url_snapshot, add="+")
        self.url.bind("<Control-z>", _url_undo)
        self.url.bind("<Control-Z>", _url_redo)  # Ctrl+Shift+Z
        self.url.bind("<Control-y>", _url_redo)
        self.url.bind("<Control-Y>", _url_redo)

    def _backup_settings(self):
        if getattr(self, "_preview_busy", False):
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 설정을 백업하세요."); return
        self.collect_settings()
        bak = backup_settings()
        messagebox.showinfo("설정 백업", f"백업했습니다:\n{bak}\n백업은 최근 5개만 보관됩니다. 프록시 비밀번호가 들어 있을 수 있으니 공유하지 마세요." if bak else "백업에 실패했습니다.")
    def _restore_settings(self):
        if getattr(self, "_preview_busy", False):
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 설정을 복원하세요."); return
        from core import APP_DIR, preview_restore_settings, restore_settings
        path = filedialog.askopenfilename(title="백업 파일 고르기", initialdir=str(APP_DIR),
                                          filetypes=[("설정 백업", "*.json"), ("모든 파일", "*.*")])
        if not path:
            return
        _cur_at_preview = self.collect_settings()
        preview = preview_restore_settings(path, current=_cur_at_preview)
        if preview is None:
            messagebox.showwarning("설정 복원", "복원에 실패했습니다. 백업 파일이 맞는지 확인하세요.")
            return
        _new, diff = preview
        detail = "\n".join(diff)  # 민감 항목이 잘려 숨지 않게 전부 표시
        question = ("바뀌는 설정:\n" + detail + "\n\n" if diff else "현재 설정과 같습니다.\n\n")
        if not messagebox.askyesno("설정 복원", question + "고른 백업으로 설정을 되돌릴까요? 현재 설정은 자동 백업됩니다.", default="no"):
            return
        result = restore_settings(path, expected=_new, expected_current=_cur_at_preview)
        if result is None:
            messagebox.showwarning("설정 복원", "복원에 실패했습니다. 백업 파일이 맞는지, 또는 미리보기 뒤 설정이 바뀌지 않았는지 확인하세요.")
            return
        self.settings = result; self._settings_base = dict(result)
        self.jobs.refresh_sensitive(result.get("proxy", ""), result.get("cookie_file", ""))
        self._apply_settings_to_widgets()
        self.attributes("-topmost", bool(result.get("topmost", True)))
        messagebox.showinfo("설정 복원", "복원했습니다. 큰 글씨만 다시 실행하면 적용됩니다.")
    def _reset_settings(self):
        if getattr(self, "_preview_busy", False):
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 설정을 초기화하세요."); return
        if not messagebox.askyesno("설정 초기화", "설정을 기본값으로 되돌릴까요? 현재 설정은 자동 백업됩니다.", default="no"):
            return
        result = reset_settings()
        if result is None:
            messagebox.showwarning("설정 초기화", "초기화에 실패했습니다. 다른 프로그램이 설정을 쓰고 있을 수 있습니다.")
            return
        self.settings = result
        self._settings_base = dict(self.settings)
        self.jobs.refresh_sensitive(result.get("proxy", ""), result.get("cookie_file", ""))
        self._apply_settings_to_widgets()
        self.attributes("-topmost", bool(self.settings.get("topmost", True)))
        messagebox.showinfo("설정 초기화", "초기화했습니다. 큰 글씨만 다시 실행하면 적용됩니다.")
    def _apply_settings_to_widgets(self):
        s = self.settings
        self.quality.set(s.get("quality", "최고화질"))
        self.cookies.set(self._cookie_labels.get(s.get("cookies", "chrome"), "Chrome"))
        self.fmt.set(s.get("format") if s.get("format") in VIDEO_FORMATS else "mp4")
        self.mfmt.set(s.get("music_format", "mp3")); self.aq.set(s.get("audio_quality", "320"))
        self.music_cover.set(s.get("music_cover", True)); self.music_tags.set(s.get("music_tags", True))
        self.playlist.set(s.get("playlist", False))
        self.subs.set(s.get("subtitles", False))
        self.open_done.set(s.get("open_when_done", False))
        self.large_font.set(s.get("large_font", False))
        self._set_mode(s.get("mode", "video"), save=False)
        self._sync_folder_chip()
        with contextlib.suppress(Exception):  # 복원/초기화 창 크기/위치도 즉시 적용 (65회차 B, 66회차)
            _w, _h = int(s.get("window_width") or 0), int(s.get("window_height") or 0)
            if _w >= 320 and _h >= 320:
                self._saved_window = (_w, _h)
                _gw = min(_w, max(320, self.winfo_screenwidth() - 40))
                _gh = min(_h, max(320, self.winfo_screenheight() - 80))
                # 저장 위치가 없어도 현재 위치 기준으로 화면 밖으로 나가지 않게
                _gm = re.fullmatch(r"\d+x\d+([+-]\d+)([+-]\d+)", self.geometry())
                _px = s["window_x"] if type(s.get("window_x")) is int else \
                    (int(_gm.group(1)) if _gm else 0)
                _py = s["window_y"] if type(s.get("window_y")) is int else \
                    (int(_gm.group(2)) if _gm else 0)
                _cx, _cy = _clamp_window_pos(
                    _px, _py, _gw, _gh,
                    self.winfo_vrootx(), self.winfo_vrooty(),
                    self.winfo_vrootwidth(), self.winfo_vrootheight())
                _pos = f"+{_cx}+{_cy}"
                _set_maximized(self, False)
                self.geometry(f"{_gw}x{_gh}{_pos}")
            if s.get("window_maximized"):
                _set_maximized(self, True)
            elif _is_maximized(self):
                _set_maximized(self, False)
        self._sync_adv_label()
    def _log_viewer(self):
        if getattr(self, "_log_win", None) is not None and self._log_win.winfo_exists():
            self._log_win.destroy()  # 낡은 스냅샷 대신 새로 읽음
        win = tk.Toplevel(self); self._log_win = win; win.title("로그"); self._fit(win, 640, 520)
        win.configure(bg=BG); win.transient(self)
        self._btn(win, "닫기", lambda: (win.destroy(), self.url.focus_set())).pack(side="bottom", pady=(0, 12))
        box = self._text_with_scroll(win)
        box._scroll_frame.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        lines = read_log_tail(300)
        box.insert("end", "\n".join(lines) if lines else "로그가 없습니다.")
        self._polish(win, "실행 기록")
        with contextlib.suppress(Exception):  # 기록은 고정폭 글꼴이 읽기 쉽다
            _mono = next((f for f in ("D2Coding", "Consolas", "Cascadia Mono", "DejaVu Sans Mono") if f in tkfont.families(self)), "TkFixedFont")
            box.configure(font=(_mono, max(8, self.fs - 1)), wrap="none")
        box.see("end")
        self._readonly(box); win.after_idle(box.focus_force)
        win.bind("<Escape>", lambda e: (win.destroy(), self.url.focus_set(), "break")[2])  # 전역 Esc(취소)로 전파 방지+포커스 복귀
    def _welcome(self):
        _cookie_label = {"none": "사용 안 함", "chrome": "Chrome", "edge": "Edge",
                         "firefox": "Firefox"}.get(self.settings.get("cookies"), "사용 안 함")
        messagebox.showinfo("처음 오셨네요",
            "1. 영상 URL을 복사하세요.\n"
            + ("2. 이 창으로 돌아오면 자동으로 붙여넣어집니다.\n" if self.settings.get("clipboard_watch", True)
             else "2. [붙여넣기] 버튼을 눌러 주소를 넣으세요. (자동 가져오기가 꺼져 있습니다)\n")
            + "3. [다운로드]를 누르면 저장 폴더에 저장됩니다.\n\n"
            "화질·저장 폴더 같은 설정은 자동으로 기억됩니다.\n\n"
            f"현재 설정: 로그인 정보는 {_cookie_label}, 창 항상 위는 "
            f"{'켜짐' if self.settings.get('topmost', True) else '꺼짐'}, 복사한 URL 자동 가져오기는 "
            f"{'켜짐' if self.settings.get('clipboard_watch', True) else '꺼짐'}입니다. "
            "로그인 정보는 메인 화면에서, 항상 위·자동 가져오기는 오른쪽 위 [설정]에서 바꿀 수 있습니다.\n\n"
            "음원만 받으려면 위쪽 [♪ 음악] 탭을 누르세요. 저장 위치는 주소 칸 오른쪽 위에서 바꿉니다.")
        try:
            d = Path.home() / ".video-downloader"; d.mkdir(parents=True, exist_ok=True)
            (d / ".welcomed").touch()
        except Exception:
            pass

    def _help(self, modal_parent=None):
        if getattr(self, "_help_win", None) is not None and self._help_win.winfo_exists():
            if modal_parent is not None:
                self._help_return_to = modal_parent
                with contextlib.suppress(Exception):
                    modal_parent.grab_release(); self._help_win.grab_set()  # grab/포커스 일치 (72회차 B2)
            self._help_win.lift()
            _b = getattr(self, "_help_box", None)
            (_b.focus_set() if _b is not None and _b.winfo_exists() else self._help_win.focus_set()); return
        text = (
            "· URL 여러 개를 공백으로 나눠 넣으면 순서대로 받습니다. 주소 칸에서 Enter를 눌러도 다운로드됩니다.\n"
            "· 사이트에서 영상 찾기: 블로그 글·게시판·채널·재생목록 같은 페이지 주소를 넣고 누르면 그 안의 영상을 모두 찾아 목록으로 보여 줍니다. 받을 영상만 골라 [선택한 영상 받기]를 누르세요. 로그인해야 보이는 영상은 [로그인 정보]에서 브라우저를 고르세요. DRM 보호 영상은 받을 수 없습니다.\n"
            "· 주소를 숨긴 사이트: 스크립트·base64로 숨긴 주소와 iframe 플레이어도 찾습니다. 그래도 못 찾으면 화면 없는 브라우저(PC의 Edge/Chrome)로 페이지를 열어 실제로 재생되는 영상 주소를 잡아냅니다(최대 30초, [브라우저로 깊게 찾기] 버튼으로 직접 실행도 가능). 찾은 영상은 브라우저가 실제로 보낸 헤더·쿠키(토큰, Referer, Origin)를 그대로 다시 보내 받아 핫링크·토큰 검사를 통과하고, 파일 이름은 페이지 제목으로 저장합니다. 진짜 마우스 클릭으로 재생시키고, 다른 사이트에서 불러온 플레이어(iframe)와 API로 숨긴 재생목록도 찾습니다.\n"
            "· 브라우저 창으로 찾기: 사람 확인(캡차)·로그인·광고가 막는 사이트용입니다. 찾기 창이나 실패한 카드의 [브라우저 창으로 찾기]를 누르면 보이는 브라우저 창이 열립니다. 창에서 직접 통과하고 영상을 재생하면 찾은 영상이 바로 목록에 올라옵니다. 이 창의 로그인은 프로그램 전용이라 평소 브라우저와 섞이지 않고 다음에도 유지됩니다.\n"
            "· 재생 녹화: 조각마다 서명을 바꾸거나 데이터를 자체 암호화해 주소로는 받을 수 없는 영상은, 화면 없는 브라우저로 최대 16배속 재생하며 플레이어가 받는 데이터를 그대로 저장합니다. 화질을 낮게 시작했다가 올리는 플레이어면 앞부분을 높은 화질로 다시 받게 해서 한 화질로 맞춥니다. ffmpeg가 필요하고, DRM 보호 영상은 받지 않습니다. [설정]에서 끌 수 있습니다.\n"
            "· 자동 정보 확인: 주소를 붙여넣으면 제목·썸네일·화질별 예상 용량이 바로 보입니다(받는 중이 아닐 때). 바로 [다운로드]를 눌러도 됩니다.\n"
            "· 파일 이름: 기본은 '제목.mp4'입니다. [설정]에서 '제목 (올린 날짜)'나 '제목 [영상 ID]'로 바꿀 수 있고, 같은 이름이 있으면 (2)를 붙여 덮어쓰지 않습니다. 완료 카드의 [재생]·[파일 위치]로 바로 열 수 있습니다.\n"
            "· yt-dlp 업데이트: 사이트가 바뀌어 안 받아지면 [도움말] > [yt-dlp 업데이트 확인]을 누르세요. 하루 한 번 자동으로도 확인하며, 받은 새 버전은 다음 실행부터 적용됩니다.\n"
            "· 속도: 한 영상을 여러 연결로 나눠 동시에 받습니다(자동: 조각 영상 8개, 일반 파일 4개). [설정]의 '동시 연결 수'에서 바꿀 수 있고, 사이트가 막으면 자동으로 1개로 다시 받습니다. 속도 제한을 켜면 1개로 받습니다.\n"
            "· 다운로드 목록: 탭(전체·받는 중·대기·완료·실패)마다 그 탭에 맞는 버튼이 위에 나옵니다. 대기 탭=대기열 멈춤·순서 편집·비우기(카드의 ↑↓로 순서 변경), 완료 탭=폴더 열기·완료 목록 지우기·완료 파일 삭제(휴지통으로, 되살리기 가능), 실패 탭=실패 모두 다시 받기·실패 기록 폴더. ✕는 목록에서만 지웁니다(받은 파일은 그대로). 오른쪽 검색 칸으로 제목·주소를 거를 수 있고, 카드 우클릭으로 주소 복사·파일 삭제를 할 수 있습니다. 받는 중인 영상의 썸네일은 카드 표시용으로 사이트에서 가져옵니다. 자세한 실행 로그는 목록 아래 [실행 로그 자세히 보기]를 누르세요.\n"
            "· 기본값: 로그인 정보는 Chrome(메인 화면에서 변경), 창은 항상 위에 표시, 복사한 URL은 자동으로 가져옵니다 (뒤 둘은 [설정]에서 끌 수 있습니다). 받는 중이거나 다른 창이 열려 있을 때 복사한 주소는 60초 안에 조건이 풀리고 주소 칸이 비면 뒤늦게 채워집니다. 60초가 지나면 자동으로 채워지지 않으니 [붙여넣기] 버튼을 누르세요 (같은 주소를 다시 복사해도 감지되지 않습니다).\n"
            "· 로그인 정보: 브라우저에 로그인된 상태로 요청합니다. 브라우저에서만 재생되는 영상일 때 사용하세요. "
            "쿠키 파일을 지정하면 그 파일이 우선합니다.\n"
            "· 음악 탭: 위쪽 [♪ 음악]을 누르면 영상에서 음원만 뽑아 음악 폴더(기본: 내 음악\\video-downloader)에 저장합니다. 형식은 MP3·M4A·Opus·FLAC·WAV, 음질은 320~128kbps 또는 원본 그대로를 고릅니다. 앨범 커버(썸네일)와 곡 정보(제목·가수·날짜)를 파일에 넣을 수 있습니다 (ffmpeg 필요).\n"
            "· 저장 위치: 주소 칸 오른쪽 위 폴더 버튼을 누르면 폴더 열기·바꾸기·기본 위치로를 고릅니다. 영상과 음악은 저장 폴더를 따로 기억합니다.\n"
            "· 자동 찾기: 주소로 바로 받지 못하면 [사이트에서 영상 찾기]와 같은 방법으로 페이지 속 영상을 자동으로 찾아 대표 영상을 받습니다. [설정]에서 끌 수 있습니다.\n"
            "· 재생목록: 목록 전체를 받습니다. 끄면 영상 1개만 받습니다. 이 설정은 다음 실행에도 기억됩니다.\n"
            "· 자막: 한국어/영어 자막이 있으면 같이 저장합니다. [설정]에서 '다 받으면 저장 폴더 열기'와 큰 글씨(다시 실행하면 적용)를 켤 수 있습니다. [붙여넣기]로 복사한 주소를 넣을 수 있습니다.\n"
            "· 화질/파일 종류: 고른 화질에 가까운 형식(세로 영상·높이 미상 포함)을 파일 종류(mp4 등)에 맞춰 받습니다. 최고화질 합치기와 음원 변환에는 ffmpeg가 필요합니다(처음 실행 때 한 번 자동으로 받습니다).\n"
            "· 영상 정보 확인: 받기 전에 제목·길이·용량과 썸네일 미리보기를 먼저 봅니다 (썸네일은 가져올 수 있을 때만 표시). '썸네일 같이 저장'을 꺼도 미리보기용 썸네일 이미지를 사이트에서 가져오는 요청은 나갑니다. 확인 중에는 화질·로그인·파일 종류 등 관련 옵션이 잠깁니다. 확인 중 버튼을 다시 누르거나 Esc를 누르면 결과를 버립니다 (요청 자체는 끝날 때까지 기다립니다).\n"
            "· 기록: 받은 영상을 검색·삭제하고, 더블클릭하면 주소가 다시 채워집니다. 토큰이 가려진 주소는 재사용할 수 없습니다.\n"
            "· 대기 탭의 [순서 편집]: 기다리는 영상의 순서를 바꾸거나(맨 앞으로/위로/아래로) 개별 삭제할 수 있습니다. 같은 영상은 주소 형태가 달라도 대기·실행 중에는 중복으로 넣지 않습니다.\n"
            "· 대기열 멈추기: 받는 중인 영상은 끝내고 다음 항목을 시작하지 않습니다. 실패한 것만 다시 넣을 수도 있습니다.\n"
            "· 요청 과다(429): 막힌 사이트의 다음 항목은 쉬었다 받고 다른 사이트는 바로 받습니다. 막힌 항목은 실패 목록에 남으니 잠시 뒤 다시 시도하세요. 연달아 다시 누르지 마세요.\n"
            "· 종료해도 대기열과 실패 목록은 저장돼 다음 실행 때 불러옵니다 (30일이 지나면 불러오지 않습니다. 자동으로 시작하지 않으니 [대기열 다시 시작]을 누르세요. 복원 항목은 저장 당시 설정으로 받습니다). 토큰이 든 주소는 보안상 저장되지 않습니다.\n"
            "· 설정: 속도 제한, 프록시(http), 쿠키 파일, 썸네일, 챕터, 재생목록 최대 개수, 항상 위에 표시, 복사한 URL 자동 가져오기, 앱 업데이트 주소를 바꿀 수 있습니다.\n"
            "· 도움말 메뉴의 [사이트 검증 실행]은 주요 사이트 공개 영상으로 정보 추출이 되는지 이 PC에서 확인해 결과 파일을 남깁니다. [앱 업데이트 확인]은 설정에 넣은 https 주소에서 새 버전을 확인합니다(yt-dlp 업데이트와 별개).\n\n"
            "단축키: Enter(주소 칸)/Ctrl+Enter 다운로드 · F1 사용법(설정 창에서도 가능) · Esc 취소(정보 확인 중에는 정보 확인 취소, 쉬는 중에는 대기 건너뛰기, 하위 창에서는 창 닫기) · Ctrl+O 폴더 열기 · Ctrl+L 주소 칸 · Ctrl+Q 종료(기록/대기열 등 하위 창에서도 가능, 설정 창에서는 먼저 닫으세요) · 주소 칸 Ctrl+Z 되돌리기/Ctrl+Y 다시 실행/Ctrl+A 전체 선택 · 우클릭 또는 Shift+F10 메뉴 · 대기열 창 Delete 삭제 · 기록 목록에서 Enter 주소 채우기\n"
            "· 정보 확인 뒤 화질·파일 종류 등 옵션을 바꾸면 캡션에 다시 확인하라는 표시가 붙습니다. 실패 목록은 최근 100개, 기록은 최근 200개만 보관됩니다.\n"
            "· 설정이 꼬이면 파일 메뉴에서 설정 초기화를 하세요. 백업한 설정은 파일 메뉴에서 복원할 수 있습니다. 로그는 도움말 메뉴에서 볼 수 있습니다.")
        win = tk.Toplevel(self); self._help_win = win; win.title("사용법"); win.configure(bg=BG)
        win.transient(modal_parent or self)
        self._fit(win, 640, 560)
        def _close_help():
            win.destroy()
            _ret = getattr(self, "_help_return_to", None) or modal_parent
            if _ret is not None and _ret.winfo_exists():
                modal_parent = _ret
                with contextlib.suppress(Exception):
                    modal_parent.grab_set()  # 고급 설정 모달로 복귀 (69회차 B)
                modal_parent.focus_set()
            else:
                self.url.focus_set()
        self._btn(win, "닫기", _close_help).pack(side="bottom", pady=(0, 12))
        box = self._text_with_scroll(win, wrap="word")
        box._scroll_frame.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        box.insert("end", text); self._readonly(box); self._help_box = box
        self._polish(win, "사용법")
        self._format_help(box)
        win.bind("<Escape>", lambda e: (_close_help(), "break")[1])
        win.protocol("WM_DELETE_WINDOW", _close_help)
        if modal_parent is not None:
            with contextlib.suppress(Exception):
                modal_parent.grab_release()
            win.grab_set()
        box.focus_set()

    def _folder_text(self):
        """저장 위치 칩 글자: 폴더 이름 두 단계만 (전체 경로는 풍선 도움말)."""
        path = self._mode_folder() if getattr(self, "mode_seg", None) is not None else str(self.settings["out_dir"])
        parts = [p for p in re.split(r"[\\/]+", path) if p]
        short = path if len(parts) <= 2 else "…" + os.sep + os.sep.join(parts[-2:])
        if len(short) > 34:
            short = "…" + short[-33:]
        return f"{short}  ▾"

    def _auto_preview_soon(self):
        """주소 칸이 바뀌면 0.8초 뒤 자동 정보 확인 (붙여넣기·입력이 끝난 뒤 한 번)."""
        if getattr(self, "_suppress_auto_preview", False):
            return  # 테마를 바꿔 다시 그리며 주소를 되돌려 놓은 것은 새 입력이 아니다
        if getattr(self, "_auto_after", None):
            with contextlib.suppress(Exception):
                self.after_cancel(self._auto_after)
        self._auto_after = self.after(800, self._auto_preview_run)

    def _auto_preview_run(self):
        self._auto_after = None
        if self._closed or not self.settings.get("auto_preview", True):
            return
        urls = split_urls(self.url.get())
        if len(urls) != 1:
            return
        key = canonical_url_key(urls[0])
        # 받는 중이거나 대기열이 있으면 같은 사이트에 동시 요청이 되므로 자동 확인은 하지 않는다
        if (getattr(self, "_preview_busy", False) or getattr(self, "_auto_busy", False) or self.pending
                or self._current_cancel is not None or getattr(self, "_worker_current", None) is not None
                or key == getattr(self, "_auto_last_key", None) or getattr(self, "_thumb_for_url", "") == urls[0]):
            return
        if any(isinstance(w, tk.Toplevel) and w.winfo_viewable() for w in self.winfo_children()):
            return  # 다른 창(고급 설정 등)이 열려 있으면 하지 않음
        if self._cooldown.wait_seconds(urls[0]) > 0:
            return
        self._auto_last_key = key
        self._preview(auto=True)

    def _preview(self, auto=False):
        if auto:
            urls = split_urls(self.url.get())
            if not urls:
                return
            settings = self.collect_settings()
            self._clear_thumb(); self._thumb_for_url = ""
            self._preview_gen += 1; gen = self._preview_gen
            self._preview_auto = True; self._auto_busy = True
            self._preview_url_count = len(urls); self._preview_url = urls[0]
            self._preview_cancelled = False
            self._preview_settings = dict(settings)
            self.status.config(text="영상 정보를 자동으로 확인하는 중… (바로 [다운로드]를 눌러도 됩니다)")
            def work_auto():
                try:
                    meta, err = fetch_metadata(urls[0], settings)
                except Exception as e:
                    meta, err = None, str(e)
                self.events.put(("preview_result", gen, urls[0], meta, err))
            threading.Thread(target=work_auto, daemon=True).start()
            return
        self._preview_auto = False
        if getattr(self, "_preview_busy", False):
            import time as _tp
            if _tp.monotonic() - getattr(self, "_preview_started_at", 0) < 0.4:
                return  # 더블클릭 두 번째 클릭이 취소를 누르지 않게 (68회차 B)
            # 취소는 설정 transient/다운로드 가드보다 먼저 처리한다 (57회차 A2)
            if getattr(self, "_preview_cancelled", False):
                self.status.config(text="정보 확인 취소 중입니다. 잠시만 기다려 주세요."); return
            self._preview_cancelled = True
            self._prev_btn.config(text="취소 중...", state="disabled")
            self.status.config(text="영상 정보 확인을 취소하는 중입니다...")
            return
        if self._settings_transient_guard():
            return
        if self._current_cancel is not None or getattr(self, "_worker_current", None) is not None:
            self.status.config(text="다운로드 중에는 영상 정보를 확인할 수 없습니다. 끝나면 다시 눌러 주세요."); return
        urls = split_urls(self.url.get())
        if not urls:
            # 다운로드 버튼과 같은 상태줄 안내로 통일 (69회차 B)
            self.status.config(text="영상 주소를 붙여넣으세요. https://, http://, www. 로 시작하는 주소를 쓸 수 있습니다.")
            self.url.focus_set(); return
        if len(urls) > 1:
            self.write(f"주소가 {len(urls)}개입니다. 정보 확인은 첫 번째만 합니다.")
        from core import merge_file_cooldown as _merge_cd
        _merge_cd(self._cooldown)  # 다른 프로그램의 429 반영
        wait = self._cooldown.wait_seconds(urls[0])
        if wait > 0:
            self.status.config(text=f"요청 과다(429)로 쉬는 중입니다. {wait}초 뒤 다시 시도하세요.")
            return
        self.status.config(text="영상 정보를 확인하는 중...")
        self.bar["value"] = 0  # 이전 다운로드 100%가 남아 있지 않게
        settings = self.collect_settings()
        self._clear_thumb(); self._thumb_for_url = ""
        self._preview_gen += 1; gen = self._preview_gen
        self._preview_busy = True
        import time as _tp2
        self._preview_started_at = _tp2.monotonic()
        self._preview_url_count = len(urls)
        self._preview_url = urls[0]
        self._last_result_word = ""
        self._preview_cancelled = False
        self._preview_settings = dict(settings)
        self._prev_btn.config(text="정보 확인 취소", state="normal"); self._sync_cancel_btn()
        self._dl_btn.config(state="disabled")  # 눌러도 안 되는 상태를 보이게
        self._set_preview_guard(True)  # 확인 중 옵션 변경으로 결과가 버려지지 않게 (68회차)
        def work():
            try:
                meta, err = fetch_metadata(urls[0], settings)
            except Exception as e:
                meta, err = None, str(e)
            finally:
                pass  # busy 해제는 메인 스레드 결과 처리에서 (취소 경합 방지)
            # 결과 처리는 메인 스레드에서: 현재 주소와 비교해야 한다 (50회차)
            self.events.put(("preview_result", gen, urls[0], meta, err))
        threading.Thread(target=work, daemon=True).start()

    def _thumb_url_matches(self):
        shown = getattr(self, "_thumb_for_url", "")
        now = split_urls(self.url.get())
        return bool(shown and now
                    and canonical_url_key(now[0]) == canonical_url_key(shown))

    def _thumb_url_changed(self):
        # 정보 확인 중 주소를 바꾸면 기다린 결과가 버려지므로 즉시 취소한다 (68회차 점검 B3)
        if getattr(self, "_preview_busy", False):
            _now = split_urls(self.url.get())
            _was = getattr(self, "_preview_url", "")
            if not _now or canonical_url_key(_now[0]) != canonical_url_key(_was):
                self._preview_cancelled = True
                self.status.config(text="주소가 바뀌어 정보 확인을 취소합니다. 잠시만 기다려 주세요.")
        # 옛 결과 단어는 주소가 실제로 바뀔 때 지운다 (68회차 점검 B5)
        _cur_text = self.url.get()
        if _cur_text != getattr(self, "_url_text_seen", None):
            self._url_text_seen = _cur_text
            if getattr(self, "_last_result_word", "") and not getattr(self, "_preview_busy", False):
                self._last_result_word = ""; self._sync_title()
        # 주소가 바뀌면 이전 영상 썸네일이 확인 목적을 오도하지 않게 지운다.
        # 같은 영상의 다른 표기(youtu.be 등)는 유지한다 (66회차 B).
        if getattr(self, "_thumb_for_url", "") and not self._thumb_url_matches():
            self._thumb_for_url = ""
            self._clear_thumb()
            if getattr(self, "_last_result_word", "").startswith("정보 확인"):
                self._last_result_word = ""; self._sync_title()  # 옛 확인 단어 잔류 방지 (68회차 B)

    _PREVIEW_STALE_KEYS = ("quality", "format", "audio_only", "playlist", "subtitles", "cookies")
    def _preview_is_stale(self):
        """정보 확인 뒤 관련 옵션이 바뀌었는지 (69회차 B)."""
        snap = getattr(self, "_preview_caption_settings", None)
        if not snap or not getattr(self, "_thumb_cap", None) or not self._thumb_cap.cget("text"):
            return False
        now = self._widget_values()
        # 화질표가 있으면 화질·소리만을 바꿔도 다시 확인할 필요가 없다 (표에서 바로 계산)
        _skip = ("quality", "audio_only") if getattr(self, "_preview_qualities", None) else ()
        if any(now.get(k) != snap.get(k) for k in self._PREVIEW_STALE_KEYS if k not in _skip):
            return True
        if self.settings.get("playlist_limit") != snap.get("playlist_limit"):
            return True
        # 쿠키 파일/프록시 변경도 재확인 대상 (72회차 B5)
        return any(self.settings.get(k, "") != snap.get(k, "") for k in ("cookie_file", "proxy"))
    def _quality_line(self):
        """정보 확인 캡션에 붙이는 화질별 예상 용량 줄."""
        qt = getattr(self, "_preview_qualities", None)
        if not qt or not qt.get("rows"):
            return ""
        rows, parts, seen = qt["rows"], [], set()
        for r in rows:
            if r["height"] in seen:
                continue
            seen.add(r["height"])
            parts.append(f"{r['height']}p" + (f" {human_size(r['size'])}" if r.get("size") else ""))
        if qt.get("audio_size"):
            parts.append(f"소리만 {human_size(qt['audio_size'])}")
        if self.audio.get():
            sel = "선택: 소리만" + (f" · 약 {human_size(qt['audio_size'])}" if qt.get("audio_size") else "")
        else:
            row = next((r for r in rows if r["label"] == self.quality.get()), None) or rows[-1]
            sel = f"선택: {row['height']}p" + (f" · 약 {human_size(row['size'])}" if row.get("size") else "")
            cap = {"1080p": 1080, "720p": 720, "480p": 480, "360p": 360}.get(self.quality.get())
            if cap and qt.get("max_height") and qt["max_height"] < cap:
                sel += f" (이 영상은 최대 {qt['max_height']}p)"
        return "\n" + sel + ("\n가능한 화질: " + " · ".join(parts) if parts else "")

    def _mark_preview_stale(self):
        base = getattr(self, "_preview_caption_base", "")
        if not base or not getattr(self, "_thumb_cap", None):
            return
        stale = self._preview_is_stale()
        self._thumb_cap.config(text=base + self._quality_line()
                               + ("\n⚠ 옵션이 바뀌었습니다. 정보 확인을 다시 누르세요." if stale else ""))
        _stale_status = "옵션이 바뀌었습니다. 정보 확인을 다시 누르세요. (다운로드는 바뀐 옵션으로 됩니다)"
        if stale and self.status.cget("text").startswith("정보 확인 완료"):
            self.status.config(text=_stale_status)
        elif not stale and self.status.cget("text") == _stale_status \
                and getattr(self, "_preview_status_text", ""):
            self.status.config(text=self._preview_status_text)  # 원래 옵션으로 되돌리면 복원

    def _clear_thumb(self):
        self._preview_qualities = None
        self._thumb_img = None
        self._preview_caption_base = ""
        self._preview_caption_settings = None
        try:
            self._thumb_lbl.config(image="")
            self._thumb_cap.config(text="")
            self._thumb_frame.pack_forget()
        except Exception:
            pass
        if getattr(self, "_scroll_sync", None):
            self.after_idle(self._scroll_sync)

    def _show_thumb(self, gen, data, caption):
        if gen != self._preview_gen:
            return  # 낡은 썸네일이 새 정보 확인 결과를 덮지 않게
        if not self._thumb_url_matches():
            # 주소 변경으로 _thumb_for_url가 비워진 뒤 늦게 도착한 썸네일이
            # 옛 캡션을 되살리던 것 차단 (66회차 B). 빈 값도 불일치로 본다.
            return
        # 캡션은 정보 확인 결과 자체라 이미지 성공 여부와 분리해 표시한다.
        # 늦게 도착한 썸네일이 옵션 변경 표시를 지우지 않게 stale 표시를 다시 붙인다 (69회차 B).
        if caption == getattr(self, "_preview_caption_base", ""):
            caption = caption + self._quality_line()
            if self._preview_is_stale():
                caption = caption + "\n⚠ 옵션이 바뀌었습니다. 정보 확인을 다시 누르세요."
        self._thumb_cap.config(text=caption)
        if data:
            try:
                img = tk.PhotoImage(data=data)
                while (img.width() > 320 or img.height() > 200) \
                        and img.width() > 1 and img.height() > 1:
                    # 세로 썸네일이 폭까지 뭉개지지 않게 축별로 줄인다
                    img = img.subsample(2 if img.width() > 320 else 1,
                                        2 if img.height() > 200 else 1)
                self._thumb_img = img  # 참조 유지 (없으면 GC로 사라짐)
                self._thumb_lbl.config(image=img)
            except Exception:
                self._thumb_img = None
                self._thumb_lbl.config(image="")  # 캡션은 남긴다
        anchor = self._row2b if getattr(self, "_row2_wrapped", False) else self._row2
        self._thumb_frame.pack(fill="x", padx=16, pady=(8, 0), after=anchor)
        if getattr(self, "_scroll_sync", None):
            self.after_idle(self._scroll_sync)
            self.after_idle(self._ensure_status_visible)  # 썸네일이 진행막대·상태줄을 밀어내지 않게 (69회차 B)

    def _ensure_status_visible(self):
        """썸네일 삽입 뒤 상태줄이 화면 아래로 밀렸으면 최소한만 스크롤한다."""
        try:
            canvas, root = self._scroll_canvas, self._scroll_root
            if canvas.winfo_height() < 50:
                return
            if getattr(self, "_scroll_sync", None):
                self._scroll_sync()
            self.update_idletasks()
            y, node = 0, self.status
            while node is not root and node is not self:
                y += node.winfo_y(); node = node.master
            if node is not root:
                return
            bottom = y + self.status.winfo_height()
            view_bottom = canvas.canvasy(0) + canvas.winfo_height()
            if bottom > view_bottom:
                canvas.yview_moveto(max(0.0, (bottom + 8 - canvas.winfo_height())
                                        / max(1, root.winfo_height())))
        except Exception:
            pass

    @staticmethod
    def _readonly(box):
        def _key(e):
            if e.keysym in ("Up", "Down", "Left", "Right", "Prior", "Next", "Home", "End",
                            "Escape", "F1", "Tab", "ISO_Left_Tab"):
                return None
            if e.state & 4:  # Ctrl 조합은 전역 단축키(Ctrl+L/O/Q/Enter/C/A)로 넘긴다
                return None
            return "break"
        box.bind("<Key>", _key)
        box.bind("<Tab>", lambda e: (box.tk_focusNext().focus_set(), "break")[1])
        box.bind("<Shift-Tab>", lambda e: (box.tk_focusPrev().focus_set(), "break")[1])
        box.bind("<Control-a>", lambda e: (box.tag_add("sel", "1.0", "end"), "break")[1])
        box.bind("<<Paste>>", lambda e: "break")
        box.bind("<<Cut>>", lambda e: "break")

    # ---------- 2.0 카드형 다운로드 목록 ----------
    _STATE_WORDS = {"active": "받는 중", "queued": "대기", "paused": "멈춤", "cooldown": "쉬는 중",
                    "ok": "완료", "partial": "부분 완료", "failed": "실패", "cancelled": "취소됨"}
    _CARD_CAP = 60  # 탭마다 그리는 카드 상한 (나머지는 개수로 안내, 화면 동결 방지)

    def _sync_url_placeholder(self):
        ph = getattr(self, "_url_ph", None)
        if ph is None:
            return
        with contextlib.suppress(Exception):
            if self._url_var.get():
                ph.place_forget()
            else:
                ph.place(in_=self.url, x=10, rely=0.5, anchor="w")

    def _toggle_log(self):
        self._log_shown = not getattr(self, "_log_shown", False)
        if self._log_shown:
            self.logbox._scroll_frame.pack(fill="both", expand=True, padx=16, pady=(4, 0), after=self._log_anchor)
            self._log_toggle.config(text="▾ 실행 로그 숨기기")
            self.after_idle(lambda: (self._scroll_sync(), self._scroll_canvas.yview_moveto(1.0)))
            self.logbox.see("end")
        else:
            self.logbox._scroll_frame.pack_forget()
            self._log_toggle.config(text="▸ 실행 로그 자세히 보기")
            self.after_idle(self._scroll_sync)
        self._apply_main_tab_order()

    def _set_card_tab(self, key):
        self._card_tab = key
        self._style_tabs()
        self._show_tab_actions()
        self._render_cards(force=True)

    def _style_tabs(self, counts=None):
        tb = getattr(self, "_tabbar", None)
        if tb is None:
            return
        if tb.selected() != getattr(self, "_card_tab", "all"):
            tb.select(self._card_tab)
        if counts is not None:
            # 전체 탭에는 숫자를 달지 않는다 (나머지 합이라 눈만 어지럽다)
            tb.set_counts({k: v for k, v in counts.items() if k != "all"})

    @staticmethod
    def _url_label(url):
        u = redact_url(url or "")
        u = re.sub(r"^https?://(www\.)?", "", u)
        return u if len(u) <= 80 else u[:50] + "…" + u[-26:]

    def _card_items(self):
        """카드 목록 모델: 받는 중 → 대기 → 끝난 항목(최신 먼저)."""
        items = []
        jid = getattr(self, "_current_job_id", None)
        if jid is not None and (self._current_url or getattr(self, "_worker_current", None) is not None):
            js = (getattr(self, "_current_job", (None, None)) or (None, None))[1]
            items.append({"key": ("job", jid), "state": "active", "url": self._current_url or "",
                          "settings": js if isinstance(js, dict) else {},
                          "title": self._active_meta.get("title"), "img": self._active_meta.get("img"),
                          "sub": self._active_text or "준비 중…"})
        snap = self.jobs.snapshot()
        for pos, it in enumerate(snap):
            items.append({"key": ("job", it["id"]), "state": "queued", "url": it["url"], "pos": pos, "n": len(snap),
                          "settings": {"audio_only": it.get("audio_only"), "quality": it.get("quality"),
                                       "format": it.get("format"), "out_dir": it.get("out_dir"),
                                       "audio_quality": it.get("audio_quality")}})
        items.extend(reversed(self._recent))
        return items

    @staticmethod
    def _card_tab_of(state):
        return {"active": "active", "queued": "queued", "ok": "done", "partial": "done"}.get(state, "failed")

    @staticmethod
    def _badge_text(settings):
        """카드 꼬리표: 영상 · 1080p · MP4 / 음악 · MP3 · 320k"""
        st = settings or {}
        fmt = str(st.get("format") or "").upper()
        if st.get("audio_only"):
            aq = str(st.get("audio_quality") or "")
            q = f"{aq}k" if aq.isdigit() and fmt in ("MP3", "M4A", "OPUS") else ""
            return " · ".join(x for x in ("음악", fmt, q) if x)
        q = str(st.get("quality") or "")
        q = {"최고화질": "최고 화질"}.get(q, q)
        return " · ".join(x for x in ("영상", q, fmt) if x)

    def _queued_sub(self, it, has_active):
        st = it.get("settings") or {}
        summary = " · ".join(str(x) for x in (
            "소리만" if st.get("audio_only") else st.get("quality"), st.get("format")) if x)
        if self.jobs.is_paused():
            state, word = "paused", "멈춰 있음 - [대기열 다시 시작]을 누르세요"
        else:
            wait = 0
            with contextlib.suppress(Exception):
                wait = self._cooldown.wait_seconds(it["url"])
            if wait > 0:
                state, word = "cooldown", f"요청 과다(429)로 약 {wait}초 쉬었다 받습니다"
            elif it.get("pos") == 0 and not has_active:
                state, word = "queued", "곧 시작합니다"
            else:
                state, word = "queued", f"{it.get('pos', 0) + 1}번째로 기다리는 중"
        return state, word

    def _card_sig(self, it, has_active):
        st = it["state"]
        if st == "active":
            return ("active", it.get("title"), bool(it.get("img")))
        if st == "queued":
            qs, sub = self._queued_sub(it, has_active)
            return ("queued", qs, sub, it.get("pos") == 0, it.get("pos") == it.get("n", 0) - 1)
        return (st, it.get("title"), it.get("sub"), bool(it.get("img")))

    def _render_cards(self, force=False):
        if getattr(self, "_list", None) is None:
            return
        try:
            items = self._card_items()
        except Exception as e:
            log(f"카드 목록 오류: {e}"); return
        has_active = any(it["state"] == "active" for it in items)
        counts = {"all": len(items), "active": 0, "queued": 0, "done": 0, "failed": 0}
        for it in items:
            counts[self._card_tab_of(it["state"])] += 1
        if counts != getattr(self, "_tab_counts", None):
            self._tab_counts = counts
            self._style_tabs(counts)
            parts = [f"{w} {counts[k]}" for k, w in (("active", "받는 중"), ("queued", "대기"), ("done", "완료"),
                                                     ("failed", "실패")) if counts[k]]
            with contextlib.suppress(Exception):
                self._footer_stats.config(text=" · ".join(parts))
            self._sync_tab_actions()
        tab = getattr(self, "_card_tab", "all")
        pool = items if tab == "all" else [it for it in items if self._card_tab_of(it["state"]) == tab]
        q = (self._search_var.get() if getattr(self, "_search_var", None) is not None else "").strip().lower()
        if q:
            pool = [it for it in pool if q in str(it.get("title") or "").lower() or q in str(it.get("url") or "").lower()]
        shown, hidden = pool[:self._CARD_CAP], max(0, len(pool) - self._CARD_CAP)
        sigs = tuple((it["key"], self._card_sig(it, has_active)) for it in shown)
        order = (tab, sigs, hidden, q)
        if not force and order == self._card_order:
            return
        keep = {}
        for it, (key, sig) in zip(shown, sigs):
            c = self._cards.get(key)
            if c is None or c.get("sig") != sig:
                if c is not None:
                    with contextlib.suppress(Exception):
                        c["frame"].destroy()
                try:
                    c = self._make_card(it, has_active)
                except Exception as e:
                    log(f"카드 생성 오류: {e}"); continue
                c["sig"] = sig
            keep[key] = c
        # 다른 탭에 아직 있는 카드는 지우지 않고 숨겨 둔다: 탭을 오갈 때 다시 만들지 않게
        # (카드 60개 재생성 0.24초 → 재사용). 목록에서 사라졌거나 너무 많으면 지운다.
        alive = {it["key"] for it in items}
        spare = [(k, c) for k, c in self._cards.items() if k not in keep and k in alive]
        for key, c in self._cards.items():
            if key not in keep and key not in alive:
                with contextlib.suppress(Exception):
                    c["frame"].destroy()
        room = max(0, 240 - len(keep))
        for idx, (key, c) in enumerate(spare):
            if idx < room:
                keep[key] = c
            else:
                with contextlib.suppress(Exception):
                    c["frame"].destroy()
        self._cards = keep
        for w in self._list.pack_slaves():
            w.pack_forget()
        if not shown:
            self._card_empty.config(text=f"'{q}'와 맞는 항목이 없습니다." if q else {
                "all": "아직 받은 영상이 없습니다.\n위 칸에 영상이나 사이트 주소를 붙여넣고 [다운로드]를 누르세요.",
                "active": "지금 받는 영상이 없습니다.",
                "queued": "기다리는 영상이 없습니다.\n주소를 여러 개 넣으면 여기서 순서를 바꿀 수 있습니다.",
                "done": "완료한 영상이 없습니다.",
                "failed": "실패한 영상이 없습니다."}[tab])
            self._card_empty.pack(fill="x", pady=28)
        for it in shown:
            c = keep.get(it["key"])
            if c is not None:
                c["frame"].pack(fill="x", pady=(0, 8))
        if hidden:
            self._card_more.config(text=f"외 {hidden}개가 더 있습니다."
                                   + (" 기다리는 영상은 [대기] 탭의 [순서 편집]에서 모두 볼 수 있습니다." if tab in ("all", "queued") else ""))
            self._card_more.pack(fill="x", pady=(0, 6))
        self._card_order = order
        if getattr(self, "_scroll_sync", None):
            self.after_idle(self._scroll_sync)

    def _cards_tick(self):
        try:
            self._render_cards()
        finally:
            if not self._closed:
                self.after(700, self._cards_tick)

    def _card_wrap(self):
        w = 0
        with contextlib.suppress(Exception):
            w = self._list.winfo_width()
        return max(220, (w if w > 1 else 700) - 330)

    def _make_card(self, it, has_active):
        st = it["state"]
        shown_state = st
        sub = it.get("sub") or ""
        if st == "queued":
            shown_state, sub = self._queued_sub(it, has_active)
        color = STATE_COLORS.get(shown_state, MUTED)
        settings = it.get("settings") or {}
        small = max(9, self.fs - 1)
        CB = CARD_ITEM
        f = tk.Frame(self._list, bg=CB, highlightthickness=1, highlightbackground=CARD_ITEM_BORDER, highlightcolor=CARD_ITEM_BORDER)
        tk.Frame(f, bg=color, width=3).pack(side="left", fill="y")
        tf = tk.Frame(f, bg=SURFACE, width=120, height=68)
        tf.pack_propagate(False)
        if not getattr(self, "_card_compact", False):  # 좁은 창에서는 썸네일 칸을 접어 글자 자리를 낸다
            tf.pack(side="left", padx=(10, 12), pady=10)
        else:
            tk.Frame(f, bg=CB, width=10).pack(side="left")
        if it.get("img") is not None:
            tk.Label(tf, image=it["img"], bg=SURFACE).pack(expand=True)
        else:
            tk.Label(tf, text="♪" if settings.get("audio_only") else "▶", bg=SURFACE, fg=ICON_MUTED,
                     font=(FONT, 20)).pack(expand=True)
        acts = tk.Frame(f, bg=CB); acts.pack(side="right", padx=(6, 12))
        mid = tk.Frame(f, bg=CB); mid.pack(side="left", fill="both", expand=True, pady=10)
        wrap = self._card_wrap()
        title = it.get("title") or self._url_label(it.get("url"))
        if len(title) > 140:
            title = title[:137] + "…"
        tl = tk.Label(mid, text=title, bg=CB, fg=FG, font=self._f(0, "semi"), anchor="w",
                      justify="left", wraplength=wrap)
        tl.pack(fill="x")
        meta = tk.Frame(mid, bg=CB); meta.pack(fill="x", pady=(4, 0))
        tk.Label(meta, text="● " + self._STATE_WORDS.get(shown_state, ""), bg=CB, fg=color,
                 font=self._f(-1, "semi")).pack(side="left", anchor="n")
        _badge = self._badge_text(settings)
        if _badge and st != "active":
            self._pill(meta, _badge, CB).pack(side="left", padx=(8, 0), anchor="n")
        if st == "failed" and error_category(sub) in ("unsupported", "not_found", "extractor"):
            sub += " · 사이트 주소라면 [사이트에서 영상 찾기]로 페이지 속 영상을 찾아보세요."
        if st in ("ok", "partial", "failed", "cancelled") and it.get("url") and it.get("title"):
            sub = (sub + " · " if sub and sub != it.get("title") else "") + host_of(it["url"])
            if sub.startswith(it.get("title") or "\0"):
                sub = sub[len(it["title"]):].lstrip(" ·") or host_of(it["url"])
        sl = tk.Label(meta, text=sub, bg=CB, fg=MUTED, font=(FONT, small), anchor="w",
                      justify="left", wraplength=max(160, wrap - 90 - (len(_badge) * 7 if _badge else 0)))
        sl.pack(side="left", padx=(8, 0), fill="x", expand=True)
        bar = None
        if st == "active":
            bar = ttk.Progressbar(mid, style="Card.Horizontal.TProgressbar", maximum=100)
            bar["value"] = self._active_pct
            bar.pack(fill="x", pady=(8, 0))
            sl.config(text=self._active_text or "준비 중…")
        def _b(text, cmd, accent=False):
            b = self._btn(acts, text, cmd, accent=accent, small=True)
            b.pack(side="left", padx=(4, 0))
            return b
        if st == "active":
            _b("취소", self.cancel_current)
        elif st == "queued":
            jid = it["key"][1]
            pos, n = it.get("pos", 0), it.get("n", 1)
            if n > 1:
                _up = _b("↑", lambda j=jid: self._card_move(j, -1))
                _dn = _b("↓", lambda j=jid: self._card_move(j, 1))
                if pos == 0:
                    _up.config(state="disabled")
                if pos >= n - 1:
                    _dn.config(state="disabled")
                Tooltip(_up, "한 칸 앞으로"); Tooltip(_dn, "한 칸 뒤로")
            if pos > 1:
                _b("맨 앞으로", lambda j=jid: self._card_front(j))
            _b("빼기", lambda j=jid: self._card_remove_job(j))
        elif st in ("ok", "partial"):
            _files = [f for f in (it.get("files") or []) if os.path.isfile(f)]
            if _files:
                _b("재생", lambda f=_files[0]: self._open_file(f), accent=True)
                _b("파일 위치", lambda f=_files[0]: self._reveal_file(f))
            else:
                _b("폴더 열기", lambda d=settings.get("out_dir"): self.open_folder(d))
            _b("✕", lambda r=it: self._card_dismiss(r))
        else:
            _cat = (it.get("category") or error_category(it.get("sub") or "")) if st == "failed" else ""
            if st == "failed" and _cat not in ("drm", "disk", "permission", "proxy", "ffmpeg", "live", "exists",
                                               "busy", "rate_limited", "network") and it.get("url"):
                _pg = (it.get("settings") or {}).get("page_url") or it["url"]
                _b("창으로 찾기", lambda u=_pg: self._find_in_window(u)).bind(
                    "<Enter>", lambda e: self.status.config(
                        text="보이는 브라우저 창으로 열어 사람 확인·로그인을 직접 통과하고 재생해서 찾습니다."), add="+")
            _logs = [f for f in (it.get("files") or []) if f.endswith(".txt") and os.path.isfile(f)]
            if st == "failed" and _logs:
                _b("실패 기록", lambda f=_logs[-1]: self._open_failure_log(f))
            _b("다시 받기", lambda r=it: self._card_retry(r), accent=True)
            _b("✕", lambda r=it: self._card_dismiss(r))
        _url = it.get("url") or ""
        if getattr(self, "_context_menu_for", None):
            _items = [("주소 복사", lambda u=_url: self._copy_text(u), lambda u=_url: bool(u)),
                      ("주소 칸에 넣기", lambda u=_url: (self._set_url(u), self.url.focus_set()), lambda u=_url: bool(u))]
            if st == "failed":
                _items.append(("yt-dlp 업데이트 확인", lambda: self._update_ytdlp(manual=True)))
                _items.append(("실패 기록 폴더 열기", self._open_failure_dir))
            if st == "queued":
                _jid = it["key"][1]
                _items[:0] = [("맨 앞으로", lambda j=_jid: self._card_front(j), lambda p=it.get("pos", 0): p > 0),
                              ("맨 뒤로", lambda j=_jid: self._card_move(j, 10 ** 6),
                               lambda p=it.get("pos", 0), n=it.get("n", 1): p < n - 1),
                              ("대기열에서 빼기", lambda j=_jid: self._card_remove_job(j)), (None, None)]
            if st in ("ok", "partial"):
                _fs = [f for f in (it.get("files") or []) if os.path.isfile(f)]
                if _fs:
                    _items[:0] = [("재생", lambda f=_fs[0]: self._open_file(f)),
                                  ("파일 위치 보기", lambda f=_fs[0]: self._reveal_file(f))]
                    _items += [(None, None), ("파일 삭제 (휴지통으로)…", lambda r=it: self._card_delete_files(r))]
                    for w in (f, tl, sl):  # 카드를 두 번 누르면 재생
                        w.bind("<Double-Button-1>", lambda e, p=_fs[0]: self._open_file(p))
                _items.append(("폴더 열기", lambda d=settings.get("out_dir"): self.open_folder(d)))
            for w in (f, tl, sl, mid, meta):
                with contextlib.suppress(Exception):
                    self._context_menu_for(w, _items)
        self._fit_card_text(f, acts, tl, sl, meta)
        return {"frame": f, "title": tl, "sub": sl, "bar": bar, "acts": acts, "meta": meta}

    def _fit_card_text(self, f, acts, tl, sl, meta):
        """제목·설명 줄바꿈 폭을 카드의 실제 남는 너비로 (오른쪽 버튼 묶음이 글자를 덮지 않게)."""
        with contextlib.suppress(Exception):
            lw = self._list.winfo_width()
            if lw <= 1:  # 아직 배치 전: 너비가 잡힌 뒤 한 번 더 맞춘다
                self._cards_fit_w = -999
                if not getattr(self, "_refit_pending", False):
                    self._refit_pending = True
                    def _refit():
                        self._refit_pending = False
                        self._layout_options()
                    self.after(150, _refit)
                lw = 700
            thumb = 0 if getattr(self, "_card_compact", False) else 142
            # 묶음 Frame의 reqwidth는 배치 계산 전(카드를 막 만든 때)엔 1이라 버튼 너비를 직접 더한다
            aw = 0
            for b in acts.pack_slaves():
                px = b.pack_info().get("padx", 0)
                px = sum(px) if isinstance(px, (tuple, list)) else int(px or 0)
                aw += b.winfo_reqwidth() + px
            avail = lw - 5 - thumb - max(aw, acts.winfo_reqwidth()) - 34
            tl.config(wraplength=max(140, avail))
            used = sum(w.winfo_reqwidth() + 8 for w in meta.pack_slaves() if w is not sl)
            sl.config(wraplength=max(110, avail - used))

    def _pill(self, parent, text, bg):
        """둥근 작은 꼬리표 (형식·음질 표시)."""
        fnt = self._f(-2) if self.fs > 9 else self._f(-1)
        m = tkfont.Font(font=fnt)
        w, h = m.measure(text) + 14, m.metrics("linespace") + 4
        c = tk.Canvas(parent, width=w, height=h, bg=bg, highlightthickness=0, bd=0)
        draw_round(c, 0, 0, w, h, h // 2, PILL_BG)
        c.create_text(w // 2, h // 2, text=text, font=fnt, fill=PILL_FG)
        return c

    def _card_delete_files(self, rec):
        from core import move_to_trash
        files = [f for f in (rec.get("files") or []) if os.path.isfile(f) and not f.endswith(".txt")]
        if not files:
            self.status.config(text="지울 파일이 없습니다. 이미 옮겼거나 지웠을 수 있습니다."); return
        if not messagebox.askyesno("파일 삭제", "이 파일을 휴지통으로 보낼까요?\n\n" +
                                   "\n".join(os.path.basename(f) for f in files[:5]), default="no", parent=self):
            return
        moved, failed = move_to_trash(files)
        if not failed:
            self._recent = [r for r in self._recent if r is not rec]
        self.status.config(text=f"휴지통으로 보냈습니다: {os.path.basename(files[0])}" if not failed
                           else "파일이 사용 중이거나 권한이 없어 지우지 못했습니다. 재생 중이면 닫고 다시 해 보세요.")
        self._render_cards(force=True)

    def _open_failure_log(self, path):
        """실패 기록 파일을 연다(메모장 등). 파일 탐색기에서도 선택해 보여 준다."""
        self._open_file(path)
        self.status.config(text=f"실패 기록 파일: {path} · 이 파일을 보내 주시면 원인을 볼 수 있습니다.")

    def _open_failure_dir(self):
        from core import FAILURE_DIR
        FAILURE_DIR.mkdir(parents=True, exist_ok=True)
        self.open_folder(str(FAILURE_DIR))

    def _find_in_window(self, url):
        """실패한 영상의 페이지를 보이는 브라우저 창으로 다시 찾는다(사람 확인·로그인을 직접)."""
        self._set_url(url)
        self._find_videos(mode="window")

    def _open_file(self, path):
        """받은 영상을 기본 플레이어로 연다."""
        if not os.path.isfile(path):
            self.status.config(text="파일을 찾을 수 없습니다. 옮겼거나 지웠을 수 있습니다."); return
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # noqa: S606 사용자가 받은 파일을 기본 앱으로
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
            self.status.config(text=f"재생: {os.path.basename(path)}")
        except Exception as e:
            self.status.config(text=f"파일을 열지 못했습니다: {e}")

    def _reveal_file(self, path):
        """탐색기에서 그 파일을 선택한 상태로 폴더를 연다."""
        if not os.path.isfile(path):
            self.status.config(text="파일을 찾을 수 없습니다. 옮겼거나 지웠을 수 있습니다."); return
        try:
            if sys.platform.startswith("win"):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", path])
            else:
                subprocess.Popen(["xdg-open", os.path.dirname(path)])
            self.status.config(text=f"파일 위치: {os.path.basename(path)}")
        except Exception as e:
            self.status.config(text=f"폴더를 열지 못했습니다: {e}")

    def _card_progress(self, pct, text):
        self._active_pct, self._active_text = pct, text
        c = self._cards.get(("job", getattr(self, "_current_job_id", None)))
        if c is not None:
            with contextlib.suppress(Exception):
                if c.get("bar") is not None:
                    c["bar"]["value"] = pct
                c["sub"].config(text=text)

    def _card_finish(self, ok, msg, partial, cancelled, files=None, category=""):
        """완료 이벤트에서 끝난 항목 카드를 남긴다 (_current_job을 지우기 전에 호출)."""
        url, settings = getattr(self, "_current_job", (None, None)) or (None, None)
        if not url:
            url = self._current_url
        if url:
            state = ("partial" if ok and partial else "ok" if ok else
                     "cancelled" if cancelled or str(msg) == "취소됨" else "failed")
            title = self._active_meta.get("title") or (str(msg)[:200] if ok else None)
            self._recent_add(url, settings, state, str(msg)[:300], title=title,
                             img=self._active_meta.get("img"), job_id=getattr(self, "_current_job_id", None),
                             files=files, category=category)
        self._current_job_id = None
        self._active_meta = {}
        self._active_pct, self._active_text = 0.0, ""
        self.after_idle(self._render_cards)

    def _recent_add(self, url, settings, state, msg, title=None, img=None, job_id=None, files=None, category=""):
        from core import sanitize_text
        self._recent_seq += 1
        self._recent.append({"key": ("done", self._recent_seq), "state": state, "url": url,
                             "settings": dict(settings) if isinstance(settings, dict) else {},
                             "title": sanitize_text(title)[:200] if title else None,
                             "sub": sanitize_text(msg or ""), "img": img, "job_id": job_id,
                             "files": [str(f) for f in (files or []) if isinstance(f, str)][:200],
                             "category": str(category or "")[:40]})
        del self._recent[:-200]

    def _card_front(self, jid):
        if self.jobs.move_to_front(jid):
            self._persist_queue(debounce=True)
            self.status.config(text="맨 앞으로 옮겼습니다.")
        else:
            self.status.config(text="이미 받기 시작했거나 삭제된 항목입니다.")
        self._render_cards(force=True)

    def _card_remove_job(self, jid):
        url = next((it["url"] for it in self.jobs.snapshot() if it["id"] == jid), None)
        if url is None or not self.jobs.remove(jid):
            self.status.config(text="이미 받기 시작했거나 삭제된 항목입니다.")
            self._render_cards(force=True); return
        self._add_tombstones([canonical_url_key(url)])
        self.pending = max(0, self.pending - 1)
        self._session_total = max(self._session_done, self._session_total - 1)
        if not self.pending and (not self.busy or self._backoff_waiting):
            self._recover_idle()
        else:
            self._sync_cancel_btn(); self._sync_resume_btn()
        self._persist_queue()
        self.status.config(text=f"대기열에서 뺐습니다. 기다리는 영상 {len(self.jobs)}개 남음"
                           + (" (대기열은 멈춰 있음)" if self.jobs.is_paused() and self.pending else "") + ".")
        self._render_cards(force=True)

    def _card_dismiss(self, rec):
        self._recent = [r for r in self._recent if r is not rec]
        if rec.get("state") in ("failed", "partial") and rec.get("url"):
            _k = canonical_url_key(rec["url"])
            _before = len(self._failed)
            self._failed = [f for f in self._failed if canonical_url_key(f[0]) != _k]
            if len(self._failed) != _before:
                self._persist_queue()
        self.status.config(text="목록에서 지웠습니다. (받은 파일은 그대로 있습니다)"
                           if rec.get("state") in ("ok", "partial") else "목록에서 지웠습니다.")
        self._render_cards(force=True)

    def _card_retry(self, rec):
        if getattr(self, "_preview_busy", False):
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 다시 받으세요."); return
        if self._settings_transient_guard():
            return
        url = rec.get("url")
        if not url:
            return
        key = canonical_url_key(url)
        existing = {canonical_url_key(u) for u in self.jobs.urls()}
        if self._current_url:
            existing.add(canonical_url_key(self._current_url))
        if key in existing:
            self.status.config(text="이미 받거나 기다리는 영상입니다."); return
        if self.pending >= 1000:
            self.status.config(text="대기열 상한(1000개)에 닿아 넣지 못했습니다."); return
        current = self.collect_settings()
        merged = dict(current)
        old = rec.get("settings") or {}
        merged.update({k: v for k, v in old.items() if k not in ("proxy", "cookie_file")})  # 프록시/쿠키 파일은 현재 설정
        if not self.pending:
            self._session_total = 0; self._session_done = 0
        self._tombstones.pop(key, None)
        self.jobs.put(url, merged, threading.Event()); self.pending += 1; self._session_total += 1
        self._failed = [f for f in self._failed if canonical_url_key(f[0]) != key]
        self._recent = [r for r in self._recent if r is not rec]
        self._skip_backoff.clear()
        self._sync_cancel_btn(); self._sync_resume_btn()
        self.write(f"다시 받기: {redact_url(url)}")
        self.status.config(text=(f"다시 받기: 대기열 {self.pending}개 (멈춰 있음 - [대기열 다시 시작]을 누르세요)"
                                 if self.jobs.is_paused() else f"다시 받기: 대기열 {self.pending}개")
                           + self._cooldown_note([url]))
        self._persist_queue()
        self._render_cards(force=True)

    def _on_item_meta(self, ev):
        _k, cid, title, thumb = ev[:4]
        if self._current_cancel is None or id(self._current_cancel) != cid:
            return  # 끝난 작업의 늦은 이벤트
        from core import sanitize_text
        if isinstance(title, str) and title:
            self._active_meta["title"] = sanitize_text(title)[:200]
        if isinstance(thumb, str) and thumb and not self._active_meta.get("thumb_req"):
            self._active_meta["thumb_req"] = True
            jid = self._current_job_id
            js = (getattr(self, "_current_job", (None, None)) or (None, None))[1]
            _settings = dict(js) if isinstance(js, dict) else dict(self.settings)
            def _work():
                data = None
                with contextlib.suppress(Exception):
                    data = fetch_thumbnail_png(thumb, _settings)
                if data:
                    self.events.put(("card_thumb", jid, data))
            threading.Thread(target=_work, daemon=True).start()
        self._render_cards()

    def _on_card_thumb(self, ev):
        _k, jid, data = ev
        try:
            img = tk.PhotoImage(data=data)
            fx = -(-img.width() // 120); fy = -(-img.height() // 68)
            k = max(1, fx, fy)
            if k > 1:
                img = img.subsample(k, k)
        except Exception:
            return
        if jid is not None and jid == getattr(self, "_current_job_id", None):
            self._active_meta["img"] = img
        else:
            for r in self._recent:
                if r.get("job_id") == jid and jid is not None:
                    r["img"] = img
        self._render_cards()

    # ---------- 사이트에서 영상 찾기 ----------
    def _find_videos(self, mode="auto"):
        if getattr(self, "_preview_busy", False):
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 다시 눌러 주세요."); return
        if self._settings_transient_guard():
            return
        urls = split_urls(self.url.get())
        if not urls:
            self.status.config(text="영상을 찾을 사이트 주소를 먼저 붙여넣으세요. 게시글·채널·재생목록 주소도 됩니다.")
            self.url.focus_set(); return
        page = urls[0]
        from core import merge_file_cooldown as _merge_cd
        _merge_cd(self._cooldown)
        wait = self._cooldown.wait_seconds(page)
        if wait > 0:
            self.status.config(text=f"요청 과다(429)로 쉬는 중입니다. {wait}초 뒤 다시 시도하세요."); return
        old = getattr(self, "_find_win", None)
        if old is not None and old.winfo_exists():
            with contextlib.suppress(Exception):
                old._cancel.set(); old.destroy()
        settings = self.collect_settings()
        win = tk.Toplevel(self); self._find_win = win
        win.title("사이트에서 영상 찾기"); self._fit(win, 700, 560)
        win.configure(bg=BG); win.transient(self)
        cancel_ev = threading.Event(); win._cancel = cancel_ev
        head = tk.Label(win, text="영상을 찾는 중…", bg=BG, fg=FG, font=(FONT, self.fs + 2, "bold"), anchor="w")
        head.pack(fill="x", padx=14, pady=(14, 2))
        info = tk.Label(win, text=self._url_label(page), bg=BG, fg=MUTED, font=(FONT, self.fs), anchor="w",
                        justify="left", wraplength=640)
        info.pack(fill="x", padx=14)
        win.bind("<Configure>", lambda e, _w=win, _l=info: _l.config(wraplength=max(200, _w.winfo_width() - 28)), add="+")
        brow = tk.Frame(win, bg=BG); brow.pack(side="bottom", fill="x", padx=14, pady=(6, 14))
        hint = tk.Label(win, text="", bg=BG, fg=MUTED, font=(FONT, self.fs), anchor="w")
        hint.pack(side="bottom", fill="x", padx=14)
        lf = tk.Frame(win, bg=BG); lf.pack(fill="both", expand=True, padx=14, pady=(10, 4))
        box = tk.Listbox(lf, bg=CARD, fg=FG, relief="flat", font=(FONT, self.fs), selectmode="multiple",
                         selectbackground=ACCENT, selectforeground="white", activestyle="dotbox",
                         exportselection=False, highlightthickness=2, highlightcolor=FOCUS,
                         highlightbackground=BG)
        ys = ttk.Scrollbar(lf, orient="vertical", command=box.yview)
        box.config(yscrollcommand=ys.set)
        ys.pack(side="right", fill="y"); box.pack(side="left", fill="both", expand=True)
        box.insert("end", "  사이트에서 받을 수 있는 영상을 찾고 있습니다. 채널·재생목록은 시간이 걸릴 수 있습니다…")
        state = {"items": [], "cancel": cancel_ev}
        def close():
            state["cancel"].set()
            with contextlib.suppress(Exception):
                win.destroy()
            self.url.focus_set()
        def sync_sel(_e=None):
            n = len(box.curselection()) if state["items"] else 0
            dl.config(text=f"선택한 {n}개 받기" if n else "선택한 영상 받기",
                      state="normal" if n else "disabled")
            if state["items"]:
                hint.config(text=f"{len(state['items'])}개 중 {n}개 선택 · 클릭으로 고르고 빼기, Ctrl+A 전체 선택")
        def select_all(on=True):
            if not state["items"]:
                return "break"
            box.selection_set(0, "end") if on else box.selection_clear(0, "end")
            sync_sel(); return "break"
        def download():
            chosen = [state["items"][i] for i in box.curselection() if i < len(state["items"])]
            if not chosen:
                hint.config(text="받을 영상을 먼저 고르세요."); return
            extra = {}
            for it in chosen:
                e = dict(it.get("extra") or {})  # 브라우저로 찾은 영상: 실제 헤더·쿠키·페이지 주소·재생 녹화
                if it.get("referer") and not e.get("referer"):
                    e["referer"] = it["referer"]  # 핫링크 방지 서버용: 영상을 실은 페이지에서 온 요청으로
                if it.get("save_title"):
                    e["title_hint"] = it["save_title"]  # index.m3u8 같은 이름 대신 페이지 제목으로 저장
                if e:
                    extra[canonical_url_key(it["url"])] = e
            state["cancel"].set()
            with contextlib.suppress(Exception):
                win.destroy()
            self._set_url(" ".join(it["url"] for it in chosen))
            self.add(extra=extra)
        b_all = self._btn(brow, "전체 선택", lambda: select_all(True)); b_all.pack(side="left")
        b_none = self._btn(brow, "선택 해제", lambda: select_all(False)); b_none.pack(side="left", padx=(6, 0))
        b_close = self._btn(brow, "닫기", close); b_close.pack(side="right")
        b_deep = self._btn(brow, "브라우저로 깊게 찾기", lambda: start(deep=True))
        b_deep.pack(side="left", padx=(6, 0))
        b_deep._fs = self.fs
        Tooltip(b_deep, "화면 없는 브라우저(Edge/Chrome)로 페이지를 열어 실제로 재생되는 영상 주소를 찾습니다. "
                        "주소를 숨긴 사이트용이며 최대 30초 걸립니다. DRM 보호 영상은 받을 수 없습니다.")
        def _win_click():
            if state.get("browsing"):
                state["win_stop"].set()  # 찾기 끝: 창을 닫고 지금까지 찾은 것으로 목록을 만든다
                b_win.config(state="disabled", text="정리하는 중…")
            else:
                start(deep="window")
        b_win = self._btn(brow, "브라우저 창으로 찾기", _win_click)
        b_win.pack(side="left", padx=(6, 0))
        b_win._fs = self.fs
        Tooltip(b_win, "보이는 브라우저 창으로 페이지를 엽니다. 사람 확인(캡차)·로그인·광고 닫기를 직접 하고 "
                       "영상을 재생하면, 그동안 재생되는 영상을 찾아 목록에 올립니다. 이 창의 로그인은 "
                       "프로그램 전용이라 평소 브라우저와 섞이지 않고 다음에도 유지됩니다.")
        dl = self._btn(brow, "선택한 영상 받기", download, accent=True); dl.pack(side="right", padx=(0, 6))
        dl.config(state="disabled"); b_all.config(state="disabled"); b_none.config(state="disabled")
        b_deep.config(state="disabled"); b_win.config(state="disabled")
        def fill(items, note):
            if not win.winfo_exists():
                return
            state["items"] = list(items or [])
            state["browsing"] = False
            box.delete(0, "end")
            box.config(selectmode="multiple")
            b_deep.config(state="normal")
            b_win.config(state="normal", text="브라우저 창으로 찾기")
            if not state["items"]:
                head.config(text="영상을 찾지 못했습니다")
                box.insert("end", "  " + (note or "이 페이지에서 받을 수 있는 영상을 찾지 못했습니다."))
                box.config(selectmode="browse")
                hint.config(text="사람 확인·로그인이 필요한 사이트면 [브라우저 창으로 찾기]로 창을 열어 직접 통과한 뒤 재생해 보세요.")
                b_close.focus_set(); return
            n = len(state["items"])
            head.config(text=f"영상 {n}개를 찾았습니다")
            if note:
                info.config(text=f"{self._url_label(page)}\n{note}")
            def _row(i, it):
                parts = [it.get("title") or self._url_label(it["url"])]
                if it.get("is_live"):
                    parts.append("라이브(받지 않음)")
                elif it.get("duration"):
                    parts.append(human_eta(it["duration"]).replace(" 남음", ""))
                if it.get("size"):
                    parts.append(human_size(it["size"]))
                if it.get("ad"):
                    parts.append("광고로 보임")
                if it.get("kind") == "record":
                    parts.append("재생하면서 받음(16배속)")
                elif it.get("source") == "페이지":
                    parts.append("페이지에서 찾음")
                elif it.get("source") == "브라우저":
                    parts.append("브라우저로 찾음")
                elif it.get("source") == "브라우저 창":
                    parts.append("브라우저 창에서 찾음")
                return f"{i}. " + "  ·  ".join(str(p) for p in parts)
            box.insert("end", *(_row(i, it) for i, it in enumerate(state["items"], 1)))
            _has_main = any(not it.get("ad") for it in state["items"])
            for i, it in enumerate(state["items"]):
                if not it.get("is_live") and not (it.get("ad") and _has_main):
                    box.selection_set(i)  # 광고로 보이는 것은 처음엔 선택하지 않음
            for b in (b_all, b_none):
                b.config(state="normal")
            sync_sel(); box.focus_set(); box.activate(0)
        win._fill = fill
        box.bind("<<ListboxSelect>>", sync_sel)
        box.bind("<Control-a>", lambda e: select_all(True))
        box.bind("<Control-A>", lambda e: select_all(True))
        box.bind("<Return>", lambda e: (download(), "break")[1])
        win.bind("<Escape>", lambda e: (close(), "break")[1])
        win.protocol("WM_DELETE_WINDOW", close)
        self._polish(win)
        self._tab_order([box, b_all, b_none, b_deep, b_win, dl, b_close])
        _wid = id(win)
        def start(deep="auto"):
            state["cancel"].set()  # 이전 찾기 중단
            ev = threading.Event(); state["cancel"] = ev; win._cancel = ev
            stop = threading.Event(); state["win_stop"] = stop
            state["items"] = []
            state["live"] = []
            state["browsing"] = deep == "window"
            box.delete(0, "end")
            if deep == "window":
                head.config(text="브라우저 창에서 영상을 재생하세요")
                box.insert("end", "  열린 브라우저 창에서 사람 확인·로그인을 직접 통과하고 영상을 재생하세요.",
                           "  재생되는 영상이 여기에 바로 나타납니다. 다 됐으면 [찾기 끝]을 누르거나 브라우저 창을 닫으세요.")
            else:
                head.config(text="영상을 찾는 중…")
                box.insert("end", "  브라우저로 페이지를 열어 재생되는 영상 주소를 찾고 있습니다… (최대 30초)" if deep is True
                           else "  사이트에서 받을 수 있는 영상을 찾고 있습니다. 채널·재생목록은 시간이 걸릴 수 있습니다…")
            for b in (dl, b_all, b_none, b_deep, b_win):
                b.config(state="disabled")
            if deep == "window":
                b_win.config(state="normal", text="찾기 끝")
            def _st(m):
                self.events.put(("scan_status", _wid, m))
            def _live(it):
                self.events.put(("scan_live", _wid, it))
            def work():
                try:
                    if deep == "window":
                        items, note = browse_page(page, settings, on_found=_live, on_status=_st,
                                                  stop_flag=lambda: ev.is_set() or stop.is_set())
                    else:
                        items, note = scan_page(page, settings, cancel_flag=ev.is_set, deep=deep, on_status=_st)
                except Cancelled:
                    return
                except Exception as e:
                    log(f"영상 찾기 오류: {e}")
                    items, note = [], f"영상을 찾는 중 오류가 났습니다: {str(e)[:150]}"
                if not ev.is_set():
                    self.events.put(("scan_result", _wid, page, items, note))
            threading.Thread(target=work, daemon=True).start()
            self.status.config(text="사이트에서 영상을 찾는 중…")
        def show_status(m):
            if win.winfo_exists() and not state["items"] and not state.get("browsing"):
                head.config(text="깊게 찾는 중…")
                box.delete(0, "end"); box.insert("end", "  " + m)
        win._status = show_status
        def show_live(it):
            if not win.winfo_exists() or not state.get("browsing"):
                return
            state["live"].append(it)
            kind = "재생목록" if it.get("kind") == "manifest" else "영상 파일"
            box.insert("end", f"  ● 찾음: {kind} · {self._url_label(it.get('url') or '')}")
            head.config(text=f"영상 {len(state['live'])}개 찾는 중 · 다 됐으면 [찾기 끝]")
            box.see("end")
        win._live = show_live
        start("window" if mode == "window" else "auto")

    def _on_scan_result(self, ev):
        _k, wid, page, items, note = ev
        if note and is_rate_limited(note):
            self._cooldown.record_rate_limited(page, note)
            self._persist_queue()
        win = getattr(self, "_find_win", None)
        if win is None or id(win) != wid or not win.winfo_exists():
            return
        win._fill(items, note)
        self.status.config(text=f"영상 {len(items)}개를 찾았습니다. 골라서 받으세요." if items
                           else "영상을 찾지 못했습니다: " + str(note or "")[:120])

    # ---------- 동작 ----------
    def write(self, msg):  # 메인 스레드 전용 (워커는 events 큐 경유)
        from core import sanitize_text
        text = sanitize_text(msg)  # 제목 속 ESC/개행으로 가짜 기록 줄 방지
        at_bottom = self.logbox.yview()[1] >= 0.999  # 읽는 중이면 끌어내리지 않음
        self.logbox.insert("end", text + "\n")
        self._log_writes = getattr(self, "_log_writes", 0) + 1
        if self._log_writes >= 50 or text.count("\n") > 20:
            self._log_writes = 0
            lines = int(self.logbox.index("end-1c").split(".")[0])
            if lines > 500:
                self.logbox.delete("1.0", f"{lines-500}.0")
        if at_bottom:
            self.logbox.see("end")

    def paste(self):
        if getattr(self, "_preview_busy", False):
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 붙여넣으세요."); return
        try:
            clip = self.clipboard_get().strip()
        except tk.TclError:
            clip = ""
        if not clip:
            self.status.config(text="복사한 내용이 없습니다. 영상 주소를 먼저 복사하세요.")
            return  # 기존 입력을 지우지 않는다
        raw_clip = clip
        found = split_urls(clip)
        if found:
            clip = " ".join(found)  # "제목 + URL" 공유 문구에서도 주소만 가져옴
        else:
            self.status.config(text="복사한 내용이 영상 주소가 아닙니다. https:// 로 시작하는 주소를 복사하세요.")
            return
        _had_input = bool(self.url.get().strip()) and self.url.get().strip() != self.auto_filled
        self._set_url(clip); self.url.focus_set()
        _n = len(found)
        self.status.config(text=(f"기존 입력을 URL {_n}개로 바꿨습니다. 다운로드를 누르세요." if _had_input
                           else f"복사한 URL {_n}개를 가져왔습니다. 다운로드를 누르세요."))
        self.last_clip = self._clip_fingerprint(raw_clip); self.auto_filled = ""; self._clip_pending = None  # 수동 붙여넣기는 사용자 입력: 감시가 덮지 않게 (67회차 B)

    @staticmethod
    def _clip_fingerprint(clip):
        import hashlib
        return hashlib.sha256(clip.encode("utf-8", "ignore")).hexdigest() if clip else ""  # 가운데만 다른 복사도 구분 (67회차 A)

    def _watch_clipboard(self):
      try:
        if self.settings.get("clipboard_watch", True):
            try:
                clip = self.clipboard_get().strip()
            except tk.TclError:
                clip = ""
            fingerprint = self._clip_fingerprint(clip)
            if fingerprint == self.last_clip and not getattr(self, "_clip_pending", None):
                return  # 같은 클립보드면 200k 텍스트를 1.5초마다 재파싱하지 않음 (49회차)
            current = self.url.get().strip()
            found = split_urls(clip) if clip else []
            import time as _t2
            if getattr(self, "_clip_pending", None) and _t2.monotonic() - getattr(self, "_clip_pending_since", 0) > 60:
                # 만료 지문은 보류 중이던 복사 기준. 그 사이 새로 복사한 주소까지
                # 만료로 버리면 다시 복사해도 안 채워진다 (70회차 B 재현)
                self._clip_expired_fp = self._clip_pending
                self._clip_pending = None
                if fingerprint == self._clip_expired_fp:
                    self.last_clip = fingerprint  # 옛 보류 복사가 뒤늦게 되살아나지 않게
            if fingerprint != getattr(self, "_clip_expired_fp", None):
                self._clip_expired_fp = None
            can_fill = (not self._in_dialog() and self._current_cancel is None
                        and not self.pending
                        and not getattr(self, "_preview_busy", False)
                        and (not current or current == self.auto_filled))
            if found and can_fill:
                self.last_clip = fingerprint; self._clip_pending = None
                self.auto_filled = " ".join(found)
                self._set_url(self.auto_filled)
                self.status.config(text="복사한 URL을 가져왔습니다. 다운로드를 누르세요.")
            elif found and fingerprint == getattr(self, "_clip_expired_fp", None):
                self.last_clip = fingerprint  # 만료된 보류는 같은 내용으로 되살리지 않음
            elif found:
                # 못 채운 복사는 버리지 않고 보류: 조건이 풀리면 채운다 (55회차).
                # 첫 실행 환영창/수동 입력/멈춘 대기열에서 같은 URL 재복사로도 안 채워지던 것 수정.
                import time as _t
                if getattr(self, "_clip_pending", None) != fingerprint:
                    self._clip_pending_since = _t.monotonic()
                self._clip_pending = fingerprint
            elif clip:
                self.last_clip = fingerprint; self._clip_pending = None
      except Exception:
        pass
      finally:
        if not self._closed:
            self.after(1500, self._watch_clipboard)

    _WIDGET_KEYS = ("quality", "cookies", "audio_only", "playlist", "subtitles",
                    "format", "open_when_done", "large_font", "mode", "music_format", "audio_quality",
                    "music_cover", "music_tags")
    def _widget_values(self):
        music = self._mode() == "music"
        return {
            "quality": self.quality.get(),
            "cookies": {v: k for k, v in self._cookie_labels.items()}.get(self.cookies.get(), "chrome"),
            "audio_only": music, "playlist": self.playlist.get(),
            "subtitles": self.subs.get(), "format": self.fmt.get(),
            "open_when_done": self.open_done.get(), "large_font": self.large_font.get(),
            "mode": "music" if music else "video", "music_format": self.mfmt.get(),
            "audio_quality": self.aq.get(), "music_cover": self.music_cover.get(), "music_tags": self.music_tags.get(),
        }
    def _apply_widget_values(self, values):
        if values.get("quality"): self.quality.set(values["quality"])
        if values.get("cookies"): self.cookies.set(self._cookie_labels.get(values["cookies"], "Chrome"))
        if values.get("format") in VIDEO_FORMATS: self.fmt.set(values["format"])
        if values.get("music_format") in AUDIO_FORMATS: self.mfmt.set(values["music_format"])
        if values.get("audio_quality") in AUDIO_QUALITIES: self.aq.set(values["audio_quality"])
        for key, var in (("playlist", self.playlist), ("subtitles", self.subs), ("open_when_done", self.open_done),
                         ("large_font", self.large_font), ("music_cover", self.music_cover),
                         ("music_tags", self.music_tags)):
            if key in values:
                var.set(bool(values[key]))
        if values.get("mode") in ("video", "music") and values["mode"] != self._mode():
            self._set_mode(values["mode"], save=False)

    def _settings_transient_guard(self) -> bool:
        """시작 시 설정을 못 읽었으면 프록시 확인 전 작업을 막는다.
        True면 막아야 함."""
        if getattr(self, "_settings_state", "") == "transient":
            _f, _st = load_settings_with_status()
            if _st == "transient":
                messagebox.showwarning("설정 읽기 실패",
                    "설정 파일을 읽을 수 없어 시작하지 않았습니다. 프록시 설정을 확인하지 못한 채 직접 접속하는 것을 막기 위해서입니다. 잠시 뒤 다시 시도하세요.")
                return True
            self._settings_state = _st; self.settings = _f; self._settings_base = dict(_f)
            # 복구된 설정을 위젯에도 반영하지 않으면 기본값 위젯이 파일 설정을
            # 덮어쓴다 (65회차 B). 큰 글씨는 재실행 시 적용된다.
            with contextlib.suppress(Exception):
                self._apply_settings_to_widgets()
                self.attributes("-topmost", bool(_f.get("topmost", True)))
        return False

    def collect_settings(self):
        fresh, state = load_settings_with_status()
        if state == "transient":
            # 일시 읽기 실패에 기본값(프록시 꺼짐 등)으로 작업을 실행하지 않는다.
            # 마지막으로 알던 설정을 유지하고 저장은 건너뛴다.
            self.write("설정 파일을 지금 읽을 수 없어 마지막 설정을 그대로 씁니다.")
            self.settings.update(self._widget_values())
            self._sync_adv_label()
            return job_settings_for_mode(self.settings)
        # 위젯을 건드리지 않았는데 파일이 바뀌었으면(다른 창/CLI) 위젯을
        # fresh로 맞춘다. 안 그러면 옛 위젯 값이 "사용자 변경"으로 오인돼
        # 상대 변경을 되돌린다 (44회차 재현).
        widget_now = self._widget_values()
        base_widgets = {k: self._settings_base.get(k) for k in self._WIDGET_KEYS}
        synced = {}
        for k in self._WIDGET_KEYS:
            if widget_now.get(k) == base_widgets.get(k) and fresh.get(k) != widget_now.get(k):
                synced[k] = fresh.get(k)
        if synced:
            self._apply_widget_values(synced)
            widget_now = self._widget_values()
        for k in ("out_dir", "playlist_limit", "speed_limit_kbps", "connections", "proxy", "cookie_file",
                  "filename_style", "ytdlp_auto_update", "auto_preview", "record_fallback",
                  "thumbnail", "embed_chapters", "topmost", "clipboard_watch"):
            self.settings[k] = fresh.get(k, self.settings.get(k))
        with contextlib.suppress(Exception):
            if self.winfo_width() > 1 and self.winfo_height() > 1:
                if _is_maximized(self):
                    # 최대화 크기로 보통 크기를 덮으면 복원 시 원래 크기가
                    # 사라진다. 보통 크기/위치는 파일 값을 보존한다 (66회차).
                    for _k in ("window_width", "window_height", "window_x", "window_y"):
                        self.settings[_k] = fresh.get(_k, self.settings.get(_k))
                    self.settings["window_maximized"] = True
                else:
                    _sw, _sh = self.winfo_screenwidth(), self.winfo_screenheight()
                    _saved_w, _saved_h = getattr(self, "_saved_window", (0, 0))
                    # 화면보다 커서 클램프된 크기로 저장값을 덮으면 도킹 해제 후
                    # 원래 크기가 영구 소실된다 (65회차 B). 단 현재 크기가
                    # 클램프값 그대로일 때만 보존한다. 사용자가 일부러 줄인
                    # 크기까지 보존하면 축소가 영원히 기억되지 않는다 (66회차 B).
                    self.settings["window_width"] = (_saved_w if _saved_w > _sw - 40
                                                     and abs(self.winfo_width() - (_sw - 40)) <= 2
                                                     else self.winfo_width())
                    self.settings["window_height"] = (_saved_h if _saved_h > _sh - 80
                                                      and abs(self.winfo_height() - (_sh - 80)) <= 2
                                                      else self.winfo_height())
                    self._saved_window = (self.settings["window_width"],
                                          self.settings["window_height"])
                    # winfo_y는 제목 표시줄 높이를 포함해 재시작마다 창이
                    # 아래로 밀린다 (66회차 Xvfb 실측). geometry() 좌표로 저장.
                    _gm = re.fullmatch(r"\d+x\d+([+-]\d+)([+-]\d+)", self.geometry())
                    if _gm:
                        self.settings["window_x"] = int(_gm.group(1))
                        self.settings["window_y"] = int(_gm.group(2))
                    else:
                        self.settings["window_x"] = self.winfo_x()
                        self.settings["window_y"] = self.winfo_y()
                    self.settings["window_maximized"] = False
        self._settings_base = dict(fresh)
        for k in ("music_dir", "auto_find"):
            self.settings[k] = fresh.get(k, self.settings.get(k))
        self.settings.update(self._widget_values())
        if self.settings != fresh:  # 바뀐 게 없으면 재작성+fsync 낭비 방지
            if save_settings(self.settings, base=self._settings_base, timeout=0.5):
                self._settings_base = dict(self.settings)
            else:
                self.status.config(text="설정 저장에 실패했습니다. 이번 실행에만 적용됩니다.")
                self.write("설정 저장에 실패했습니다. 이번 실행에만 적용됩니다.")
        else:
            self._settings_base = dict(self.settings)
        self._sync_adv_label()
        # 작업용 설정: 음악 탭이면 음원만·음악 폴더·커버/곡 정보 (저장 설정은 그대로)
        return job_settings_for_mode(self.settings)

    def _cooldown_note(self, urls):
        """넣은 주소 중 쿨다운(429) 대기 중인 게 있으면 상태줄 병기 문구 (69회차 B)."""
        try:
            from core import merge_file_cooldown as _merge_cd
            _merge_cd(self._cooldown)
            waits = [self._cooldown.wait_seconds(u) for u in urls]
        except Exception:
            return ""
        waiting = [w for w in waits if w > 0]
        if not waiting:
            return ""
        if len(waiting) == len(waits):
            return f" · 요청 과다(429)로 약 {max(waiting)}초 쉬었다 받습니다"
        return f" · 일부는 요청 과다(429)로 약 {max(waiting)}초 쉬었다 받습니다"

    def add(self, extra=None):
        """주소 칸의 주소를 대기열에 넣는다. extra={정규화 주소: 항목별 설정}은
        영상 찾기 결과의 Referer·제목처럼 그 주소에만 붙일 설정."""
        if getattr(self, "_auto_busy", False):
            # 자동 정보 확인 중에 바로 다운로드: 확인 결과는 버리고 바로 받는다
            self._preview_gen += 1; self._auto_busy = False; self._preview_auto = False
        # 건너뛰기 토큰은 실제로 투입될 때만 지운다: 거부된 시도가 지우면
        # 쉬는 중 Esc 건너뛰기가 무효가 된다 (72회차 B8)
        if getattr(self, "_preview_busy", False):
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 다운로드를 누르세요."); return
        if self._settings_transient_guard():
            return
        raw = self.url.get()
        urls = split_urls(raw)
        _leftover = []
        if len(urls) > 200:
            _leftover.extend(urls[200:]); urls = urls[:200]
        # 주소처럼 보이지만 못 알아본 토큰은 버리지 않고 남긴다 (입력 유실 방지, 62회차)
        _url_keys = {canonical_url_key(u) for u in urls}
        for _tok in raw.replace(",", " ").split():
            if "://" in _tok and not any(canonical_url_key(x) in _url_keys for x in split_urls(_tok)):
                _leftover.append(_tok)  # 조사/괄호 붙은 투입 주소가 못 넣은 것으로 남지 않게 (67회차 A)
        if not urls:
            # 더블클릭 두 번째 클릭에 경고 모달이 뜨지 않게 상태줄로 (68회차 B)
            self.status.config(text="영상 주소를 붙여넣으세요. https://, http://, www. 로 시작하는 주소를 쓸 수 있습니다.")
            self.url.focus_set(); return
        if self.playlist.get():
            self.write(f"재생목록을 받습니다. 안전을 위해 최대 {self.settings.get('playlist_limit') or 100}개까지만 받습니다.")
        room = max(0, 1000 - self.pending)
        if room == 0:
            messagebox.showwarning("알림", f"대기열 상한(1000개)에 닿았습니다. 지금 {self.pending}개가 있어, {max(1, self.pending - 999)}개 이상 끝나야 새로 넣을 수 있습니다.")
            return
        if len(urls) > room:
            _leftover.extend(urls[room:]); urls = urls[:room]
        settings = self.collect_settings()
        self._last_result_word = ""
        if not self.pending:
            self._session_total = 0; self._session_done = 0
        existing = {canonical_url_key(u) for u in self.jobs.urls()}
        if self._current_url:
            existing.add(canonical_url_key(self._current_url))
        added = skipped = 0
        _added_urls = []
        for u in urls:
            if canonical_url_key(u) in existing:
                skipped += 1
                continue
            existing.add(canonical_url_key(u))
            self._tombstones.pop(canonical_url_key(u), None)  # 사용자가 다시 넣은 건 허용
            _job_settings = settings
            if extra and canonical_url_key(u) in extra:
                _job_settings = {**settings, **extra[canonical_url_key(u)]}
            self.jobs.put(u, _job_settings, threading.Event()); self.pending += 1; added += 1
            _added_urls.append(u)
            self._session_total += 1
            self.write(f"대기열 추가: {redact_url(u)}")
        if skipped:
            self.write(f"이미 받거나 기다리는 주소 {skipped}개는 중복이라 넣지 않았습니다. 끝나면 다시 넣을 수 있습니다.")
        if added:
            self._skip_backoff.clear()  # 낡은 건너뛰기 토큰이 다음 쿨다운을 무단 생략하지 않게
        if not added:
            self.status.config(text="새로 넣을 주소가 없습니다 (중복). 주소는 그대로 뒀습니다.")
            self.url.focus_set()
            return
        # 방금 넣은 주소가 클립보드 보류와 같으면 보류를 지운다 (완료 후 되살아남 방지, 62회차)
        with contextlib.suppress(Exception):
            _clip = self.clipboard_get().strip()
            if _clip and set(split_urls(_clip)) <= set(urls):
                self.last_clip = self._clip_fingerprint(_clip); self._clip_pending = None
        self.url.delete(0, "end")
        self._thumb_url_changed()  # 투입 후 빈 주소 아래 옛 캡션 잔류 방지 (65회차 B)
        self._url_undo = [self.url.get()]; self._url_redo = []  # 투입한 주소 undo로 되살리지 않게
        if _leftover:
            self.url.insert(0, " ".join(_leftover))
            self.write(f"넣지 못한 주소 {len(_leftover)}개는 주소 칸에 남겨 뒀습니다.")
        self.url.focus_set()
        if self._current_cancel is None:
            self.bar["value"] = 0
        self._sync_cancel_btn()
        _st = f"대기열 {self.pending}개 (멈춰 있음 - [다시 시작]을 누르세요)" if self.jobs.is_paused() else f"대기열 {self.pending}개"
        self.status.config(text=_st + self._cooldown_note(_added_urls)
                           + (f" · 못 넣은 주소 {len(_leftover)}개는 칸에 남김" if _leftover else ""))
        self._sync_resume_btn()
        self._persist_queue()

    def _sync_adv_label(self):
        lbl = getattr(self, "adv_lbl", None)
        if lbl is None:
            return
        parts = []
        if self.settings.get("proxy"):
            parts.append("프록시 사용 중")
        cf = self.settings.get("cookie_file")
        if cf:
            parts.append("쿠키 파일 사용 중 (브라우저 선택 무시)" if Path(str(cf).strip().strip('"')).expanduser().is_file()
                         else "⚠ 쿠키 파일이 없습니다 ([설정] 확인)")
        if self.settings.get("speed_limit_kbps"):
            parts.append(f"속도 제한 {self.settings['speed_limit_kbps']}KB/s")
        elif self.settings.get("connections"):
            parts.append(f"동시 연결 {self.settings['connections']}개")
        if self.settings.get("thumbnail"):
            parts.append("썸네일")
        if self.settings.get("embed_chapters"):
            parts.append("챕터")
        if self.settings.get("playlist_limit"):
            parts.append(f"재생목록 최대 {self.settings['playlist_limit']}개")
        if self.settings.get("filename_style", "title") != "title":
            from core import FILENAME_STYLES as _FNS
            parts.append(f"파일 이름: {_FNS.get(self.settings.get('filename_style'), '')}")
        if not self.settings.get("ytdlp_auto_update", True):
            parts.append("yt-dlp 자동 업데이트 끔")
        if not self.settings.get("auto_find", True):
            parts.append("실패 시 자동 찾기 끔")
        # 기본값(항상 위·복사 주소 가져오기)은 늘어놓지 않는다: 바꾼 것만 보이게
        lbl.config(text=("⚙ " + " · ".join(parts)) if parts else "")
        _ck = getattr(self, "cookies", None)
        if _ck is not None:
            with __import__("contextlib").suppress(Exception):
                # 정보 확인 중에는 collect_settings가 거쳐도 잠금 유지 (68회차 점검 B1)
                _ck.config(state="disabled" if (cf or getattr(self, "_preview_busy", False)) else "readonly")

    def _set_preview_guard(self, on):
        """정보 확인 중에는 결과에 영향을 주는 옵션을 잠근다 (68회차).
        예전에는 확인 중 옵션을 바꾸면 기다린 뒤 결과를 버렸는데,
        잠그면 그 헛수고가 없고 상태도 눈에 보인다."""
        import contextlib as _ctx
        with _ctx.suppress(Exception):
            _ws = (self.quality, self.cookies, self.fmt, self.mfmt, self.aq, self._cb_play, self._cb_play_m,
                   self._cb_subs, self._cb_cover, self._cb_tags,
                   self._b_paste, self._b_change, self._b_hist, self._b_adv, self._b_find)
            if on:
                for w in _ws:
                    w.config(state="disabled")
            else:
                for w in _ws:
                    w.config(state="normal")
                self.aq.config(state="disabled" if self.mfmt.get() in ("flac", "wav") else "normal")
                self._sync_adv_label()  # 쿠키 파일 사용 중이면 로그인 콤보 비활성 복원

    def _sync_title(self):
        """창 제목을 현재 상태에서 파생 (68회차). 정보 확인/쉬는 중/멈춤도
        작업 표시줄에서 보이게 한다. 흩어진 title() 호출 통일."""
        base = f"영상 다운로드 로더 v{VERSION}"
        try:
            if getattr(self, "_preview_busy", False):
                word = "정보 확인 중…"
            elif getattr(self, "_worker_current", None) is not None:
                word = f"받는 중… ({self.pending}개)" if self.pending > 1 else "받는 중…"
                if self.jobs.is_paused():
                    word += " (멈춤 예정)"
            elif self.pending and self.jobs.is_paused():
                word = "멈춤"
            elif getattr(self, "_backoff_waiting", False) and self.pending:
                word = "쉬는 중…"
            elif self.pending:
                word = f"받는 중… ({self.pending}개)" if self.pending > 1 else "받는 중…"
            else:
                word = getattr(self, "_last_result_word", "")
            self.title(f"{word} - {base}" if word else base)
        except Exception:
            pass

    def _sync_cancel_btn(self):
        """취소 버튼 라벨/활성을 현재 상태에서 파생 (62회차). 흩어진 config 호출 통일."""
        self._sync_title()
        btn = getattr(self, "cancel_btn", None)
        if btn is None:
            return
        if getattr(self, "_preview_busy", False):
            btn.config(text="현재 항목 취소", state="disabled")  # 취소 버튼은 정보 확인 쪽 하나만
        elif getattr(self, "_backoff_waiting", False) and self.pending:
            # 멈춘 상태의 건너뛰기는 다시 시작 시 무효가 돼 모순이라 비활성 (68회차 B)
            btn.config(text="쉬는 시간 건너뛰기",
                       state="disabled" if self.jobs.is_paused() else "normal")
        elif getattr(self, "_worker_current", None) is not None or (self.pending and not self.jobs.is_paused()):
            btn.config(text="현재 항목 취소", state="normal")
        else:
            btn.config(text="현재 항목 취소", state="disabled")
        self.after_idle(self._layout_options)  # 라벨 길이 변화로 접기 재평가 (63회차 B)

    def _sync_resume_btn(self):
        """대기열 멈춤/다시 시작 한 버튼 (2.4). 멈춰 있으면 다시 시작, 받는 중이면 멈춤."""
        self._sync_title()
        btn = getattr(self, "resume_btn", None)
        if btn is not None:
            if self.jobs.is_paused():
                btn.config(text="대기열 다시 시작", state="normal" if self.pending else "disabled")
            else:
                running = bool(self.pending) or getattr(self, "_worker_current", None) is not None
                btn.config(text="대기열 멈춤", state="normal" if running else "disabled")
        with contextlib.suppress(Exception):
            self._sync_tab_actions()

    def _recover_idle(self):
        """pending이 0이면 busy/버튼/상태를 idle로 복구 (백오프 중 비우기 등)."""
        if self.pending == 0:
            self.jobs.set_paused(False)  # 멈춘 채 비우면 새 항목이 영원히 안 시작됨
            self.busy = False
            self._current_cancel = None
            self._current_url = None
            self._cancel_next_id = None
            self._last_result_word = ""  # 옛 완료/확인 단어가 제목에 부활하지 않게 (68회차 B)
            self._sync_cancel_btn()
            self._sync_resume_btn()
            if not getattr(self, "_preview_busy", False):
                self.status.config(text="대기 중")

    def _persist_queue(self, debounce=False):
        """대기+in-flight+실패 저장. 성공 여부 반환.

        세대 충돌이면 새 세대를 채택하지 않고 재로드+병합 후 다시 저장한다
        (채택만 하면 다음 저장이 상대 대기열·쿨다운을 지운다, 44회차 재현).
        순서 변경 같은 잦은 클릭은 디바운스로 묶고, 내용 동일하면 건너뛴다."""
        if debounce:
            self._persist_dirty = True
            if self._persist_after is not None:
                self.after_cancel(self._persist_after)
            self._persist_after = self.after(300, lambda: self._persist_queue())
            return True
        if self._persist_after is not None:
            self.after_cancel(self._persist_after); self._persist_after = None
        if self._queue_generation == -1:
            # 미래 스키마 파일은 건드리지 않되, 파일이 교체됐으면 회복한다.
            import time as _time
            if _time.monotonic() - getattr(self, "_queue_recheck_at", 0) < 5:
                return False
            self._queue_recheck_at = _time.monotonic()
            _fp, _ff, _fg, _fc = load_queue_state()
            if _fg == -1:
                return False
            if _fg == -2:
                self._queue_generation = -2
                self._persist_dirty = True
                if self._persist_after is None and not self._closed:
                    self._persist_after = self.after(2000, lambda: self._persist_queue())
                return False
            self._queue_generation = _fg + 999999
            self._merge_pause_next = True
        if self._queue_generation == -2:
            # 일시 읽기 오류였다: 다시 읽어 회복됐으면 병합 경로로 보낸다.
            _fp, _ff, _fg, _fc = load_queue_state()
            if _fg == -2:
                self._persist_dirty = True
                if self._persist_after is None and not self._closed:
                    self._persist_after = self.after(2000, lambda: self._persist_queue())
                return False
            if _fg == -1:
                self._queue_generation = -1
                return False
            self._queue_generation = _fg + 999999  # 세대 충돌 병합 경로 강제
            self._merge_pause_next = True  # 복원 항목은 자동 시작하지 않음
        try:
            import hashlib, json as _json
            for _attempt in range(3):
                pending = self.jobs.items_full()
                failed = [{"url": u, "settings": st, "reason": r} for u, st, *r in
                          [(f[0], f[1], f[2] if len(f) > 2 else None) for f in self._failed]]
                snap = _json.dumps([pending, failed, self._cooldown.snapshot()],
                                   sort_keys=True, ensure_ascii=False, default=str)
                digest = hashlib.sha256(snap.encode()).hexdigest()
                if digest == self._persist_hash and not self._persist_dirty:
                    from core import QUEUE_FILE as _qf
                    if _qf.exists():
                        return True
                    # 외부 삭제/격리됐으면 해시가 같아도 다시 쓴다
                _result = save_queue_state(pending, failed,
                                           base_generation=self._queue_generation,
                                           cooldown=self._cooldown.snapshot(), timeout=0.5, cooldown_authoritative=True)
                ok, gen = _result
                if ok:
                    self._queue_generation = gen
                    self._persist_hash = digest
                    _trunc = getattr(_result, "truncated", 0)
                    if _trunc:
                        self._persist_dirty = True  # 종료 시 경고가 뜨게 유지
                        self.status.config(text=f"대기열 저장 상한을 넘어 {_trunc}개는 종료 후 복원되지 않습니다.")
                        self.write(f"대기열 저장 상한을 넘어 {_trunc}개는 종료 후 복원되지 않습니다.")
                    else:
                        self._persist_dirty = False
                    return True
                if gen == self._queue_generation or gen is None:
                    break  # 락 경합 등: 세대 채택 없이 dirty로 남겨 재시도
                # 세대 충돌: 파일 쪽 항목과 병합 (합집합, 쿨다운 max)
                file_pending, file_failed, file_gen, file_cooldown = load_queue_state()
                if file_gen == -1:
                    self._queue_generation = -1
                    return False
                if file_gen == -2:
                    self._queue_generation = -2
                    self._persist_dirty = True
                    if self._persist_after is None and not self._closed:
                        self._persist_after = self.after(2000, lambda: self._persist_queue())
                    return False
                self._cooldown.restore(file_cooldown)
                local_keys = {canonical_url_key(it["url"]) for it in pending}
                _skip_keys = local_keys | set(self._tombstones)  # 합집합을 루프마다 만들면 5000개에서 수 초 동결 (58회차)
                _merged_n = 0
                for it in file_pending:
                    if canonical_url_key(it["url"]) not in _skip_keys:
                        settings = dict(self.settings)
                        if isinstance(it.get("settings"), dict):
                            settings.update({k: v for k, v in it["settings"].items()
                                             if k not in ("proxy", "cookie_file")})
                        self.jobs.put(it["url"], settings, threading.Event())
                        self.pending += 1; self._session_total += 1; _merged_n += 1
                if _merged_n:
                    self.write(f"다른 창에서 넣은 대기 항목 {_merged_n}개를 합쳤습니다.")
                failed_keys = {canonical_url_key(f[0]) for f in self._failed}
                _skip_failed = failed_keys | _skip_keys
                for it in file_failed:
                    if canonical_url_key(it["url"]) not in _skip_failed:
                        self._failed.append((it["url"], it.get("settings"), it.get("reason")))
                if len(self._failed) > 100 and not getattr(self, "_failed_cap_noted", False):
                    self._failed_cap_noted = True
                    self.write("실패 목록은 최근 100개만 보관돼 오래된 실패부터 지워집니다.")
                del self._failed[:-100]
                if _merged_n and getattr(self, "_merge_pause_next", False):
                    self.jobs.set_paused(True)  # 복원 항목 자동 실행 방지
                    self._sync_resume_btn()
                    self.status.config(text=f"지난 대기열 {_merged_n}개를 불러왔습니다 (멈춰 있음)")
                self._merge_pause_next = False
                if self.pending > 5000:
                    self.write(f"대기열이 저장 상한(5000개)을 넘어 {self.pending - 5000}개는 종료 후 복원되지 않습니다.")
                self._queue_generation = file_gen
                self._persist_hash = None
            self._persist_dirty = True
            log("대기열 저장 실패: 락 경합/다른 프로그램 변경으로 건너뜀", level="WARN")
            self.status.config(text="대기열 저장에 실패했습니다. 잠시 뒤 자동으로 다시 시도합니다.")
            if self._persist_after is None and not self._closed:
                self._persist_after = self.after(2000, lambda: self._persist_queue())
            return False
        except Exception as e:
            self._persist_dirty = True
            log(f"대기열 저장 실패: {e}")
            return False

    def _status_note(self, text):
        """정보 확인 중이면 그 사실을 상태줄에 병기해 덮지 않는다 (70회차 B)."""
        if getattr(self, "_preview_busy", False) and "정보" not in text:
            text += " (영상 정보 확인 계속 중)"
        self.status.config(text=text)

    def _restore_queue(self):
        """지난 실행의 대기열/실패/쿨다운 복원. 자동 시작하지 않고 멈춰 둔다."""
        try:
            pending, failed, generation, cooldown = load_queue_state()
        except Exception:
            pending, failed, generation, cooldown = [], [], None, {}
        self._queue_generation = generation
        self._cooldown.restore(cooldown)
        if generation in (-2, -1):
            if not getattr(self, "_restore_retry_logged", False):
                self._restore_retry_logged = True
                self.write("대기열 파일을 지금 읽을 수 없어 복원을 잠시 뒤 다시 시도합니다.")
            if not self._closed:
                self.after(5000 if generation == -1 else 2000, self._retry_restore)
            return
        self._restore_retry_logged = False
        if not pending and not failed:
            return
        def fill(settings):
            merged = dict(self.settings)  # 프록시/쿠키 파일은 현재 설정에서
            if isinstance(settings, dict):
                merged.update({k: v for k, v in settings.items()
                               if k not in ("proxy", "cookie_file")})
            return merged
        pending_keys = {canonical_url_key(it["url"]) for it in pending}
        self._failed = [(it["url"], fill(it.get("settings")), it.get("reason")) for it in failed
                        if canonical_url_key(it["url"]) not in pending_keys][-100:]
        for it in pending:
            self.jobs.put(it["url"], fill(it.get("settings")), threading.Event())
            self.pending += 1; self._session_total += 1
        if pending:
            self.jobs.set_paused(True)
            self._sync_cancel_btn()  # 멈춘 복원 대기열은 취소할 현재 항목이 없음
            self._status_note(f"지난 대기열 {len(pending)}개를 불러왔습니다 (멈춰 있음)")
            self.write(f"지난번에 못 받은 {len(pending)}개를 대기열에 불러왔습니다. "
                       "[대기열 다시 시작]을 누르면 이어받습니다. 복원 항목은 저장 당시 화질·파일 종류·저장 폴더로 받습니다.")
        for _f in self._failed:
            self._recent_add(_f[0], _f[1], "failed", str(_f[2] or "지난 실행에서 실패"))
        if self._failed:
            self.write(f"실패했던 {len(self._failed)}개도 불러왔습니다. [대기열 보기]에서 '실패한 것만 다시'를 누르세요.")
            if not pending:
                self.status.config(text=f"실패했던 {len(self._failed)}개가 있습니다 ([대기열 보기]에서 다시 받기)")
        self._sync_resume_btn()

    def _retry_restore(self):
        if self._closed or self._queue_generation not in (-2, -1) or self.pending:
            return  # 이미 항목을 넣었으면 persist 병합 경로가 파일 항목을 합친다
        self._restore_queue()

    def clear_queue(self):
        waiting = len(self.jobs)
        _preview_note = (" 영상 정보를 확인하는 중입니다. 비워도 정보 확인은 계속됩니다."
                         if getattr(self, "_preview_busy", False) else "")
        if waiting and not messagebox.askyesno(
                "대기열 비우기", f"기다리는 영상 {waiting}개를 모두 지울까요? 받는 중인 영상은 그대로 받습니다.{_preview_note}",
                default="no"):
            return
        self._add_tombstones(canonical_url_key(u) for u in self.jobs.urls())
        n = self.jobs.clear()
        self._session_total = max(self._session_done, self._session_total - n)
        self._cancel_next_id = None  # 비운 뒤 새로 넣은 항목이 옛 취소에 걸리지 않게
        if self._backoff_waiting:
            self._skip_backoff.set()  # 쉬는 중이면 바로 깨움
        else:
            self._skip_backoff.clear()  # 낡은 건너뛰기가 다음 쿨다운을 건너뛰지 않게
        self.pending = max(0, self.pending - n)
        self.write(f"대기열 {n}개를 비웠습니다. (받는 중인 영상은 취소 버튼으로)" if n else "비울 대기열이 없습니다.")
        if self.pending == 0:
            self._recover_idle()
        else:
            self._sync_cancel_btn(); self._sync_resume_btn()  # 제목 개수 stale 방지 (68회차 B)
        # 비우기 결과를 상태줄에도 남긴다: 멈춤/받는 중 상태와 헷갈리지 않게 (69회차 B)
        if n:
            _msg = f"기다리는 영상 {n}개를 비웠습니다."
            if self.pending:
                _msg += " 받는 중인 영상은 그대로 받습니다."
                if self.jobs.is_paused():
                    _msg += " (대기열은 멈춰 있음)"
            self._status_note(_msg)
        elif self.pending:
            self.status.config(text="비울 대기 항목이 없습니다. 받는 중인 영상은 취소 버튼으로 멈추세요."
                               + (" (대기열은 멈춰 있음)" if self.jobs.is_paused() else ""))
        else:
            self.status.config(text="비울 대기열이 없습니다.")
        _qw = getattr(self, "_queue_win", None)
        if _qw is not None and _qw.winfo_exists() and getattr(_qw, "_feedback", None) is not None:
            _qw._feedback.config(text=self.status.cget("text"))
        self._persist_queue()

    def _queue_window(self):
        """대기 중 항목 순서 변경/개별 삭제 창."""
        if getattr(self, "_queue_win", None) is not None and self._queue_win.winfo_exists():
            self._queue_win.lift()
            _b = getattr(self._queue_win, "_box", None)
            (_b or self._queue_win).focus_set(); return
        win = tk.Toplevel(self); self._queue_win = win
        win.title("대기열"); self._fit(win, 560, 500)
        win.configure(bg=BG); win.transient(self)
        tk.Label(win, text="기다리는 영상입니다. 받는 중인 영상은 여기 없습니다.", bg=BG, fg=MUTED,
                 font=(FONT, self.fs)).pack(anchor="w", padx=12, pady=(10, 4))
        brow2 = tk.Frame(win, bg=BG); brow2.pack(side="bottom", pady=(0, 12))
        brow = tk.Frame(win, bg=BG); brow.pack(side="bottom", pady=(6, 0))
        feedback = tk.Label(win, text="", bg=BG, fg=MUTED, font=(FONT, self.fs), anchor="w", wraplength=520)
        win.bind("<Configure>", lambda e, _w=win, _l=feedback: _l.config(wraplength=max(200, _w.winfo_width() - 24)), add="+")
        feedback.pack(side="bottom", fill="x", padx=12, pady=(4, 0))
        win._feedback = feedback
        box = tk.Listbox(win, bg=CARD, fg=FG, relief="flat", font=(FONT, self.fs),
                         selectbackground=ACCENT, selectforeground="white", activestyle="dotbox",
                         exportselection=False,
                         highlightthickness=2, highlightcolor=FOCUS, highlightbackground=BG)
        win._box = box
        if getattr(self, "_context_menu_for", None):
            self._context_menu_for(box, [("주소 복사", lambda: self._copy_text(state["items"][box.curselection()[0]]["url"] if box.curselection() and box.curselection()[0] < len(state["items"]) else ""),
                lambda: bool(box.curselection()))])
        xscroll = ttk.Scrollbar(win, orient="horizontal", command=box.xview)
        yscroll = ttk.Scrollbar(win, orient="vertical", command=box.yview)
        box.config(xscrollcommand=xscroll.set, yscrollcommand=yscroll.set)
        yscroll.pack(side="right", fill="y", padx=(0, 12), pady=(0, 2))
        box.pack(fill="both", expand=True, padx=(12, 0), pady=(0, 2))
        xscroll.pack(side="bottom", fill="x", padx=12, pady=(0, 4))
        state = {"items": []}
        def selected_id():
            sel = box.curselection()
            return state["items"][sel[0]]["id"] if sel and sel[0] < len(state["items"]) else None
        def render(keep_id=None, keep_index=None):
            if not win.winfo_exists():
                return
            items = self.jobs.snapshot()
            # 5000개 대기열에서 1.5초마다 전 행을 다시 그리면 0.3초씩 화면이
            # 멈춘다(58회차 측정). 변경이 없으면 목록은 건드리지 않는다.
            sig = tuple(it["id"] for it in items)
            unchanged = sig == state.get("sig")
            state["items"] = items
            state["sig"] = sig
            yview = box.yview()
            if not unchanged:
                box.delete(0, "end")
                if not items:
                    box.insert("end", "기다리는 영상이 없습니다.")
                else:
                    # 일괄 삽입이 행별 삽입보다 약 10배 빠르다 (5000행 0.31→0.03초)
                    def _row(i, it):
                        _sum = " · ".join(str(x) for x in (
                            "소리만" if it.get("audio_only") else it.get("quality"),
                            it.get("format"),
                            Path(str(it["out_dir"])).name if it.get("out_dir") else None) if x)
                        return f"{i}. {redact_url(it['url'])}" + (f"  [{_sum}]" if _sum else "")
                    box.insert("end", *(_row(i, it) for i, it in enumerate(items, 1)))
            _selected = None
            if keep_id is not None:
                for i, it in enumerate(items):
                    if it["id"] == keep_id:
                        _selected = i; break
            elif keep_index is not None and items:
                _selected = max(0, min(keep_index, len(items) - 1))
            elif items and not box.curselection():
                _selected = 0  # 키보드 첫 ↓가 2번으로 가지 않게
            if _selected is not None:
                box.selection_clear(0, "end")
                box.selection_set(_selected); box.activate(_selected); box.see(_selected)
            elif yview and yview[0] > 0:
                box.yview_moveto(yview[0])  # 주기 새로고침이 스크롤을 맨 위로 튀기지 않게
            if getattr(win, "_pause_btn", None) is not None:
                win._pause_btn.config(text="대기열 다시 시작" if self.jobs.is_paused() else "대기열 멈추기")
            failed_n = len(self._failed)
            _fsig = tuple((str(f[0]), str(f[2] if len(f) > 2 else "")) for f in self._failed[-3:])
            if getattr(win, "_feedback_failed_n", None) != failed_n or getattr(win, "_feedback_sig", None) != _fsig:
                win._feedback_failed_n = failed_n; win._feedback_sig = _fsig
                if failed_n:
                    reasons = "; ".join(
                        f"{redact_url(f[0])[:60]} — {str(f[2] or '이유 없음')[:60]}"
                        for f in self._failed[-3:])
                    feedback.config(text=f"실패 {failed_n}개: {reasons}  [실패한 것만 다시]로 다시 넣을 수 있습니다.")
                else:
                    feedback.config(text="")
        def act(fn, removed=False, kind="move"):
            _sel = box.curselection()
            _sel_index = _sel[0] if _sel else None
            jid = selected_id()
            if jid is None:
                feedback.config(text="기다리는 영상이 없습니다." if not state["items"] else "대기열에서 항목을 먼저 고르세요."); return
            _del_url = next((it["url"] for it in state["items"] if it["id"] == jid), "")
            # 실패 사유를 미리 가른다: 끝이라 못 옮김 vs 이미 시작/삭제됨 (69회차 B)
            _live_ids = [it["id"] for it in self.jobs.snapshot()]
            if jid not in _live_ids:
                feedback.config(text="이미 받기 시작했거나 삭제된 항목입니다."); render(); return
            _pos = _live_ids.index(jid)
            if kind in ("front", "up") and _pos == 0:
                feedback.config(text="이미 맨 앞입니다."); return
            if kind == "down" and _pos == len(_live_ids) - 1:
                feedback.config(text="이미 맨 뒤입니다."); return
            if removed and not messagebox.askyesno(
                    "삭제", f"고른 영상을 대기열에서 지울까요?\n{redact_url(_del_url)[:80]}"
                    + ("\n영상 정보를 확인하는 중입니다. 지워도 정보 확인은 계속됩니다."
                       if getattr(self, "_preview_busy", False) else ""),
                    default="no", parent=win):
                return
            _removed_url = next((it["url"] for it in self.jobs.snapshot() if it["id"] == jid), None)
            if fn(jid):
                if removed and _removed_url:
                    self._add_tombstones([canonical_url_key(_removed_url)])
                if not removed:
                    self._persist_queue(debounce=True)  # 순서 변경도 크래시 복원에 반영 (클릭 연타는 묶음)
                if removed:
                    self.pending = max(0, self.pending - 1)
                    self._session_total = max(self._session_done, self._session_total - 1)
                    if not self.pending and (not self.busy or self._backoff_waiting):
                        self._recover_idle()
                    else:
                        self._sync_cancel_btn(); self._sync_resume_btn()
                    self._persist_queue()
                render(keep_id=None if removed else jid,
                       keep_index=_sel_index if removed else None)
                # 성공 피드백으로 옛 오류 문구를 교체한다 (render 뒤에 써야 덮이지 않음, 69회차 B)
                _done_msg = {"front": "맨 앞으로 옮겼습니다.", "up": "위로 옮겼습니다.",
                             "down": "아래로 옮겼습니다."}.get(kind)
                if removed:
                    _done_msg = f"삭제했습니다. 기다리는 영상 {len(self.jobs)}개 남음" \
                        + (" (대기열은 멈춰 있음)" if self.jobs.is_paused() and self.pending else "") + "."
                    self.status.config(text=_done_msg)
                if _done_msg:
                    if self._failed:
                        _done_msg += f" 실패 {len(self._failed)}개는 [실패한 것만 다시]로 다시 넣을 수 있습니다."
                    feedback.config(text=_done_msg)
            else:
                feedback.config(text="이미 받기 시작했거나 삭제된 항목입니다.")
                render()
        _qb = [self._btn(brow, t, c) for t, c in (
            ("맨 앞으로", lambda: act(self.jobs.move_to_front, kind="front")),
            ("위로", lambda: act(lambda j: self.jobs.move(j, -1), kind="up")),
            ("아래로", lambda: act(lambda j: self.jobs.move(j, 1), kind="down")),
            ("삭제", lambda: act(self.jobs.remove, removed=True, kind="remove")),
            ("닫기", lambda: (win.destroy(), self.url.focus_set())))]
        for _b in _qb:
            _b.pack(side="left", padx=3)
        pause_btn = self._btn(brow2, "대기열 다시 시작" if self.jobs.is_paused() else "대기열 멈추기",
                              lambda: self._toggle_pause(pause_btn))
        pause_btn.pack(side="left", padx=3); win._pause_btn = pause_btn
        _retry_btn = self._btn(brow2, "실패한 것만 다시", lambda: self._retry_failed(render))
        _retry_btn.pack(side="left", padx=3)
        def _clear_failed():
            if not self._failed:
                feedback.config(text="지울 실패 목록이 없습니다."); return
            if messagebox.askyesno("실패 목록 비우기", f"실패했던 {len(self._failed)}개를 목록에서 지울까요?", default="no", parent=win):
                self._failed = []; win._feedback_failed_n = None
                self._failed_cap_noted = False  # 다시 상한에 닿으면 다시 고지
                self._persist_queue(); render()
                feedback.config(text="실패 목록을 비웠습니다.")
        _clearf_btn = self._btn(brow2, "실패 목록 비우기", _clear_failed)
        _clearf_btn.pack(side="left", padx=3)
        self._tab_order([box] + _qb + [pause_btn, _retry_btn, _clearf_btn])
        win.bind("<Escape>", lambda e: (win.destroy(), self.url.focus_set(), "break")[2])
        box.bind("<Delete>", lambda e: act(self.jobs.remove, removed=True, kind="remove"))
        def refresh():
            if win.winfo_exists():
                keep = selected_id()
                render(keep_id=keep)
                win.after(1500, refresh)
        self._polish(win, "대기열 순서 편집")
        render(); win.after(1500, refresh)
        box.focus_set()

    def _toggle_pause(self, pause_btn):
        if getattr(self, "_preview_busy", False) and self.jobs.is_paused():
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 다시 시작하세요.")
            _qw = getattr(self, "_queue_win", None)
            if _qw is not None and _qw.winfo_exists() and getattr(_qw, "_feedback", None) is not None:
                _qw._feedback.config(text="영상 정보를 확인하는 중입니다. 끝나면 다시 시작하세요.")
            return
        if not self.jobs.is_paused() and not self.pending and getattr(self, "_worker_current", None) is None:
            self.status.config(text="대기열이 비어 있어 멈출 항목이 없습니다.")
            _qw = getattr(self, "_queue_win", None)
            if _qw is not None and _qw.winfo_exists() and getattr(_qw, "_feedback", None) is not None:
                _qw._feedback.config(text="대기열이 비어 있어 멈출 항목이 없습니다.")
            return
        if self.jobs.is_paused():  # 다시 시작: 설정 재확인 후 프록시/쿠키 파일 갱신
            _fresh, _state = load_settings_with_status()
            if _state == "transient":
                messagebox.showwarning("설정 읽기 실패",
                    "설정 파일을 지금 읽을 수 없어 대기열을 시작하지 않았습니다.\n"
                    "프록시 설정을 확인하지 못한 채 직접 접속하는 것을 막기 위해서입니다. 잠시 뒤 다시 눌러 주세요.")
                return
            settings = self.collect_settings()
            self.jobs.refresh_sensitive(settings.get("proxy", ""), settings.get("cookie_file", ""))
        paused = not self.jobs.is_paused()
        self.jobs.set_paused(paused)
        self._sync_cancel_btn()
        if pause_btn is not getattr(self, "resume_btn", None):
            pause_btn.config(text="대기열 다시 시작" if paused else "대기열 멈추기")
        _qw = getattr(self, "_queue_win", None)
        if _qw is not None and _qw.winfo_exists() and getattr(_qw, "_pause_btn", None) is not None:
            _qw._pause_btn.config(text="대기열 다시 시작" if paused else "대기열 멈추기")
        self._sync_resume_btn()
        self._status_note(("대기열을 멈췄습니다. 받는 중인 영상은 끝까지 받습니다." if self._worker_current else "대기열을 멈췄습니다.") if paused else "대기열을 다시 시작합니다.")
        _qw2 = getattr(self, "_queue_win", None)
        if _qw2 is not None and _qw2.winfo_exists() and getattr(_qw2, "_feedback", None) is not None:
            _qw2._feedback.config(text=self.status.cget("text"))
        self.write("대기열 멈춤 (받는 중인 영상은 끝까지 받습니다)" if paused else "대기열 다시 시작")

    def _retry_failed(self, render):
        win = getattr(self, "_queue_win", None)
        def note(msg):
            self.status.config(text=msg)
            if win is not None and win.winfo_exists() and getattr(win, "_feedback", None) is not None:
                win._feedback.config(text=msg)
                win._feedback_failed_n = len(self._failed)
        if getattr(self, "_preview_busy", False):
            note("영상 정보를 확인하는 중입니다. 끝나면 다시 시도하세요."); return
        if not self._failed:
            note("다시 받을 실패 항목이 없습니다."); return
        if self._settings_transient_guard():
            return
        existing = {canonical_url_key(u) for u in self.jobs.urls()}
        if self._current_url:
            existing.add(canonical_url_key(self._current_url))
        keep, ready, seen = [], [], set()
        for item in self._failed:
            url = item[0]; key = canonical_url_key(url)
            if key in seen:
                continue  # 같은 주소 실패가 여러 개면 하나로 합침 (연속 중복 다운로드 방지)
            seen.add(key)
            if key in existing:
                keep.append(item)  # 이미 받거나 기다리는 항목은 실패 목록에 남김 (유실 방지)
            else:
                ready.append(item)
        settings = self.collect_settings()  # 예외가 나도 실패 항목이 소실되지 않게 먼저 수집
        self._failed = keep
        if not ready:
            note("이미 받거나 기다리는 항목뿐이라 실패 목록에 그대로 뒀습니다."); render(); return
        room = max(0, 1000 - self.pending)
        if room == 0:
            self._failed = ready + self._failed
            note("대기열 상한 때문에 실패 목록에 그대로 뒀습니다."); render(); return
        if len(ready) > room:
            self._failed = ready[room:] + self._failed
            ready = ready[:room]
            self.write(f"대기열 상한 때문에 {len(self._failed)}개는 실패 목록에 남겼습니다.")
        if not self.pending:
            self._session_total = 0; self._session_done = 0
        for url, _old, *_ in ready:
            self.jobs.put(url, settings, threading.Event())
            self.pending += 1; self._session_total += 1
        self._sync_cancel_btn()
        self.write(f"실패/취소했던 {len(ready)}개를 현재 설정으로 대기열에 다시 넣었습니다.")
        _retry_msg = (f"대기열 {self.pending}개 (멈춰 있음 - 대기열 보기에서 다시 시작)"
                      if self.jobs.is_paused() else f"대기열 {self.pending}개") \
            + self._cooldown_note([u for u, _old, *_ in ready])
        note(_retry_msg)
        self._persist_queue()
        render()
        note(_retry_msg)  # render가 덮지 않게 마지막에 (62회차)

    def _add_tombstones(self, keys):
        for k in keys:
            self._tombstones[k] = True
        while len(self._tombstones) > 20000:  # 세션 무한 누적 방지 (오래된 것부터)
            self._tombstones.pop(next(iter(self._tombstones)))

    def _history(self):
        if getattr(self, "_history_win", None) is not None and self._history_win.winfo_exists():
            # 다시 눌러도 창을 새로 만들지 않고 앞으로 가져온다: 선택/스크롤 유지 (69회차 B).
            # 내용은 render가 새로 읽으므로 낡은 스냅샷 문제도 없다.
            win = self._history_win
            win.lift()
            if getattr(win, "_render", None):
                win._render()
            _q = getattr(win, "_q", None)
            if _q is not None and _q.winfo_exists():
                _q.focus_set(); _q.select_range(0, "end")  # 바로 새 검색어로 교체 가능
            return
        win = tk.Toplevel(self); self._history_win = win
        win.title("다운로드 기록"); self._fit(win, 560, 500)
        win.configure(bg=BG); win.transient(self)
        _hlbl = tk.Label(win, text="제목·주소·날짜로 검색 · 두 번 누르면 주소 칸에 채워집니다 (토큰 주소는 가려져 재사용 불가)", bg=BG, fg=MUTED, font=(FONT, self.fs), wraplength=520, justify="left")
        _hlbl.pack(anchor="w", padx=12, pady=(10, 0))
        row = tk.Frame(win, bg=BG); row.pack(fill="x", padx=12, pady=(2, 10))
        q = tk.Entry(row, font=(FONT, self.fs), bg=CARD, fg=FG, insertbackground=FG, relief="flat",
                     highlightthickness=2, highlightcolor=FOCUS, highlightbackground=BG)
        q.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8)); q.focus_set()
        if getattr(self, "_history_query", ""):
            q.insert(0, self._history_query)  # 다시 열어도 검색어 유지 (55회차)
            # 창 매핑 뒤 포커스 이벤트가 선택을 지우지 않게 idle에 전체선택 (69회차 B)
            win.after_idle(lambda: q.winfo_exists() and q.select_range(0, "end"))
        win._q = q
        brow = tk.Frame(win, bg=BG); brow.pack(side="bottom", pady=(6, 12))
        def _del_history(all_):
            kw = None if all_ else (q.get().strip() or None)
            _matches = search_history(kw or "")
            if not _matches:
                hfeedback.config(text="지울 기록이 없습니다."); return
            msg = f"기록 {len(_matches)}개를 전부 지울까요?" if kw is None else f"'{kw}' 검색과 일치하는 기록 {len(_matches)}개를 지울까요?"
            if not messagebox.askyesno("기록 삭제", msg, parent=win, default="no"):
                return
            n = delete_history(kw)
            if n is None:
                hfeedback.config(text="기록 삭제 실패: 다른 프로그램이 기록을 쓰고 있습니다.")
            else:
                render(); hfeedback.config(text=f"기록 {n}개를 지웠습니다.")
        _hb = [self._btn(brow, t, c) for t, c in (
            ("검색 결과 삭제", lambda: _del_history(False)),
            ("전체 삭제", lambda: _del_history(True)),
            ("닫기", lambda: (win.destroy(), self.url.focus_set())))]
        for _b in _hb:
            _b.pack(side="left", padx=4)
        hfeedback = tk.Label(win, text="", bg=BG, fg=MUTED, font=(FONT, self.fs), anchor="w", wraplength=520, justify="left")
        win.bind("<Configure>", lambda e, _w=win: [l.config(wraplength=max(200, _w.winfo_width() - 24)) for l in (_hlbl, hfeedback)], add="+")
        hfeedback.pack(side="bottom", fill="x", padx=12, pady=(0, 0))
        box = tk.Listbox(win, bg=CARD, fg=FG, relief="flat", font=(FONT, self.fs),
                         selectbackground=ACCENT, selectforeground="white", activestyle="dotbox",
                         exportselection=False,  # 검색 칸 전체선택이 목록 선택을 지우지 않게 (69회차 B)
                         highlightthickness=2, highlightcolor=FOCUS, highlightbackground=BG)
        if getattr(self, "_context_menu_for", None):
            self._context_menu_for(box, [("주소 복사", lambda: self._copy_text(str(self._history_items[box.curselection()[0]].get("url", "")) if box.curselection() and box.curselection()[0] < len(self._history_items) else ""),
                lambda: bool(box.curselection()))])
        yscroll = ttk.Scrollbar(win, orient="vertical", command=box.yview)
        xscroll = ttk.Scrollbar(win, orient="horizontal", command=box.xview)
        box.config(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        yscroll.pack(side="right", fill="y", padx=(0, 12), pady=(0, 6))
        box.pack(fill="both", expand=True, padx=(12, 0), pady=(0, 2))
        xscroll.pack(side="bottom", fill="x", padx=12, pady=(0, 6))
        self._tab_order([q, box] + _hb)  # 검색→목록→삭제 버튼 순 (삭제 선행 방지)
        self._history_items = []
        _hist_state = {"query": None, "sig": None}
        def render(*_):
            self._history_query = q.get()
            # 선택/스크롤 유지: 방향키만 눌러도 선택이 처음으로 돌아가던 것 방지
            _sel = box.curselection()
            _sel_key = None
            if _sel and _sel[0] < len(self._history_items):
                _it = self._history_items[_sel[0]]
                _sel_key = (_it.get("time"), _it.get("url"), _it.get("title"))
            _yview = box.yview()[0] if box.size() else 0.0
            all_items = search_history(q.get())
            items = all_items[:100]
            _hist_state["sig"] = (len(all_items),
                                  (all_items[0].get("time"), all_items[0].get("url")) if all_items else None)
            _cap_note = ""
            if not q.get():
                if len(all_items) >= 200:
                    _cap_note = " 기록은 최근 200개만 보관돼 오래된 기록부터 지워집니다."
                    self._history_cap_noted = True
                else:
                    self._history_cap_noted = False
            hfeedback.config(text=(f"기록이 많아 최근 100개만 표시합니다 (전체 {len(all_items)}개). 검색어를 넣어 좁히세요."
                                   if len(all_items) > 100 else "") + _cap_note)
            self._history_items = items
            box.delete(0, "end")
            if not items:
                box.insert("end", "기록이 없습니다." if not q.get() else "검색 결과가 없습니다.")
            from urllib.parse import urlparse as _up
            def _where(i):
                _p = _up(str(i.get("url", "")))
                _loc = (_p.hostname or "") + (_p.path[:40] if _p.path not in ("", "/") else "")
                return _loc
            box.insert("end", *(
                f"{'✓' if i.get('ok') else '✗'} {str(i.get('time',''))[:16].replace('T',' ')}  "
                f"{i.get('title','')}  [{_where(i)}]"
                f"{' (주소 가려짐)' if '***' in str(i.get('url','')) else ''}" for i in items))
            if items:
                _idx = next((n for n, i in enumerate(items)
                             if (i.get("time"), i.get("url"), i.get("title")) == _sel_key), 0)
                box.selection_set(_idx); box.activate(_idx)
                box.yview_moveto(_yview)
        def pick(_=None):
            if getattr(self, "_preview_busy", False):
                hfeedback.config(text="영상 정보를 확인하는 중입니다. 끝나면 주소를 가져오세요.")
                return
            sel = box.curselection()
            if not sel or sel[0] >= len(self._history_items):
                hfeedback.config(text="가져올 기록이 없습니다." if not self._history_items else "기록을 먼저 고르세요.")
                return
            url = self._history_items[sel[0]].get("url", "")
            if "***" in url:
                hfeedback.config(text="토큰이 가려진 주소라 재사용할 수 없습니다. 원래 주소를 다시 복사해 주세요.")
                return
            if url:
                _had_input = bool(self.url.get().strip()) and self.url.get().strip() != self.auto_filled
                self._set_url(url)
                self.status.config(text="기존 입력을 기록 주소로 바꿨습니다. 다운로드를 누르세요." if _had_input
                                   else "기록에서 주소를 가져왔습니다. 다운로드를 누르세요.")
                win.destroy(); self.url.focus_set()
        box.bind("<Double-Button-1>", pick)
        box.bind("<Return>", pick)
        q.bind("<Down>", lambda e: (box.focus_set(), "break")[1])
        q.bind("<Return>", lambda e: (box.focus_set(), "break")[1])  # 검색 Enter가 주소를 교체하지 않게 (67회차 B)
        win.bind("<Escape>", lambda e: (win.destroy(), self.url.focus_set(), "break")[2])  # 전역 Esc(취소)로 전파 방지+포커스 복귀
        win.protocol("WM_DELETE_WINDOW", lambda: (win.destroy(), self.url.focus_set()))
        self._polish(win, "다운로드 기록")
        def _on_key(_e=None):
            if q.get() != _hist_state["query"]:
                _hist_state["query"] = q.get(); render()
        q.bind("<KeyRelease>", _on_key)
        if getattr(self, "_entry_menu_for", None):
            self._entry_menu_for(q, on_change=lambda: (_hist_state.update(query=q.get()), render()))
        win._render = render; win._box = box
        _hist_state["query"] = q.get(); render()
        def _refresh():
            if not win.winfo_exists():
                return
            _items = search_history(q.get())
            _sig = (len(_items),
                    (_items[0].get("time"), _items[0].get("url")) if _items else None)
            if _sig != _hist_state["sig"]:
                render()  # 열린 동안 새 기록이 보여야 한다 (66회차 B)
            win.after(1500, _refresh)
        win.after(1500, _refresh)

    def _advanced(self):
        if getattr(self, "_preview_busy", False):
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 설정을 여세요."); return
        if getattr(self, "_adv_win", None) is not None and self._adv_win.winfo_exists():
            self._adv_win.lift(); self._adv_win.focus_set(); return
        self.collect_settings()  # 외부 변경(프록시 등) stale 값으로 되돌리지 않게 동기화
        win = tk.Toplevel(self); self._adv_win = win; win.title("설정"); self._fit(win, 560, 720, min_h=520)
        win.configure(bg=CARD); win.transient(self); win.grab_set()
        brow = tk.Frame(win, bg=CARD); brow.pack(side="bottom", pady=16)
        _adv_feedback = tk.Label(win, text="", bg=CARD, fg=MUTED, font=(FONT, self.fs),
                                 anchor="w", wraplength=440, justify="left")
        _adv_feedback.pack(side="bottom", fill="x", padx=16)  # Enter/오류 피드백 (69회차 B)
        _adv_feedback.bind("<Configure>", lambda e: _adv_feedback.config(
            wraplength=max(200, e.width - 4)))  # 최소 창에서 오른쪽 잘림 방지 (70회차 B)
        self._adv_feedback = _adv_feedback
        # 작은 화면/큰 글씨에서 체크박스가 창 밖으로 사라지지 않게 스크롤 (55회차)
        _canvas = tk.Canvas(win, bg=CARD, highlightthickness=0)
        _vscroll = ttk.Scrollbar(win, orient="vertical", command=_canvas.yview, style="Card.Vertical.TScrollbar")
        _canvas.configure(yscrollcommand=_vscroll.set)
        _vscroll.pack(side="right", fill="y"); _canvas.pack(side="left", fill="both", expand=True)
        _content = tk.Frame(_canvas, bg=CARD)
        _win_id = _canvas.create_window((0, 0), window=_content, anchor="nw")
        def _sync_adv(_e=None):
            _canvas.configure(scrollregion=_canvas.bbox("all"))
            w = _canvas.winfo_width()
            if w > 1:  # 매핑 전 너비 1을 고정하면 내용이 영원히 1px (58회차 재현)
                _canvas.itemconfigure(_win_id, width=w)
        _content.bind("<Configure>", _sync_adv)
        _canvas.bind("<Configure>", _sync_adv)
        win.bind("<MouseWheel>", lambda e: _canvas.yview_scroll(int(-e.delta / 120) or (1 if e.delta < 0 else -1), "units"))
        win.bind("<Button-4>", lambda e: _canvas.yview_scroll(-3, "units"))
        win.bind("<Button-5>", lambda e: _canvas.yview_scroll(3, "units"))
        _canvas.configure(yscrollincrement=24)
        win = _content  # 아래 위젯들은 스크롤 영역에 배치 (버튼 행은 바깥 고정)
        tk.Label(win, text="설정", bg=CARD, fg=FG, font=self._f(5, "bold"), anchor="w").pack(fill="x", padx=20, pady=(16, 0))
        _summary = tk.Label(win, text="", bg=CARD, fg=MUTED, font=self._f(-1), anchor="w")
        _summary.pack(anchor="w", padx=20, pady=(2, 0))
        def _section(title):
            # 묶음 제목 + 가는 구분선 (시판 프로그램 설정 화면처럼 무엇이 어디 있는지 한눈에)
            fr = tk.Frame(win, bg=CARD); fr.pack(fill="x", padx=20, pady=(20, 2))
            tk.Label(fr, text=title, bg=CARD, fg=ACCENT_TEXT, font=self._f(0, "semi"), anchor="w").pack(side="left")
            tk.Frame(fr, bg=BORDER, height=1).pack(side="left", fill="x", expand=True, padx=(10, 0), pady=(2, 0))
            return fr
        _sections = {"speed_limit_kbps": "받기", "proxy": "프록시·로그인", "update_manifest_url": "업데이트"}
        # 화면: 테마와 포인트 색 (저장하면 창을 닫지 않고 바로 다시 그림)
        _section("화면")
        _th_row = tk.Frame(win, bg=CARD); _th_row.pack(fill="x", padx=20, pady=(10, 0))
        tk.Label(_th_row, text="테마", bg=CARD, fg=FG, font=self._f(), width=8, anchor="w").pack(side="left")
        theme_dd = Dropdown(_th_row, list(THEME_NAMES), labels=THEME_NAMES, font=self._f(), bg=SURFACE, fg=FG,
                            highlightbackground=CARD, menu_font=self._f(), pady=6)
        theme_dd.set(self.settings.get("theme", "light")); theme_dd.pack(side="left")
        _ac_row = tk.Frame(win, bg=CARD); _ac_row.pack(fill="x", padx=20, pady=(10, 0))
        tk.Label(_ac_row, text="포인트 색", bg=CARD, fg=FG, font=self._f(), width=8, anchor="w").pack(side="left")
        accent_var = tk.StringVar(master=win, value=self.settings.get("accent", "blue"))
        _chips = {}
        def _draw_chips(*_):
            for _k, _c in _chips.items():
                _c.delete("all")
                _sel = accent_var.get() == _k
                if _sel or _c is getattr(self, "_chip_focus", None):
                    _c.create_oval(1, 1, 31, 31, outline=ACCENTS[_k][1] if _sel else FOCUS, width=2)
                _c.create_oval(6, 6, 26, 26, fill=ACCENTS[_k][1], outline="")
                if _sel:
                    _c.create_line(11, 16, 15, 20, 22, 12, fill="#ffffff", width=2, capstyle="round", joinstyle="round")
        for _k, (_name, _col) in ACCENTS.items():
            _c = tk.Canvas(_ac_row, width=32, height=32, bg=CARD, highlightthickness=0, bd=0, cursor="hand2", takefocus=1)
            _c.pack(side="left", padx=(0, 6))
            _c.bind("<Button-1>", lambda e, k=_k: accent_var.set(k))
            _c.bind("<space>", lambda e, k=_k: (accent_var.set(k), "break")[1])
            _c.bind("<Return>", lambda e, k=_k: (accent_var.set(k), "break")[1])
            _c.bind("<FocusIn>", lambda e, c=_c: (setattr(self, "_chip_focus", c), _draw_chips()))
            _c.bind("<FocusOut>", lambda e: (setattr(self, "_chip_focus", None), _draw_chips()))
            _c._fs = self.fs; Tooltip(_c, _name)
            _chips[_k] = _c
        _ac_name = tk.Label(_ac_row, text="", bg=CARD, fg=MUTED, font=self._f(-1))
        _ac_name.pack(side="left", padx=(4, 0))
        accent_var.trace_add("write", lambda *_: (_draw_chips(), _ac_name.config(text=ACCENTS[accent_var.get()][0])))
        _draw_chips(); _ac_name.config(text=ACCENTS[accent_var.get()][0])
        fields = [
            ("속도 제한 KB/s (0=무제한) - 인터넷을 다른 일에도 쓸 때", "speed_limit_kbps"),
            ("동시 연결 수 (0=자동, 1=끄기, 최대 16) - 클수록 빠르지만 일부 사이트는 막을 수 있습니다", "connections"),
            ("재생목록 최대 개수 (0=100개)", "playlist_limit"),
            ("프록시 주소 (비우면 사용 안 함) - 비밀번호를 넣으면 설정 파일에 그대로 저장됩니다", "proxy"),
            ("쿠키 파일 경로 (비우면 사용 안 함) - 모르면 비워 두세요", "cookie_file"),
            ("앱 업데이트 주소 (https 매니페스트, 비우면 사용 안 함)", "update_manifest_url"),
        ]
        entries = {}
        for label, key in fields:
            if key in _sections:
                _section(_sections[key])
            _name, _, _hint = label.partition(" - ")
            _fl = tk.Label(win, text=_name, bg=CARD, fg=FG, font=self._f(), anchor="w", justify="left")
            _fl.pack(anchor="w", fill="x", padx=20, pady=(10, 0))
            _lbls = [_fl]
            if _hint:
                _hl = tk.Label(win, text=_hint, bg=CARD, fg=MUTED, font=self._f(-1), anchor="w", justify="left")
                _hl.pack(anchor="w", fill="x", padx=20)
                _lbls.append(_hl)
            for _l in _lbls:  # 창 너비에 맞춰 줄바꿈 (가운데 정렬로 양옆이 잘리던 것)
                _l.bind("<Configure>", lambda e, w=_l: w.config(wraplength=max(200, e.width - 4)))
            e = tk.Entry(win, font=self._f(), bg=SURFACE, fg=FG, insertbackground=FG, relief="flat",
                         highlightthickness=1, highlightcolor=FOCUS, highlightbackground=BORDER,
                         show="*" if key == "proxy" else "")
            e.insert(0, str(self.settings.get(key, ""))); e.pack(fill="x", padx=20, pady=(5, 0), ipady=7)
            e.bind("<FocusIn>", lambda ev, w=e: w.select_range(0, "end"))
            def _mouse_edit(ev, w=e):
                def _clear():
                    with contextlib.suppress(Exception):
                        w.selection_clear(); w.icursor(w.index(f"@{ev.x}"))
                w.after_idle(_clear)
            e.bind("<ButtonRelease-1>", _mouse_edit, add="+")
            entries[key] = e
            if key == "cookie_file":
                def _pick_cookie(entry=e):
                    _cur = entry.get().strip().strip('"')
                    _init = str(Path(_cur).parent) if _cur and Path(_cur).parent.exists() else str(Path.home())
                    path = filedialog.askopenfilename(
                        title="쿠키 파일 고르기 (Netscape 형식 cookies.txt)",
                        parent=self._adv_win, initialdir=_init,
                        filetypes=[("쿠키 파일", "*.txt"), ("모든 파일", "*.*")])
                    if path:
                        entry.delete(0, "end"); entry.insert(0, path)
                        _refresh_summary()
                        from core import validate_cookie_file as _vcf
                        _problem = _vcf(path)
                        if _problem:
                            messagebox.showwarning("쿠키 파일 확인", _problem, parent=self._adv_win)
                _pick_row = tk.Frame(win, bg=CARD); _pick_row.pack(fill="x", padx=20, pady=(6, 0))
                self._btn(_pick_row, "쿠키 파일 고르기", _pick_cookie, small=True).pack(side="left")
                self._btn(_pick_row, "비우기", lambda entry=e: (entry.delete(0, "end"), _refresh_summary()), small=True).pack(side="left", padx=(6, 0))
        def _refresh_summary(*_):
            _summary.config(text="프록시: " + ("설정됨" if entries["proxy"].get().strip() else "사용 안 함")
                            + " · 쿠키 파일: " + ("설정됨" if entries["cookie_file"].get().strip() else "사용 안 함"))
        for _e in entries.values():
            _e.bind("<KeyRelease>", _refresh_summary, add="+")
        _refresh_summary()
        for _key, _e in entries.items():
            if getattr(self, "_entry_menu_for", None):
                # 프록시 칸은 가린 값이라 복사 항목 제외 (69회차 B)
                self._entry_menu_for(_e, on_change=_refresh_summary, allow_copy=_key != "proxy")
            _e.bind("<Return>", lambda ev: _adv_feedback.config(
                text="Enter로는 저장되지 않습니다. 아래 [저장] 버튼을 눌러 주세요."))
        for _key, _tip in (("speed_limit_kbps", "0이면 제한이 없습니다. 속도 제한을 켜면 동시 연결은 1개로 줄어듭니다."),
                           ("connections", "한 영상을 여러 연결로 나눠 동시에 받습니다. 0(자동)은 조각 영상 8개, 일반 파일 4개입니다. 사이트가 막으면 자동으로 1개로 다시 받습니다."),
                           ("playlist_limit", "0이면 100개까지 받습니다."),
                           ("proxy", "예: http://127.0.0.1:8080. 비우면 사용 안 함입니다."),
                           ("cookie_file", "Netscape 형식 cookies.txt 경로입니다. 모르면 비워 두세요."),
                           ("update_manifest_url", "새 버전 정보(JSON) 주소입니다. https만 됩니다. 모르면 비워 두세요.")):
            entries[_key]._fs = self.fs; Tooltip(entries[_key], _tip)
        _show_proxy = tk.BooleanVar(value=False)
        def _toggle_proxy():
            entries["proxy"].config(show="" if _show_proxy.get() else "*")
        _CB = lambda text, var, command=None: CheckBox(win, text, var, command, font=self._f(), fg=FG, bg=CARD, box=SURFACE, accent=ACCENT, border=CHECK_BORDER)
        _cb_show_proxy = _CB("프록시 주소 보이기 (오타 확인용)", _show_proxy, _toggle_proxy)
        _cb_show_proxy.pack(anchor="w", padx=20, pady=(8, 0), after=entries["proxy"])
        _cb_show_proxy._fs = self.fs
        Tooltip(_cb_show_proxy, "가려진 프록시 주소를 잠시 보여 오타를 확인합니다.")
        from core import FILENAME_STYLES as _FNS
        _section("파일")
        _fn_row = tk.Frame(win, bg=CARD); _fn_row.pack(fill="x", padx=20, pady=(10, 0))
        tk.Label(_fn_row, text="파일 이름", bg=CARD, fg=FG, font=self._f()).pack(side="left")
        fn_style = Dropdown(_fn_row, list(_FNS.values()), font=self._f(), bg=SURFACE, fg=FG, highlightbackground=CARD,
                            menu_font=self._f(), pady=6)
        fn_style.set(_FNS.get(self.settings.get("filename_style", "title"), _FNS["title"]))
        fn_style.pack(side="left", padx=(8, 0))
        _fn_hint = tk.Label(_fn_row, text="", bg=CARD, fg=MUTED, font=self._f(-1))
        _fn_hint.pack(side="left", padx=(8, 0))
        def _fn_example(_e=None):
            _k = next((k for k, v in _FNS.items() if v == fn_style.get()), "title")
            _fn_hint.config(text={"title": "예: 고양이 브이로그.mp4", "title_date": "예: 고양이 브이로그 (2026-12-15).mp4",
                                  "title_id": "예: 고양이 브이로그 [dQw4w9WgXcQ].mp4"}[_k])
        fn_style.bind("<<ComboboxSelected>>", _fn_example); _fn_example()
        fn_style._fs = self.fs
        Tooltip(fn_style, "받은 파일 이름 규칙입니다. 같은 이름이 있으면 (2), (3)을 붙여 덮어쓰지 않습니다.")
        thumb = tk.BooleanVar(value=self.settings.get("thumbnail", False))
        top = tk.BooleanVar(value=self.settings.get("topmost", True))
        clip = tk.BooleanVar(value=self.settings.get("clipboard_watch", True))
        _adv_checks = []
        _cb_thumb = _CB("썸네일 같이 저장", thumb)
        _cb_thumb.pack(anchor="w", padx=20, pady=(12, 3)); _adv_checks.append(
            (_cb_thumb, "영상 썸네일 이미지도 같이 저장합니다."))
        chap = tk.BooleanVar(value=self.settings.get("embed_chapters", False))
        _cb_chap = _CB("챕터(구간) 정보 같이 저장", chap)
        _cb_chap.pack(anchor="w", padx=20, pady=3); _adv_checks.append(
            (_cb_chap, "챕터(구간) 정보를 파일에 넣어 플레이어에서 구간 이동을 쓸 수 있게 합니다."))
        _cb_top = _CB("항상 위에 표시", top)
        _section("동작")
        _cb_top.pack(anchor="w", padx=20, pady=(10, 3)); _adv_checks.append(
            (_cb_top, "다른 창보다 항상 위에 표시합니다."))
        _cb_clip = _CB("복사한 URL 자동 가져오기", clip)
        _cb_clip.pack(anchor="w", padx=20, pady=3); _adv_checks.append(
            (_cb_clip, "영상 주소를 복사하면 주소 칸에 자동으로 가져옵니다."))
        autop = tk.BooleanVar(value=self.settings.get("auto_preview", True))
        _cb_autop = _CB("주소를 넣으면 자동으로 영상 정보 확인", autop)
        _cb_autop.pack(anchor="w", padx=20, pady=3); _adv_checks.append(
            (_cb_autop, "붙여넣으면 제목·썸네일·화질별 용량을 바로 보여 줍니다. 받는 중일 때는 하지 않습니다."))
        recf = tk.BooleanVar(value=self.settings.get("record_fallback", True))
        _cb_recf = _CB("주소를 숨긴 영상은 재생하면서 받기 (재생 녹화)", recf)
        _sec_find = _section("사이트에서 찾기")
        _cb_recf.pack(anchor="w", padx=20, pady=(10, 3)); _adv_checks.append(
            (_cb_recf, "영상 주소를 찾을 수 없거나 받을 수 없는 사이트에서, 화면 없는 브라우저로 영상을 최대 16배속으로 "
                       "재생하며 플레이어가 받는 데이터를 그대로 저장합니다. DRM 보호 영상은 받지 않습니다."))
        autof = tk.BooleanVar(value=self.settings.get("auto_find", True))
        _cb_autof = _CB("받기에 실패하면 사이트에서 영상 자동으로 찾기", autof)
        _cb_autof.pack(anchor="w", padx=20, pady=3); _adv_checks.append(
            (_cb_autof, "주소로 바로 받지 못하면 [사이트에서 영상 찾기]와 같은 방법으로 페이지 속 영상을 찾아 대표 영상을 받습니다."))
        opend = tk.BooleanVar(value=self.open_done.get())
        _cb_opend = _CB("다 받으면 저장 폴더 열기", opend)
        _cb_opend.pack(anchor="w", padx=20, pady=3, before=_sec_find); _adv_checks.append(
            (_cb_opend, "대기열을 모두 받으면 저장 폴더를 엽니다."))
        large = tk.BooleanVar(value=self.large_font.get())
        _cb_large2 = _CB("큰 글씨 (다시 시작하면 적용)", large)
        _cb_large2.pack(anchor="w", padx=20, pady=3, before=_sec_find); _adv_checks.append(
            (_cb_large2, "글자를 크게 합니다. 프로그램을 다시 시작하면 적용됩니다."))
        ytu = tk.BooleanVar(value=self.settings.get("ytdlp_auto_update", True))
        _cb_ytu = _CB("yt-dlp 자동 업데이트 (하루 한 번 확인)", ytu)
        _cb_ytu.pack(anchor="w", padx=20, pady=3, before=_sec_find); _adv_checks.append(
            (_cb_ytu, "사이트가 바뀌어 안 받아질 때 고쳐진 yt-dlp를 공식 릴리스에서 받아 둡니다. 다음 실행부터 적용됩니다."))
        for _w, _t in _adv_checks:
            _w._fs = self.fs; Tooltip(_w, _t)
        def save():
            values = {}
            for key, e in entries.items():
                v = e.get().strip()
                if key in ("speed_limit_kbps", "playlist_limit", "connections"):
                    try:
                        num = int(v or 0)
                    except ValueError:
                        label = {k: lbl for lbl, k in fields}[key]
                        _adv_feedback.config(text=f"'{label}' 칸에 숫자만 입력하세요.")
                        messagebox.showwarning("알림", f"'{label}' 칸에 숫자만 입력하세요.", parent=self._adv_win)
                        e.focus_force(); e.select_range(0, "end"); return
                    if num < 0:
                        _adv_feedback.config(text="0 이상의 숫자를 입력하세요. 0은 제한 없음/기본값입니다.")
                        messagebox.showwarning("알림", "0 이상의 숫자를 입력하세요. 0은 제한 없음/기본값입니다.", parent=self._adv_win)
                        e.focus_force(); e.select_range(0, "end"); return
                    cap = 1000 if key == "playlist_limit" else 16 if key == "connections" else 10**7
                    if num > cap:
                        _adv_feedback.config(text=f"최대 {cap}까지 입력할 수 있습니다.")
                        messagebox.showwarning("알림", f"최대 {cap}까지 입력할 수 있습니다.", parent=self._adv_win)
                        e.focus_force(); e.select_range(0, "end"); return
                    v = num
                values[key] = v
            error = self._validate_advanced(values)
            if error:
                _adv_feedback.config(text=error)
                messagebox.showwarning("알림", error, parent=self._adv_win)
                # 오류 칸으로 포커스 이동: 프록시 형식 vs 쿠키 파일 (69회차 B)
                _bad = entries["proxy"] if values.get("proxy") and not _valid_proxy(values["proxy"]) \
                    else entries["cookie_file"]
                _bad.focus_force(); _bad.select_range(0, "end")
                return
            _old_sensitive = (self.settings.get("proxy", ""), self.settings.get("cookie_file", ""))
            _old_look = (self.settings.get("theme", "light"), self.settings.get("accent", "blue"))
            self.settings.update(values)
            self.settings.update({"thumbnail": thumb.get(), "topmost": top.get(),
                                  "clipboard_watch": clip.get(), "embed_chapters": chap.get(),
                                  "ytdlp_auto_update": ytu.get(), "auto_preview": autop.get(),
                                  "record_fallback": recf.get(), "auto_find": autof.get(),
                                  "open_when_done": opend.get(), "large_font": large.get(),
                                  "theme": theme_dd.get(), "accent": accent_var.get(),
                                  "filename_style": next((k for k, v in _FNS.items() if v == fn_style.get()), "title")})
            from core import validate_settings as _vs
            self.settings = _vs(self.settings)  # 따옴표 경로 등 정규화값으로 교체
            saved = save_settings(self.settings, base=self._settings_base)
            if not saved:
                messagebox.showwarning("알림", "설정 저장에 실패했습니다. 다른 프로그램이 쓰고 있을 수 있습니다. 입력값은 그대로 뒀으니 다시 저장해 보세요.", parent=self._adv_win)
                return  # 입력값 소실 방지
            self._settings_base = dict(self.settings)
            self.jobs.refresh_sensitive(self.settings.get("proxy", ""), self.settings.get("cookie_file", ""))
            self._persist_queue()
            self.attributes("-topmost", top.get())
            _large_changed = large.get() != self.large_font.get()
            self.open_done.set(opend.get()); self.large_font.set(large.get())
            self._sync_adv_label()
            _save_msg = "설정을 저장했습니다." + (" 글씨 크기는 다시 시작하면 바뀝니다." if _large_changed else "")
            _waiting = len(self.jobs)
            if _waiting and _old_sensitive != (self.settings.get("proxy", ""),
                                                self.settings.get("cookie_file", "")):
                # 대기 항목에도 새 프록시/쿠키가 적용됨을 알린다 (69회차 B)
                _save_msg += f" 대기 중인 {_waiting}개에도 새 프록시/쿠키 파일이 적용됩니다. 받는 중인 영상은 그대로입니다."
                self.write(_save_msg)
            self.status.config(text=_save_msg)
            self._mark_preview_stale()
            self._adv_win.destroy(); self.url.focus_set()
            if _old_look != (self.settings.get("theme"), self.settings.get("accent")):
                apply_theme(self.settings.get("theme"), self.settings.get("accent"))
                self.after_idle(self._rebuild_ui)  # 창을 닫지 않고 새 색으로 다시 그림
        _initial = ({k: e.get() for k, e in entries.items()},
                    (thumb.get(), top.get(), clip.get(), chap.get(), ytu.get(), fn_style.get(), autop.get(),
                     autof.get(), opend.get(), large.get(), theme_dd.get(), accent_var.get()))
        def _close_adv():
            _now = ({k: e.get() for k, e in entries.items()},
                    (thumb.get(), top.get(), clip.get(), chap.get(), ytu.get(), fn_style.get(), autop.get(),
                     autof.get(), opend.get(), large.get(), theme_dd.get(), accent_var.get()))
            if _now != _initial and not messagebox.askyesno(
                    "설정", "바꾼 내용이 저장되지 않았습니다. 버리고 닫을까요?",
                    default="no", parent=self._adv_win):
                return
            self._adv_win.destroy(); self.url.focus_set()
        self._btn(brow, "저장", save, accent=True).pack(side="left", padx=4)
        self._btn(brow, "취소", _close_adv).pack(side="left", padx=4)
        self._adv_win.protocol("WM_DELETE_WINDOW", _close_adv)
        self._adv_win.bind("<Escape>", lambda e: (_close_adv(), "break")[1])
        # 모달이라 전역 F1이 막히던 것: grab을 도움말로 넘겨 허용 (69회차 B)
        self._adv_win.bind("<F1>", lambda e: (self._help(modal_parent=self._adv_win), "break")[1])
        def _adv_focus_visible(e):
            try:
                w = e.widget; y, node = 0, w
                while node is not _content and node is not self._adv_win:
                    y += node.winfo_y(); node = node.master
                if node is not _content:
                    return
                top_y = _canvas.canvasy(0); bot_y = top_y + _canvas.winfo_height()
                if y < top_y:
                    _canvas.yview_moveto(max(0, y / max(1, _content.winfo_reqheight())))
                elif y + w.winfo_height() > bot_y:
                    _canvas.yview_moveto(max(0, (y + w.winfo_height() - _canvas.winfo_height()) / max(1, _content.winfo_reqheight())))
            except Exception:
                pass
        self._adv_win.bind("<FocusIn>", _adv_focus_visible, add="+")  # bind_all은 열 때마다 누적됨
        # Enter로 의도치 않게 저장되지 않게: 저장 버튼을 눌러야 저장됨 (55회차)
        next(iter(entries.values())).focus_set()
        # 창이 배치되기 전 포커스 스크롤로 맨 위 제목이 가려지지 않게 처음엔 맨 위부터
        self._adv_win.after(80, lambda: _canvas.winfo_exists() and _canvas.yview_moveto(0))

    @staticmethod
    def _validate_advanced(values):
        """고급 설정 값 검증. 문제 있으면 안내 문구, 없으면 None."""
        proxy = values.get("proxy", "")
        if proxy and not _valid_proxy(proxy):
            return "프록시 주소 형식이 잘못됐습니다. 예: http://127.0.0.1:8080"
        upd = str(values.get("update_manifest_url", "") or "").strip()
        if upd and "://" in upd and not upd.lower().startswith("https://"):
            return "앱 업데이트 주소는 https만 사용할 수 있습니다."
        cf = str(values.get("cookie_file", "") or "").strip().strip('"').strip("'")
        if cf:
            from core import validate_cookie_file
            problem = validate_cookie_file(str(Path(cf).expanduser()))
            if problem:
                return problem
        return None

    def cancel_current(self):
        if getattr(self, "_preview_busy", False):
            self._preview()  # Esc = 정보 확인 취소 (대기 항목이 있어도 우선)
            return
        if not self.pending:
            return
        worker = self._worker_current
        if worker is not None:
            worker[1].set()  # 워커가 아는 최신 작업 (폴링 지연 stale 방지)
            self.status.config(text="취소 중...")
            return
        items = self.jobs.snapshot()
        if self.jobs.is_paused() and not self._backoff_waiting:
            self.status.config(text="대기열이 멈춰 있습니다. [대기열 보기]에서 다시 시작하거나 비우세요.")
            return
        if items and all(self._cooldown.wait_seconds(it["url"]) > 0 for it in items):
            # 전부 쿨다운 대기 중이면 취소 버튼은 건너뛰기. 항목을 취소하지 않는다.
            # 백오프 진입 전(최대 1초 창)에 눌러도 skip이 버려지지 않게 한다.
            self._skip_backoff.set()
            self.status.config(text="쉬는 시간을 건너뜁니다...")
            return
        if self._backoff_waiting:
            self._skip_backoff.set()
            self.status.config(text="쉬는 시간을 건너뜁니다...")
            return
        if self.jobs.is_paused():
            self.status.config(text="대기열이 멈춰 있습니다. [대기열 보기]에서 다시 시작하거나 비우세요.")
            return
        if self._current_cancel is not None:
            self._current_cancel.set()
        if items:
            # 완료 이벤트 폴링 틈이면 _current_cancel은 끝난 작업이라
            # 다음 항목에도 취소 토큰을 걸어야 유실되지 않는다 (50회차 B2)
            ready = [it for it in items if self._cooldown.wait_seconds(it["url"]) == 0]
            self._cancel_next_id = (ready[0] if ready else items[0])["id"]
        self.status.config(text="취소 중...")

    def open_folder(self, folder=None):
        try:
            p = Path(folder or self._mode_folder()); p.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(p)
            else:
                subprocess.Popen(["xdg-open", str(p)])
        except Exception as e:
            self.write(f"폴더를 열지 못했습니다: {e}")
            self.status.config(text="저장 폴더를 열지 못했습니다. 폴더가 있는지 확인하세요.")

    def change_folder(self):
        if getattr(self, "_preview_busy", False):
            self.status.config(text="영상 정보를 확인하는 중입니다. 끝나면 폴더를 바꾸세요."); return
        key = "music_dir" if self._mode() == "music" else "out_dir"
        d = filedialog.askdirectory(initialdir=self._mode_folder(), parent=self,
                                    title="음악 저장 폴더" if key == "music_dir" else "영상 저장 폴더")
        if d:
            old = self.settings.get(key)
            self.settings[key] = d
            if save_settings(self.settings, base=self._settings_base):
                self._settings_base = dict(self.settings)
            else:
                self.settings[key] = old  # 라벨과 실제 저장 위치가 어긋나지 않게
                self.status.config(text="설정 저장에 실패해 저장 폴더를 바꾸지 않았습니다.")
            self._sync_folder_chip()
            if self.settings.get(key) == d:
                self.status.config(text=("음악" if key == "music_dir" else "영상") + f" 저장 폴더를 바꿨습니다: {d}")

    def _hook(self, d, cancel_event=None):
        if (cancel_event or self.cancel).is_set():
            raise Cancelled()
        if not isinstance(d, dict):
            return
        if d.get("status") == "downloading":
            _info = d.get("info_dict")
            if isinstance(_info, dict):
                # 카드에 제목·썸네일을 다운로드 시작과 동시에 보여 준다 (2.0)
                _ce = cancel_event or self.cancel
                _mk = (id(_ce), _info.get("title"))
                if _mk != getattr(self, "_hook_meta_key", None):
                    self._hook_meta_key = _mk
                    _t, _th = _info.get("title"), _info.get("thumbnail")
                    self.events.put(("item_meta", id(_ce), _t if isinstance(_t, str) else None,
                                     _th if isinstance(_th, str) else None))
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes")
            if isinstance(done, (int, float)):
                import time as _t
                now = _t.monotonic()
                if now - self._last_progress < 0.15 and (not total or done < total):
                    return
                self._last_progress = now
                prefix = f"({self._session_done + 1}/{self._session_total}) " if self._session_total > 1 else ""
                parts = []
                if d.get("vd_text") and total:
                    pct = max(0.0, min(100.0, done / total * 100))
                    parts.append(f"{d['vd_text']} ({pct:.0f}%)")
                elif total:
                    pct = max(0.0, min(100.0, done / total * 100))
                    parts.append(f"다운로드 중 {pct:.0f}%")
                else:
                    pct = 0
                    parts.append(f"다운로드 중 {human_size(done)} 받음")
                if d.get("speed"):
                    parts.append(human_size(d.get("speed")) + "/s")
                eta = human_eta(d.get("eta")) if d.get("eta") else ""
                if eta and eta != "오래 걸림":
                    parts.append(eta)
                self.events.put(("progress", pct, prefix + " · ".join(parts)))
        elif d.get("status") == "finished":
            self.events.put(("progress", 100, "한 파일 완료, 다음 단계 진행 중..."))

    def _wait_cooldown(self):
        """대기 항목이 전부 쿨다운 호스트일 때 가장 짧은 대기가 끝날 때까지 쉰다.
        취소 버튼/대기열 비우기/종료로 깨울 수 있고, 깨우면 쿨다운을 건너뛴다."""
        self._backoff_waiting = True  # 진입 전 눌린 건너뛰기를 버리지 않음
        self.events.put(("backoff", True))
        try:
            while not self._closed and len(self.jobs) > 0 and not self.jobs.is_paused():
                items = self.jobs.snapshot()
                _host_wait = {}
                def _wait(u):
                    from core import host_of as _ho
                    h = _ho(u)
                    if h not in _host_wait:
                        _host_wait[h] = self._cooldown.wait_seconds(u)
                    return _host_wait[h]
                waits = [(_wait(it["url"]), it["id"]) for it in items]
                if any(w == 0 for w, _ in waits):
                    return None  # 받을 수 있는 항목이 생김
                remain, token_id = min(waits) if waits else (0, None)
                if remain <= 0:
                    return None
                if not self.jobs.is_paused():
                    self.events.put(("status",
                                     f"요청 과다(429)로 {remain}초 쉬었다 이어받습니다. (취소 버튼=건너뛰기)"))
                if self._skip_backoff.wait(timeout=1):
                    # 건너뛰기 토큰은 가장 먼저 풀릴 그 항목 id에만 묶는다.
                    # 그 항목이 삭제/비워졌으면 새 항목까지 건너뛰지 않는다.
                    return token_id if token_id in {it["id"] for it in self.jobs.snapshot()} else None
        finally:
            self._backoff_waiting = False
            self._skip_backoff.clear()
            self.events.put(("backoff", False))
        return None

    def _worker(self):
        from core import merge_file_cooldown as _merge_cd
        skip_token_id = None
        _last_merge = 0.0
        while True:
            import time as _time
            if getattr(self, "_preview_busy", False):
                _time.sleep(0.2); continue  # 정보 확인과 동시 요청 방지
            # 후보가 있으면 스로틀과 무관하게 시작 직전 병합한다. 유휴 폴링만
            # 스로틀하면 CLI가 막 429를 맞은 직후 GUI가 같은 사이트를 바로 시작한다.
            if len(self.jobs) > 0 and not self.jobs.is_paused() \
                    and _time.monotonic() - _last_merge > 0.2:
                _merge_cd(self._cooldown)  # 다른 프로그램의 429를 시작 전에 반영
                _last_merge = _time.monotonic()
            if skip_token_id is not None:
                job = self.jobs.pop_id(skip_token_id)
                skip_token_id = None
                if job is None:
                    continue  # 토큰 항목이 사라짐: 다른 항목은 쿨다운을 지켜야 한다
            else:
                job = self.jobs.get_ready(lambda u: self._cooldown.wait_seconds(u) == 0, timeout=1)
                if job is None:
                    if len(self.jobs) > 0 and not self.jobs.is_paused():
                        skip_token_id = self._wait_cooldown()
                    continue
            if job is None:
                continue
            if self.jobs.is_paused() or self._closed or getattr(self, "_preview_busy", False):
                # 정보 확인과 다운로드 동시 실행 방지: 꺼낸 항목은 되돌린다 (68회차 점검 B2)
                self.jobs.put_front(job, job.get("_orig_index"))
                if self._closed:
                    break
                if getattr(self, "_preview_busy", False):
                    import time as _tw; _tw.sleep(0.3)
                continue
            url, settings, job_cancel = job["url"], job["settings"], job["cancel"]
            if self._cancel_next_id == job["id"]:
                self._cancel_next_id = None; job_cancel.set()  # 토큰 항목에만 적용
            self.cancel = job_cancel
            self._worker_current = (job["id"], job_cancel)
            self._job_by_cancel[id(job_cancel)] = (url, settings)
            self.events.put(("busy", job_cancel, f"받는 중: {redact_url(url)}", url, job["id"]))
            try:
                try:
                    import ffmpeg_fetch as _ff  # 처음 실행 때 ffmpeg를 받는 중이면 끝난 뒤 시작
                    if _ff.busy():
                        _ff.wait(job_cancel.is_set, on_status=lambda m: self.events.put(("log", m)))
                except ImportError:
                    pass
                result = download_one(
                    url, settings,
                    on_status=lambda m: self.events.put(("log", m)),
                    progress_hook=lambda d, jc=job_cancel: self._hook(d, jc),
                    cancel_flag=job_cancel.is_set)
                ok, msg = result
            except Exception as e:  # 어떤 예외에도 대기열이 멈추지 않게
                result = None
                ok, msg = False, f"예상 못한 오류: {e}"
                log(f"worker 예외: {e}")
            rate = result.rate_limited if hasattr(result, "rate_limited") else is_rate_limited(msg)
            if ok and not rate:
                self._cooldown.record_success(url)
            elif rate:
                wait = self._cooldown.record_rate_limited(
                    url, None if hasattr(result, "retry_after") else msg,
                    retry_after=getattr(result, "retry_after", None))
                self.events.put(("log", f"요청 과다(429): {host_of(url)}는 {wait}초 쉬었다 받습니다. "
                                        "다른 사이트 항목은 바로 이어받습니다."))
            self._worker_current = None
            _log_file = getattr(result, "log_file", "") or ""
            if _log_file:
                self.events.put(("log", f"실패 기록 파일을 만들었습니다: {_log_file}"))
            self.events.put(("done", ok, msg, job["id"],
                             bool(getattr(result, "partial", False)),
                             bool(getattr(result, "cancelled", False)),
                             list(getattr(result, "files", None) or []) + ([_log_file] if _log_file else []),
                             str(getattr(result, "category", "") or "")))

    _POLL_BATCH = 200  # 한 번에 처리할 이벤트 상한 (홍수 시 화면이 얼지 않게)

    def _on_busy(self, ev):
        self.busy = True; self._current_cancel = ev[1]
        self._current_url = ev[3] if len(ev) > 3 else None
        self._current_job = self._job_by_cancel.pop(id(ev[1]), (self._current_url, None))
        self._current_job_id = ev[4] if len(ev) > 4 else None
        self._active_meta = {}
        self._active_pct, self._active_text = 0.0, "준비 중…"
        self.after_idle(self._render_cards)
        if len(ev) > 4 and self._cancel_next_id == ev[4]:
            self._cancel_next_id = None; ev[1].set()
        self._sync_cancel_btn()
        self.bar["value"] = 0
        prefix = f"({self._session_done + 1}/{self._session_total}) " if self._session_total > 1 else ""
        self.status.config(text=prefix + ev[2])
        self._persist_queue(debounce=True)  # 항목마다 동기 저장하면 5000개에서 화면 동결 (60회차 B)

    def _on_done(self, ev):
        ok, msg = ev[1], ev[2]
        if len(ev) > 3:
            self.jobs.complete(ev[3])  # 완료 ack 후에만 persist에서 빠짐
        self._session_done += 1
        if getattr(self, "_current_job", (None, None))[0]:
            self._add_tombstones([canonical_url_key(self._current_job[0])])
        partial = len(ev) > 4 and ev[4]
        cancelled = len(ev) > 5 and ev[5]
        if ok and not partial and getattr(self, "_current_job", (None, None))[0]:
            _key = canonical_url_key(self._current_job[0])
            self._failed = [f for f in self._failed if canonical_url_key(f[0]) != _key]
        _cap_notes = []
        if (not ok and str(msg) != "취소됨" and not cancelled or partial) and getattr(self, "_current_job", (None, None))[0]:
            url, settings = self._current_job
            if len(self._failed) < 100:
                self._failed_cap_noted = False
            self._failed.append((url, settings, str(msg)[:200]))
            if len(self._failed) >= 100 and not getattr(self, "_failed_cap_noted", False):
                self._failed_cap_noted = True  # 상한 도달은 한 번만 고지 (69회차 B)
                _cap_notes.append("실패 목록은 최근 100개만 보관돼 오래된 실패부터 지워집니다.")
                self.write(_cap_notes[-1])
            del self._failed[:-100]  # 최근 100개만
        try:
            _hist_n = len(search_history(""))
        except Exception:
            _hist_n = 0
        if _hist_n >= 200 and not getattr(self, "_history_cap_noted", False):
            self._history_cap_noted = True
            _cap_notes.append("기록은 최근 200개만 보관돼 오래된 기록부터 지워집니다.")
            self.write(_cap_notes[-1])
        elif _hist_n < 200:
            self._history_cap_noted = False
        with contextlib.suppress(Exception):
            self._card_finish(ok, msg, partial, cancelled, files=ev[6] if len(ev) > 6 else None, category=ev[7] if len(ev) > 7 else "")
        self.pending = max(0, self.pending - 1)
        self.write(("◐ 부분 완료: " if ok and partial else "✓ 완료: " if ok else "✗ ") + str(msg))
        remaining = self.pending
        if ok:
            self._session_any_ok = True
            _js = getattr(self, "_current_job", (None, None))[1]
            if isinstance(_js, dict) and _js.get("out_dir"):
                self._last_job_dir = _js["out_dir"]
        self._current_cancel = None  # 작업 사이 틈의 취소가 끝난 작업에 걸리지 않게
        self._current_url = None
        self._current_job = (None, None)
        if not remaining:
            self._cancel_next_id = None  # 남은 항목이 없으면 옛 취소를 버림 (새 항목 오취소 방지)
        if remaining:
            self.bar["value"] = 0  # 다음 항목 진행률로 초기화
        _result_word = ("부분 완료" if ok and partial else "완료" if ok else
                        "취소됨" if cancelled or str(msg) == "취소됨" else "실패")
        _cap_suffix = (" · " + " ".join(_cap_notes)) if _cap_notes else ""
        if remaining:
            # 남은 항목이 있어도 방금 결과(특히 실패 이유)를 상태줄에 남긴다
            _detail = "" if ok else ": " + (str(msg) if len(str(msg)) <= 100 else str(msg)[:97] + "...")
            _paused_suffix = (" (멈춰 있음 - [대기열 다시 시작]을 누르세요)"
                              if self.jobs.is_paused() else "")  # 멈춤 상태 완료 피드백 (69회차 B)
            self.status.config(text=f"{_result_word}{_detail} · 대기열 {remaining}개 남음{_paused_suffix}{_cap_suffix}")
        else:
            self.status.config(text=(_result_word if ok or _result_word == "취소됨" else
                               "실패: " + (str(msg) if len(str(msg)) <= 160 else str(msg)[:157] + "...")) + _cap_suffix)
            self._last_result_word = _result_word
        self.busy = False  # 다음 항목은 busy 이벤트가 다시 켠다. 잔류가 쉬는 중/멈춤을 가리지 않게 (68회차 점검 B4)
        self._sync_cancel_btn()
        if not remaining:
            self.jobs.set_paused(False)  # 다음에 넣는 항목이 멈춘 대기열에 갇히지 않게
            self.bar["value"] = 100 if ok else 0  # 폴백 경로는 finished 이벤트가 없을 수 있음
            self._sync_cancel_btn()
            if ok:
                self.bell()  # 실패/취소에는 알림음을 울리지 않음
            self._flash_taskbar()  # 다른 창을 보고 있으면 작업 표시줄 단추를 깜빡여 끝났음을 알린다
            _any_ok = getattr(self, "_session_any_ok", False)
            self._session_any_ok = False  # 다음 묶음으로 성공 플래그가 새지 않게 (67회차 B)
            if _any_ok and self.open_done.get():
                self.open_folder(getattr(self, "_last_job_dir", None))
        self._sync_resume_btn()
        self._persist_queue()

    # ---------- 브라우저 연동 (v2.5) ----------
    def _start_bridge(self):
        """크롬·엣지 확장이 보낸 주소를 받는 연결을 켠다 (127.0.0.1만). 실패해도 앱은 그대로 쓴다."""
        self._bridge = None
        if os.environ.get("VD_NO_BRIDGE"):
            return
        try:
            import bridge as _bridge
            def on_add(job):  # 연결 스레드 → 메인 스레드에서 처리하고 결과를 돌려준다
                holder = {"done": threading.Event(), "result": None}
                self.events.put(("bridge_add", job, holder))
                if not holder["done"].wait(5):
                    return {"message": "앱이 바빠 잠시 뒤 대기열에 들어갑니다.", "added": 0}
                return holder["result"] or {}
            b = _bridge.Bridge(on_add, version=VERSION, on_show=lambda: self.events.put(("bridge_show",)))
            if b.start():
                self._bridge = b
                # 어떤 경로로 창이 닫혀도(정상 종료가 아니어도) 포트를 놓는다
                self.bind("<Destroy>", lambda e: b.stop() if e.widget is self else None, add="+")
                log(f"브라우저 연동 연결: 127.0.0.1:{b.port}")
            else:
                log(f"브라우저 연동 연결을 열지 못했습니다(다른 프로그램이 포트 사용): {b.error}", level="WARN")
            if os.name == "nt":  # videodl:// → 이 프로그램 (꺼져 있을 때 확장이 켤 수 있게)
                threading.Thread(target=_bridge.register_protocol, daemon=True).start()
        except Exception as e:
            log(f"브라우저 연동 시작 실패: {e}", level="WARN")

    def _bring_to_front(self):
        with contextlib.suppress(Exception):
            if self.state() == "iconic" or not self.winfo_viewable():
                self.deiconify()
            self.lift()
            top = bool(self.attributes("-topmost"))
            self.attributes("-topmost", True)  # 윈도우는 다른 프로그램 위로 올리려면 잠깐 맨 위로
            if not top:
                self.after(300, lambda: self.attributes("-topmost", bool(self.settings.get("topmost"))))
            self.focus_force()

    def _add_from_browser(self, job):
        """확장이 보낸 주소를 대기열에 넣는다. 영상/음원은 보낸 쪽이 고른 것, 나머지 설정은 지금 화면 설정.
        로그인 쿠키·Referer·브라우저 UA는 그 항목에만 붙인다(대기열 파일에는 저장 안 됨)."""
        from core import write_session_cookies
        if getattr(self, "_settings_state", "") == "transient":
            return {"message": "앱이 설정을 읽는 중이라 넣지 못했습니다. 잠시 뒤 다시 보내 주세요.", "added": 0}
        room = max(0, 1000 - self.pending)
        if room == 0:
            return {"message": "대기열이 가득 찼습니다(1000개).", "added": 0}
        self.collect_settings()  # 화면에서 바꾼 옵션 반영
        base = job_settings_for_mode({**self.settings, "mode": job.get("mode", "video")})
        ck = write_session_cookies(job.get("cookies")) if job.get("cookies") else ""
        existing = {canonical_url_key(u) for u in self.jobs.urls()}
        if self._current_url:
            existing.add(canonical_url_key(self._current_url))
        if not self.pending:
            self._session_total = 0; self._session_done = 0
        added = skipped = 0
        for u in job["urls"][:room]:
            key = canonical_url_key(u)
            if key in existing:
                skipped += 1
                continue
            existing.add(key)
            self._tombstones.pop(key, None)
            st = dict(base)
            page = job.get("page_url") or ""
            if page and canonical_url_key(page) != key:
                st["referer"] = page  # 링크·영상 주소를 보낸 경우: 그 페이지에서 온 요청으로
            if ck:
                st["cookie_file"] = ck
                if job.get("user_agent"):  # 로그인 쿠키가 브라우저 정보(UA)에 묶인 사이트 대비
                    st["req_headers"] = {"User-Agent": job["user_agent"]}
            if job.get("title") and job.get("source") in ("video", "audio") and not st.get("title_hint"):
                st["title_hint"] = job["title"]  # 영상 파일 주소를 바로 받으면 이름이 index.mp4가 되지 않게
            self.jobs.put(u, st, threading.Event()); self.pending += 1; added += 1
            self._session_total += 1
            self.write(f"브라우저에서 받음{' (음원)' if job.get('mode') == 'music' else ''}: {redact_url(u)}")
        if added:
            self._skip_backoff.clear()
            self._sync_cancel_btn(); self._sync_resume_btn()
            self._persist_queue(debounce=True)
            self._render_cards(force=True)
            word = "음원 받기" if job.get("mode") == "music" else "다운로드"
            msg = f"브라우저에서 보낸 영상 {added}개를 {word} 대기열에 넣었습니다" + (
                " (멈춰 있음 - [다시 시작]을 누르세요)" if self.jobs.is_paused() else "")
            self.status.config(text=msg)
            return {"message": msg, "added": added, "duplicate": skipped}
        return {"message": "이미 받거나 기다리는 영상입니다.", "added": 0, "duplicate": skipped}

    def _browser_setup(self):
        """브라우저 연동 설치 안내 + 연결 상태."""
        import time
        w = getattr(self, "_bsetup_win", None)
        if w is not None and w.winfo_exists():
            w.lift(); w.focus_set(); return
        import bridge as _bridge
        win = tk.Toplevel(self); self._bsetup_win = win
        win.title("브라우저 연동"); win.configure(bg=CARD); win.transient(self)
        self._fit(win, 560, 600, min_h=460)
        F = self._f
        tk.Label(win, text="브라우저 연동", bg=CARD, fg=FG, font=F(5, "bold"), anchor="w").pack(fill="x", padx=24, pady=(20, 0))
        tk.Label(win, text="크롬·엣지에서 보고 있는 영상을 버튼 한 번이나 우클릭으로 바로 받습니다.",
                 bg=CARD, fg=MUTED, font=F(-1), anchor="w", justify="left").pack(fill="x", padx=24, pady=(2, 0))
        st = tk.Label(win, text="", bg=CARD, fg=FG, font=F(0, "semi"), anchor="w")
        st.pack(fill="x", padx=24, pady=(14, 0))
        def _status():
            if not win.winfo_exists():
                return
            b = getattr(self, "_bridge", None)
            if b is None:
                st.config(text="● 연결을 열지 못했습니다 (실행 로그 확인)", fg=STATE_COLORS["failed"])
            elif b.last_ext_seen:
                ago = int(time.time() - b.last_ext_seen)
                st.config(text=f"● 확장 프로그램과 연결됨 ({'방금' if ago < 60 else f'{ago // 60}분 전'} 확인)",
                          fg=STATE_COLORS["ok"])
            else:
                st.config(text="● 아직 확장 프로그램이 연결되지 않았습니다 (아래 순서대로 설치)", fg=MUTED)
            win.after(2000, _status)
        _status()
        steps = tk.Frame(win, bg=CARD); steps.pack(fill="both", expand=True, padx=24, pady=(10, 0))
        def _step(n, title, desc, buttons=()):
            row = tk.Frame(steps, bg=CARD); row.pack(fill="x", pady=(12, 0))
            c = tk.Canvas(row, width=26, height=26, bg=CARD, highlightthickness=0)
            c.pack(side="left", anchor="n", padx=(0, 12))
            c.create_oval(1, 1, 25, 25, fill=ACCENT, outline="")
            c.create_text(13, 13, text=str(n), fill=ON_ACCENT, font=F(-1, "bold"))
            col = tk.Frame(row, bg=CARD); col.pack(side="left", fill="x", expand=True)
            tk.Label(col, text=title, bg=CARD, fg=FG, font=F(0, "semi"), anchor="w").pack(fill="x")
            if desc:
                d = tk.Label(col, text=desc, bg=CARD, fg=MUTED, font=F(-1), anchor="w", justify="left")
                d.pack(fill="x")
                d.bind("<Configure>", lambda e, w=d: w.config(wraplength=max(200, e.width - 4)))
            if buttons:
                br = tk.Frame(col, bg=CARD); br.pack(fill="x", pady=(6, 0))
                for txt, cmd in buttons:
                    self._btn(br, txt, cmd, small=True).pack(side="left", padx=(0, 6))
        def _open_folder():
            try:
                d = _bridge.install_extension_files()
            except Exception as e:
                messagebox.showerror("브라우저 연동", f"확장 폴더를 준비하지 못했습니다.\n{e}", parent=win); return
            with contextlib.suppress(Exception):
                self.clipboard_clear(); self.clipboard_append(str(d))
            self.open_folder(str(d))
            self.status.config(text=f"확장 폴더: {d} (경로를 복사했습니다)")
        def _open_ext_page(kind):
            try:
                _bridge.install_extension_files()
            except Exception:
                pass
            try:
                import sniff as _sn
                exes = _sn.find_browsers()
            except Exception:
                exes = []
            want = "msedge" if kind == "edge" else "chrome"
            exe = next((e for e in exes if want in os.path.basename(e).lower()), None)
            url = "edge://extensions/" if kind == "edge" else "chrome://extensions/"
            if not exe:
                with contextlib.suppress(Exception):
                    self.clipboard_clear(); self.clipboard_append(url)
                messagebox.showinfo("브라우저 연동", f"{'엣지' if kind == 'edge' else '크롬'}를 찾지 못했습니다.\n"
                                    f"브라우저 주소창에 {url} 를 붙여넣으세요 (복사해 두었습니다).", parent=win)
                return
            with contextlib.suppress(Exception):
                subprocess.Popen([exe, url])
        _step(1, "확장 프로그램 폴더 준비", "아래 버튼을 누르면 폴더가 열리고 경로가 복사됩니다.",
              [("확장 폴더 열기", _open_folder)])
        _step(2, "브라우저의 확장 프로그램 페이지 열기", "크롬: chrome://extensions   엣지: edge://extensions",
              [("크롬에서 열기", lambda: _open_ext_page("chrome")), ("엣지에서 열기", lambda: _open_ext_page("edge"))])
        _step(3, "개발자 모드 켜고 폴더 불러오기",
              "오른쪽 위(엣지는 왼쪽 아래) '개발자 모드'를 켜고 [압축해제된 확장 프로그램을 로드합니다]"
              "(엣지: [압축 풀린 확장 로드])를 눌러 1번 폴더를 고릅니다.")
        _step(4, "쓰는 법", "주소창 옆 퍼즐 조각 아이콘에서 '영상 다운로드 로더 연결'을 고정하세요. 영상 페이지에서 "
              "아이콘을 누르거나, 영상·링크를 우클릭해 '영상 다운로드 로더로 받기 / 음원만 받기'. "
              "단축키 Alt+Shift+D(영상), Alt+Shift+M(음원). 앱이 꺼져 있으면 켠 뒤 보냅니다.")
        tk.Label(win, text="로그인한 사이트는 확장이 그 사이트의 로그인 쿠키만 앱에 같이 보냅니다(팝업에서 끌 수 있음). "
                 "연결은 이 PC 안에서만 이뤄지고, 다른 웹사이트는 앱에 다운로드를 넣을 수 없습니다.",
                 bg=CARD, fg=MUTED, font=F(-2), anchor="w", justify="left", wraplength=500).pack(fill="x", padx=24, pady=(14, 0))
        bb = tk.Frame(win, bg=CARD); bb.pack(side="bottom", pady=16)
        self._btn(bb, "닫기", win.destroy).pack()
        win.bind("<Escape>", lambda e: win.destroy())

    def _flash_taskbar(self):
        """창이 앞에 없을 때만 작업 표시줄 단추를 깜빡인다 (윈도우). 창을 누르면 멈춘다."""
        if not sys.platform.startswith("win"):
            return
        with contextlib.suppress(Exception):
            if self.focus_displayof() is not None:
                return
            import ctypes
            from ctypes import wintypes

            class FLASHWINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                            ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            # FLASHW_TRAY(2) | FLASHW_TIMERNOFG(12): 창을 앞으로 가져올 때까지
            fi = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 2 | 12, 0, 0)
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(fi))

    def _on_preview_result(self, ev):
        _k, gen, url, meta, err = ev
        if gen != self._preview_gen:
            return  # 낡은 결과: 진행 중 확인의 버튼/상태를 건드리지 않음
        _was_auto = getattr(self, "_preview_auto", False)
        if _was_auto:
            self._auto_busy = False
            self._preview_auto = False
            if self.pending or self._current_cancel is not None or getattr(self, "_worker_current", None) is not None:
                return  # 그 사이 다운로드를 시작했으면 조용히 버린다
            now_urls = split_urls(self.url.get())
            if not now_urls or canonical_url_key(now_urls[0]) != canonical_url_key(url):
                return
            if not meta:
                if is_rate_limited(err):
                    self._cooldown.record_rate_limited(url, err); self._persist_queue()
                self.status.config(text="자동 확인으로는 영상 정보를 바로 못 가져왔습니다. [다운로드]를 누르면 다른 방법으로도 찾아봅니다.")
                return
        self._preview_busy = False
        self._prev_btn.config(text="영상 정보 확인", state="normal"); self._sync_cancel_btn()
        self._dl_btn.config(state="normal")
        self._set_preview_guard(False)
        self.after_idle(self._layout_options)
        if getattr(self, "_preview_cancelled", False):
            self._preview_cancelled = False
            # 취소된 확인이 429를 맞았으면 쿨다운은 반영한다
            if meta and meta.get("rate_limited"):
                self._cooldown.record_rate_limited(url, retry_after=meta.get("retry_after"))
                self._persist_queue()
            elif err and is_rate_limited(err):
                self._cooldown.record_rate_limited(url, err)
                self._persist_queue()
            self._last_result_word = ""; self._sync_title()
            self.status.config(text="영상 정보 확인을 취소했습니다.")
            return
        _rel = ("quality", "format", "audio_only", "cookies", "cookie_file", "proxy", "playlist", "playlist_limit")
        if getattr(self, "_preview_settings", None) is not None and \
                any(self.collect_settings().get(k) != self._preview_settings.get(k) for k in _rel):
            self.write("정보 확인 중 설정이 바뀌어 결과를 버렸습니다. 다시 확인하세요.")
            self.status.config(text="설정이 바뀌었습니다. 정보 확인을 다시 누르세요.")
            return
        if self._current_cancel is not None or getattr(self, "_worker_current", None) is not None:
            self.write("다운로드가 시작돼 정보 확인 결과를 버렸습니다.")
            return
        now_urls = split_urls(self.url.get())
        if not now_urls or canonical_url_key(now_urls[0]) != canonical_url_key(url):
            self.write("정보 확인 중 주소가 바뀌어 결과를 버렸습니다. 다시 확인하세요.")
            self.status.config(text="주소가 바뀌었습니다. 정보 확인을 다시 누르세요.")
            return
        if meta:
            if meta.get("rate_limited"):
                self._cooldown.record_rate_limited(url, retry_after=meta.get("retry_after"))
                self._persist_queue()
                self.write("일부 항목이 요청 과다(429)로 막혔습니다. 막힌 사이트는 쉬었다 받습니다.")
            dur = "라이브 방송 중" if meta.get("is_live") else (
                human_eta(meta["duration"]).replace(" 남음", "") if meta.get("duration") else "길이 모름")
            self._preview_qualities = meta.get("qualities") if (meta.get("qualities") or {}).get("rows") else None
            size = f" · 약 {human_size(meta['filesize_approx'])}" if meta.get("filesize_approx") and not self._preview_qualities else ""
            if meta.get("playlist_count"):
                size += f" · 재생목록 {meta['playlist_count']}개"
            self._last_result_word = "정보 확인 완료"; self._sync_title()
            self.write(f"영상: {meta.get('title') or '제목 모름'} · {dur}{size} · {meta.get('uploader') or '올린 사람 모름'}")
            _extra = (f" (첫 번째만 확인, 나머지 {self._preview_url_count - 1}개 미확인)"
                      if getattr(self, "_preview_url_count", 1) > 1 else "")
            _paused_note = " (대기열이 멈춰 있어 넣으면 대기합니다)" if self.jobs.is_paused() and self.pending else ""
            self.status.config(text=f"정보 확인 완료: {(meta.get('title') or '제목 모름')[:60]}{_extra} · 다운로드를 누르세요.{_paused_note}")
            self._preview_status_text = self.status.cget("text")
            self._thumb_for_url = url
            _title = str(meta.get("title") or "제목 모름")
            _cap = f"{_title[:120] + '…' if len(_title) > 120 else _title}\n{dur}{size}"
            self._preview_caption_base = _cap
            self._preview_caption_settings = dict(getattr(self, "_preview_settings", {}) or {})
            self._show_thumb(gen, None, _cap)  # 썸네일 없어도 캡션은 표시
            if not _was_auto:
                self._dl_btn.focus_set()  # 다음 행동(다운로드)으로 포커스 (69회차 B). 자동 확인은 입력 중일 수 있어 그대로
            if meta.get("thumbnail"):
                _gen, _settings = gen, dict(getattr(self, "_preview_settings", {}) or {})
                def _thumb_work():
                    data = fetch_thumbnail_png(meta["thumbnail"], _settings)
                    if data:
                        self.events.put(("thumb_result", _gen, data, _cap))
                threading.Thread(target=_thumb_work, daemon=True).start()
        else:
            if is_rate_limited(err):
                self._cooldown.record_rate_limited(url, err)
                self._persist_queue()
            self._last_result_word = "정보 확인 실패"; self._sync_title()
            self.write(f"정보 확인 실패: {err}")
            _err = str(err or "")
            self.status.config(text="정보 확인 실패: " + (_err if len(_err) <= 140 else _err[:137] + "..."))

    def _handle_event(self, ev):
        kind = ev[0]
        if kind == "log":
            self.write(ev[1])
        elif kind == "preview_result":
            self._on_preview_result(ev)
        elif kind == "thumb_result":
            self._show_thumb(ev[1], ev[2], ev[3])
        elif kind == "ytdlp_update":
            self._on_ytdlp_update(ev[1], ev[2])
        elif kind == "app_update_available":
            _m = f"앱 새 버전 v{ev[1]}이 있습니다. [도움말] > [앱 업데이트 확인]에서 받을 수 있습니다."
            self.write(_m)
            if not self.busy:
                self.status.config(text=_m)
        elif kind == "backoff":
            self._backoff_waiting = bool(ev[1])
            if ev[1]:
                self.bar["value"] = 0  # 쉬는 중인데 이전 %가 남아 있지 않게
            self._sync_cancel_btn()
        elif kind == "status":
            if str(ev[1]).startswith("요청 과다") and not self.pending:
                return  # 비운 뒤 도착한 낡은 백오프 상태가 대기 중을 덮지 않게
            if getattr(self, "_preview_busy", False):
                return  # 정보 확인 상태가 우선 (취소 버튼 안내도 거짓이 됨, 68회차 B)
            self.status.config(text=ev[1])
        elif kind == "progress":
            self.bar["value"] = ev[1]; self.status.config(text=ev[2])
            self._card_progress(ev[1], ev[2])
        elif kind == "item_meta":
            self._on_item_meta(ev)
        elif kind == "card_thumb":
            self._on_card_thumb(ev)
        elif kind == "scan_result":
            self._on_scan_result(ev)
        elif kind == "scan_status":
            _w = getattr(self, "_find_win", None)
            if _w is not None and id(_w) == ev[1] and _w.winfo_exists():
                _w._status(ev[2])
        elif kind == "ffmpeg_fetch":
            got, total = ev[1], ev[2]
            pct = f" {got / total * 100:.0f}%" if total else ""
            self.status.config(text=f"ffmpeg 준비 중(처음 한 번만){pct} · {got / 1048576:.0f}"
                               + (f"/{total / 1048576:.0f}MB" if total else "MB"))
        elif kind == "ffmpeg_done":
            self.write(("✓ " if ev[1] else "✗ ") + str(ev[2]))
            self.status.config(text=str(ev[2]) if ev[1] else
                               str(ev[2]) + " 최고화질 합치기·재생 녹화가 제한됩니다. [도움말]>[ffmpeg 받기]로 다시 시도하세요.")
        elif kind == "scan_live":
            _w = getattr(self, "_find_win", None)
            if _w is not None and id(_w) == ev[1] and _w.winfo_exists():
                _w._live(ev[2])
        elif kind == "busy":
            self._on_busy(ev)
        elif kind == "done":
            self._on_done(ev)
        elif kind == "persist":
            self._persist_queue()
        elif kind == "bridge_add":
            holder = ev[2]
            try:
                holder["result"] = self._add_from_browser(ev[1])
            except Exception as e:
                log(f"브라우저에서 보낸 주소 처리 실패: {e}", level="WARN")
                holder["result"] = {"message": "앱에서 처리하지 못했습니다.", "added": 0}
            finally:
                holder["done"].set()
        elif kind == "bridge_show":
            self._bring_to_front()

    def _poll(self):
        drained = True
        try:
            for _ in range(self._POLL_BATCH):
                try:
                    ev = self.events.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._handle_event(ev)
                except Exception as e:  # 이벤트 하나가 나머지를 소실시키면 안 됨
                    log(f"이벤트 처리 오류: {e}")
            else:
                drained = self.events.empty()  # 상한까지 처리했고 아직 남았으면 빨리 다시
        except Exception as e:
            log(f"poll 오류: {e}")  # 이벤트 하나가 폴링 전체를 죽이면 안 됨
        finally:
            if not self._closed:
                self.after(100 if drained else 10, self._poll)

    def _close(self):
        _cur = getattr(self, "_current_url", None)
        token_n = sum(1 for u in self.jobs.urls() if _url_has_secret(u)) + \
            sum(1 for f in self._failed if _url_has_secret(f[0])) + \
            (1 if _cur and _url_has_secret(_cur) and _cur not in self.jobs.urls() else 0)
        token_note = (f" 단, 토큰이 든 주소 {token_n}개는 보안상 저장되지 않아 사라집니다." if token_n else "")
        if getattr(self, "_preview_busy", False) and not messagebox.askyesno(
                "종료", "영상 정보를 확인하는 중입니다. 종료하면 확인 결과는 버려집니다."
                + (f" 진행 중/대기 중인 영상 {self.pending}개는 저장돼 다음 실행 때 불러옵니다.{token_note}" if self.pending else "")
                + " 종료할까요?", default="no"):
            return
        if self.pending and not getattr(self, "_preview_busy", False) and not messagebox.askyesno(
                "종료", f"진행 중/대기 중인 영상이 {self.pending}개 있습니다. 종료해도 대기열은 저장돼 다음 실행 때 불러옵니다.{token_note} 종료할까요?", default="no"):
            return
        try:
            self.collect_settings()
        except Exception as e:  # 설정 저장 실패가 종료를 막으면 안 됨
            log(f"종료 시 설정 저장 실패: {e}")
        if not self._persist_queue() and (self.pending or self._persist_dirty):
            if not messagebox.askyesno("종료", "대기열 저장에 실패했습니다. 그래도 종료하면 대기열이 사라지거나 끝난 항목이 되살아날 수 있습니다. 종료할까요?", default="no"):
                return  # 종료를 취소했으면 현재 작업도 취소하지 않는다
        if self._current_cancel is not None:
            self._current_cancel.set()
        with contextlib.suppress(Exception):
            self._find_win._cancel.set()
        self.cancel.set()
        self._skip_backoff.set()
        self._closed = True
        with contextlib.suppress(Exception):
            if getattr(self, "_bridge", None) is not None:
                self._bridge.stop()
        self.destroy()

if __name__ == "__main__":
    try:
        try:
            import ytdlp_update as _ytu
            _ytu.activate()  # 받아 둔 새 yt-dlp를 yt_dlp import 전에 연결
        except Exception as _e:
            log(f"yt-dlp 업데이트 적용 실패(기본 yt-dlp 사용): {_e}")
        if not acquire_instance_lock():
            # 이미 켜져 있으면 그 창을 앞으로 (시판 프로그램처럼). 브라우저가 켠 경우엔 조용히 끝낸다.
            import bridge as _bridge
            if _bridge.call_running("/show") is not None or _bridge.launched_by_protocol():
                raise SystemExit(0)
            _root = tk.Tk(); _root.withdraw()
            messagebox.showinfo("이미 실행 중", "영상 다운로드 로더가 이미 실행 중입니다.\n두 창이 같은 대기열을 받으면 서로 덮어쓸 수 있어 한 창만 엽니다.")
            raise SystemExit(0)
        App().mainloop()
    except Exception as e:  # pythonw에서는 콘솔이 없어 오류가 안 보이므로 기록+알림
        log(f"GUI 치명적 오류: {e}")
        with contextlib.suppress(Exception):
            messagebox.showerror("오류", f"프로그램을 시작하지 못했습니다.\n{e}\n기록: ~/.video-downloader/downloader.log")
        raise
