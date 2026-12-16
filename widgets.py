"""v2.4 화면 부품: 둥근 버튼·드롭다운·체크박스·크롬식 탭·세그먼트 전환, 글꼴(Pretendard) 불러오기.

tkinter 기본 버튼은 모서리가 각지고 ttk(clam) 콤보·체크박스는 오래된 모양이라, 캔버스에 직접 그린다.
모서리는 Pillow로 4배 크기에 그려 줄여서(안티에일리어싱) 매끈하게 하고, Pillow가 없으면 캔버스
다각형으로 대신 그린다. 기존 코드가 쓰던 tk.Button/ttk.Combobox/ttk.Checkbutton의 주요 API
(config/cget/invoke/get/set/current/state, <<ComboboxSelected>>)를 그대로 받아서 바꿔 끼울 수 있다.
"""
import os
import sys
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageTk
except Exception:  # Pillow 없이도 동작(모서리만 덜 매끈)
    Image = ImageDraw = ImageTk = None

FOCUS = "#9d8cff"


# ---------- 글꼴 ----------
def font_dir():
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / "fonts"


def load_private_fonts():
    """윈도우: 프로그램에 든 Pretendard를 이 프로세스에서만 쓰게 등록(설치하지 않음). 등록한 수."""
    files = sorted(font_dir().glob("Pretendard-*.ttf"))
    if not files or not sys.platform.startswith("win"):
        return 0
    try:
        import ctypes
        n = 0
        for f in files:
            n += ctypes.windll.gdi32.AddFontResourceExW(str(f), 0x10, 0)  # FR_PRIVATE
        return n
    except Exception:
        return 0


def pick_fonts(root):
    """쓸 글꼴 이름: (기본, 굵게-중간, 굵게). Pretendard가 없으면 맑은 고딕."""
    try:
        fams = set(tkfont.families(root))
    except Exception:
        fams = set()
    if "Pretendard" in fams:
        semi = "Pretendard SemiBold" if "Pretendard SemiBold" in fams else None
        return "Pretendard", semi, True
    for f in ("맑은 고딕", "Malgun Gothic", "Noto Sans CJK KR", "Noto Sans KR", "Apple SD Gothic Neo"):
        if f in fams:
            return f, None, False
    return "TkDefaultFont", None, False


# ---------- 그림 ----------
_IMG_CACHE = {}
_FONT_CACHE = {}


def _font(spec, root=None):
    """글꼴 객체 캐시. Tk 인터프리터마다 따로 둔다 (창을 새로 만들면 옛 글꼴은 무효).
    캐시에 인터프리터 객체를 같이 잡아 두어 id 재사용으로 옛 글꼴을 잘못 꺼내지 않는다(확인용 Tk 호출 없음)."""
    try:
        interp = (root or tk._default_root).tk
    except Exception:
        interp = None
    key = (id(interp), tuple(spec) if isinstance(spec, (tuple, list)) else spec)
    hit = _FONT_CACHE.get(key)
    if hit is not None and hit[0] is interp:
        return hit[1]
    f = tkfont.Font(root=root, font=spec)
    f._mcache, f._ls = {}, None
    if len(_FONT_CACHE) > 200:
        _FONT_CACHE.clear()
    _FONT_CACHE[key] = (interp, f)
    return f


def _measure(f, text):
    """글자 폭 (Tk 호출을 아끼려고 글꼴마다 캐시)."""
    c = getattr(f, "_mcache", None)
    if c is None:
        return f.measure(text)
    v = c.get(text)
    if v is None:
        if len(c) > 2000:
            c.clear()
        v = c[text] = f.measure(text)
    return v


def _linespace(f):
    v = getattr(f, "_ls", None)
    if v is None:
        v = f.metrics("linespace")
        try:
            f._ls = v
        except Exception:
            pass
    return v


def _rgb(c, root):
    if c.startswith("#") and len(c) == 7:
        return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))
    r, g, b = root.winfo_rgb(c)
    return r // 256, g // 256, b // 256


def rounded_image(root, w, h, r, fill, outline=None, width=2, top_only=False):
    """둥근 사각형 그림(투명 배경). top_only=위쪽 모서리만 둥글게(탭)."""
    if Image is None or w < 2 or h < 2:
        return None
    try:
        interp = root.winfo_toplevel().tk  # 그림은 Tk 인터프리터마다 따로 (창을 새로 만들면 옛 그림은 무효)
    except Exception:
        interp = None
    key = (id(interp), w, h, r, fill, outline, width, top_only)
    hit = _IMG_CACHE.get(key)
    if hit is not None and hit[0] is interp:
        return hit[1]
    s = 4
    im = Image.new("RGBA", (w * s, h * s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    box = (0, 0, w * s - 1, h * s - 1 + (r * s if top_only else 0))
    kw = {"radius": r * s, "fill": _rgb(fill, root) + (255,)}
    if outline:
        kw.update(outline=_rgb(outline, root) + (255,), width=width * s)
    d.rounded_rectangle(box, **kw)
    im = im.resize((w, h), Image.BOX)  # 면적 평균: LANCZOS는 투명 가장자리에서 튀어 흰 점이 남는다
    img = ImageTk.PhotoImage(im, master=root)
    if len(_IMG_CACHE) > 600:
        _IMG_CACHE.clear()
    _IMG_CACHE[key] = (interp, img)
    return img


def _poly_round(cv, x1, y1, x2, y2, r, top_only=False, **kw):
    """Pillow가 없을 때: 부드러운 다각형으로 둥근 사각형."""
    r = max(1, min(r, (x2 - x1) // 2, (y2 - y1) // 2))
    if top_only:
        pts = [x1, y2, x1, y1 + r, x1, y1, x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2]
    else:
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
               x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, **kw)


def draw_round(cv, x, y, w, h, r, fill, outline=None, top_only=False):
    img = rounded_image(cv, w, h, r, fill, outline, top_only=top_only)
    if img is not None:
        try:
            return cv.create_image(x, y, image=img, anchor="nw")
        except tk.TclError:
            _IMG_CACHE.clear()  # 다른 인터프리터의 그림이 남아 있던 경우: 비우고 다시
            img = rounded_image(cv, w, h, r, fill, outline, top_only=top_only)
            if img is not None:
                return cv.create_image(x, y, image=img, anchor="nw")
    return _poly_round(cv, x, y, x + w, y + h, r, top_only=top_only, fill=fill,
                       outline=outline or "", width=2 if outline else 0)


# ---------- 둥근 버튼 ----------
class RoundButton(tk.Canvas):
    """모서리가 둥근 버튼. tk.Button처럼 config(text/state/command), cget, invoke를 쓴다."""

    _OWN = ("text", "state", "command", "padx", "pady", "bg", "fg", "activebackground", "activeforeground",
            "font", "disabledforeground", "highlightbackground", "radius", "minwidth", "image_text")

    def __init__(self, parent, text="", command=None, *, font=("TkDefaultFont", 10), bg="#2d2d3b",
                 fg="#ececf3", activebackground=None, pressbackground=None, disabledbackground=None,
                 disabledforeground="#8e8ea6", highlightbackground=None, radius=7, padx=14, pady=7,
                 minwidth=0, outline=None, takefocus=1):
        pbg = highlightbackground or parent.cget("bg")
        super().__init__(parent, highlightthickness=0, bd=0, bg=pbg, takefocus=takefocus, cursor="hand2")
        self._o = {"text": text, "state": "normal", "command": command, "padx": padx, "pady": pady,
                   "bg": bg, "fg": fg, "activebackground": activebackground or _hover(bg),
                   "press": pressbackground or _press(bg), "disabledbackground": disabledbackground,
                   "disabledforeground": disabledforeground, "font": font, "radius": radius,
                   "minwidth": minwidth, "outline": outline}
        self._hover = self._down = self._focus = False
        self._size = None
        for seq, fn in (("<Enter>", self._on_enter), ("<Leave>", self._on_leave),
                        ("<ButtonPress-1>", self._on_press), ("<ButtonRelease-1>", self._on_release),
                        ("<FocusIn>", self._on_focus), ("<FocusOut>", self._on_blur),
                        ("<KeyPress-space>", lambda e: (self.invoke(), "break")[1]),
                        ("<Return>", lambda e: (self.invoke(), "break")[1])):
            self.bind(seq, fn, add="+")
        self._draw()

    # tk.Button 호환
    def configure(self, cnf=None, **kw):
        if cnf:
            kw.update(cnf)
        if not kw:
            return super().configure()
        rest = {}
        redraw = False
        for k, v in kw.items():
            if k in ("text", "state", "command", "padx", "pady", "fg", "font", "disabledforeground", "radius",
                     "minwidth"):
                if k == "state":
                    v = str(v)
                self._o[k] = v
                redraw = True
            elif k == "bg" or k == "background":
                self._o["bg"] = v
                self._o["activebackground"] = _hover(v)
                self._o["press"] = _press(v)
                redraw = True
            elif k == "activebackground":
                self._o["activebackground"] = v
                redraw = True
            elif k == "highlightbackground":
                rest["bg"] = v
                redraw = True
            elif k in ("activeforeground", "relief", "bd", "borderwidth", "highlightthickness", "highlightcolor"):
                continue  # 그리는 방식이 달라 쓰지 않음
            else:
                rest[k] = v
        if rest:
            super().configure(**rest)
        if "state" in kw:
            super().configure(cursor="" if self._o["state"] == "disabled" else "hand2",
                              takefocus=0 if self._o["state"] == "disabled" else 1)
        if redraw:
            self._draw()

    config = configure

    def cget(self, key):
        if key in ("text", "state", "command", "padx", "pady", "fg", "font", "disabledforeground", "radius"):
            return self._o[key]
        if key in ("bg", "background"):
            return self._o["bg"]
        if key == "activebackground":
            return self._o["activebackground"]
        if key == "highlightbackground":
            return super().cget("bg")
        return super().cget(key)

    __getitem__ = cget

    def __setitem__(self, key, value):
        self.configure(**{key: value})

    def invoke(self):
        if self._o["state"] != "disabled" and self._o["command"]:
            return self._o["command"]()

    # 그리기
    def _fill(self):
        o = self._o
        if o["state"] == "disabled":
            return o["disabledbackground"] or _shade(o["bg"], 0.8)
        if self._down:
            return o["press"]
        if self._hover:
            return o["activebackground"]
        return o["bg"]

    def _draw(self):
        o = self._o
        f = _font(o["font"], self)
        text = str(o["text"])
        tw = max(_measure(f, line) for line in (text.split("\n") or [""]))
        lines = max(1, text.count("\n") + 1)
        w = max(int(o["minwidth"]), tw + 2 * int(o["padx"]))
        h = _linespace(f) * lines + 2 * int(o["pady"])
        if self._size != (w, h):
            super().configure(width=w, height=h)
            self._size = (w, h)
        self.delete("all")
        outline = FOCUS if self._focus else o.get("outline")
        draw_round(self, 0, 0, w, h, int(o["radius"]), self._fill(), outline)
        fg = o["disabledforeground"] if o["state"] == "disabled" else o["fg"]
        self.create_text(w // 2, h // 2 + (1 if self._down else 0), text=text, fill=fg, font=o["font"],
                         justify="center")

    def _on_enter(self, _e=None):
        if self._o["state"] != "disabled":
            self._hover = True
            self._draw()

    def _on_leave(self, _e=None):
        self._hover = self._down = False
        self._draw()

    def _on_press(self, _e=None):
        if self._o["state"] != "disabled":
            self._down = True
            self._draw()

    def _on_release(self, e=None):
        was = self._down
        self._down = False
        self._draw()
        if was and e is not None and 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height():
            self.invoke()

    def _on_focus(self, _e=None):
        self._focus = True
        self._draw()

    def _on_blur(self, _e=None):
        self._focus = False
        self._draw()


def _is_light(color):
    try:
        r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
        return (0.299 * r + 0.587 * g + 0.114 * b) / 255 > 0.6
    except Exception:
        return False


def _hover(color):
    """마우스를 올렸을 때 색: 어두운 바탕은 밝게, 밝은 바탕은 조금 어둡게 (밝은 테마에서도 티 나게)."""
    return _shade(color, 0.94) if _is_light(color) else _shade(color, 1.15)


def _press(color):
    return _shade(color, 0.88) if _is_light(color) else _shade(color, 0.85)


def _shade(color, k):
    """색을 밝게(k>1)/어둡게(k<1)."""
    if not (isinstance(color, str) and color.startswith("#") and len(color) == 7):
        return color
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    if k >= 1:
        r, g, b = (int(c + (255 - c) * (k - 1)) for c in (r, g, b))
    else:
        r, g, b = (int(c * k) for c in (r, g, b))
    return "#%02x%02x%02x" % (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))


# ---------- 드롭다운 (ttk.Combobox 대체) ----------
class Dropdown(RoundButton):
    """값 하나를 고르는 둥근 버튼 + 메뉴. get/set/current/config(values,state)와
    <<ComboboxSelected>>를 ttk.Combobox처럼 쓴다."""

    def __init__(self, parent, values=(), *, labels=None, menu_font=None, minwidth_chars=None, **kw):
        self._values = list(values)
        self._labels = dict(labels or {})
        self._value = self._values[0] if self._values else ""
        self._menu_font = menu_font
        self._mw_chars = minwidth_chars
        kw.setdefault("padx", 11)
        super().__init__(parent, text="", command=self._open, **kw)
        self.bind("<Up>", lambda e: (self._step(-1), "break")[1], add="+")
        self.bind("<Down>", lambda e: (self._step(1), "break")[1], add="+")
        self._refresh()

    def _label(self, v):
        return str(self._labels.get(v, v))

    def _refresh(self):
        f = _font(self._o["font"], self)
        widest = max([_measure(f, self._label(v)) for v in self._values] or [0])
        if self._mw_chars:
            widest = max(widest, _measure(f, "0" * self._mw_chars))
        self._o["minwidth"] = widest + 2 * int(self._o["padx"]) + _measure(f, "  ▾")
        self._o["text"] = f"{self._label(self._value)}  ▾"
        self._draw()

    def _step(self, d):
        if self._o["state"] == "disabled" or not self._values:
            return
        i = self._values.index(self._value) if self._value in self._values else 0
        self._choose(self._values[(i + d) % len(self._values)])

    def _choose(self, v):
        self._value = v
        self._refresh()
        self.event_generate("<<ComboboxSelected>>")

    def _open(self):
        if not self._values:
            return
        m = tk.Menu(self, tearoff=0, font=self._menu_font or self._o["font"])
        var = tk.StringVar(master=self, value=self._value)
        for v in self._values:
            m.add_radiobutton(label=self._label(v), value=v, variable=var, command=lambda x=v: self._choose(x))
        try:
            m.tk_popup(self.winfo_rootx(), self.winfo_rooty() + self.winfo_height() + 2)
        finally:
            m.grab_release()

    # Combobox 호환
    def get(self):
        return self._value

    def set(self, v):
        self._value = v
        self._refresh()

    def current(self, i=None):
        if i is None:
            return self._values.index(self._value) if self._value in self._values else -1
        self.set(self._values[i])

    def configure(self, cnf=None, **kw):
        if cnf:
            kw.update(cnf)
        if "values" in kw:
            self._values = list(kw.pop("values"))
            if self._value not in self._values and self._values:
                self._value = self._values[0]
            self._refresh()
        if "labels" in kw:
            self._labels = dict(kw.pop("labels") or {})
            self._refresh()
        if "state" in kw:
            kw["state"] = "disabled" if str(kw["state"]) == "disabled" else "normal"
        for k in ("width", "style", "textvariable", "exportselection", "justify"):
            kw.pop(k, None)
        if kw:
            super().configure(**kw)

    config = configure

    def cget(self, key):
        if key == "values":
            return tuple(self._values)
        if key == "state":
            return "disabled" if self._o["state"] == "disabled" else "readonly"
        return super().cget(key)

    __getitem__ = cget


# ---------- 체크박스 ----------
class CheckBox(tk.Canvas):
    """둥근 네모 체크박스 + 글자. variable(BooleanVar)·command·config(state/text)."""

    def __init__(self, parent, text="", variable=None, command=None, *, font=("TkDefaultFont", 10),
                 fg="#ececf3", bg=None, box="#2a2a37", border="#4a4a5e", accent="#6c5ce7",
                 disabledforeground="#8e8ea6"):
        pbg = bg or parent.cget("bg")
        super().__init__(parent, highlightthickness=0, bd=0, bg=pbg, takefocus=1, cursor="hand2")
        self._var = variable if variable is not None else tk.BooleanVar(master=self)
        self._o = {"text": text, "command": command, "state": "normal", "font": font, "fg": fg, "box": box,
                   "border": border, "accent": accent, "disabledforeground": disabledforeground}
        self._hover = self._focus = False
        self._trace = self._var.trace_add("write", lambda *_: self._draw())
        self.bind("<Destroy>", lambda e: self._untrace() if e.widget is self else None, add="+")
        for seq, fn in (("<Enter>", lambda e: self._set("_hover", True)), ("<Leave>", lambda e: self._set("_hover", False)),
                        ("<ButtonRelease-1>", lambda e: self.invoke()),
                        ("<FocusIn>", lambda e: self._set("_focus", True)), ("<FocusOut>", lambda e: self._set("_focus", False)),
                        ("<KeyPress-space>", lambda e: (self.invoke(), "break")[1]),
                        ("<Return>", lambda e: (self.invoke(), "break")[1])):
            self.bind(seq, fn, add="+")
        self._draw()

    def _untrace(self):
        try:
            self._var.trace_remove("write", self._trace)
        except Exception:
            pass

    def _set(self, k, v):
        setattr(self, k, v)
        self._draw()

    def invoke(self):
        if self._o["state"] == "disabled":
            return
        self._var.set(not bool(self._var.get()))
        if self._o["command"]:
            self._o["command"]()

    def _draw(self):
        o = self._o
        f = _font(o["font"], self)
        lh = _linespace(f)
        s = max(14, int(lh * 0.82))
        w = s + 8 + _measure(f, str(o["text"])) + 4
        h = max(lh, s) + 6
        super().configure(width=w, height=h)
        self.delete("all")
        on = bool(self._var.get())
        dis = o["state"] == "disabled"
        y0 = (h - s) // 2
        fill = (_shade(o["accent"], 0.7) if dis else o["accent"]) if on else (
            _hover(o["box"]) if self._hover and not dis else o["box"])
        outline = FOCUS if self._focus else (None if on else o["border"])
        draw_round(self, 1, y0, s, s, 4, fill, outline)
        if on:
            self.create_line(1 + s * 0.24, y0 + s * 0.52, 1 + s * 0.43, y0 + s * 0.72, 1 + s * 0.78, y0 + s * 0.30,
                             fill="white", width=2, capstyle="round", joinstyle="round")
        self.create_text(s + 9, h // 2, text=o["text"], anchor="w", font=o["font"],
                         fill=o["disabledforeground"] if dis else o["fg"])

    def configure(self, cnf=None, **kw):
        if cnf:
            kw.update(cnf)
        if not kw:
            return super().configure()
        for k in ("text", "command", "font", "fg"):
            if k in kw:
                self._o[k] = kw.pop(k)
        if "state" in kw:
            self._o["state"] = "disabled" if str(kw.pop("state")) == "disabled" else "normal"
            super().configure(cursor="" if self._o["state"] == "disabled" else "hand2")
        if "variable" in kw:
            self._untrace()
            self._var = kw.pop("variable")
            self._trace = self._var.trace_add("write", lambda *_: self._draw())
        kw.pop("style", None)
        if kw:
            super().configure(**kw)
        self._draw()

    config = configure

    def cget(self, key):
        if key in ("text", "command", "state", "font", "fg"):
            return self._o[key]
        return super().cget(key)

    def state(self, spec=None):
        """ttk 호환: state(["disabled"]) / state(["!disabled"])."""
        if spec:
            for s in spec:
                if s == "disabled":
                    self.configure(state="disabled")
                elif s == "!disabled":
                    self.configure(state="normal")
        return ("disabled",) if self._o["state"] == "disabled" else ()


# ---------- 크롬식 탭 ----------
class TabBar(tk.Canvas):
    """크롬 탭처럼: 고른 탭만 아래 판(panel)과 같은 색으로 이어지고 글자가 진해진다.
    나머지 탭은 흐린 글자, 탭 사이 얇은 구분선, 마우스를 올리면 살짝 밝아진다. 개수는 작은 알약."""

    def __init__(self, parent, tabs, on_select, *, font, font_sel, panel, fg, muted, hover, border, accent,
                 pill="#33334a", bg=None, radius=9, padx=16, pady=9):
        super().__init__(parent, highlightthickness=0, bd=0, bg=bg or parent.cget("bg"), takefocus=1)
        self._tabs = list(tabs)
        self._sel = self._tabs[0][0]
        self._counts = {}
        self._hover = None
        self._focus = False
        self._cb = on_select
        self._st = {"font": font, "font_sel": font_sel, "panel": panel, "fg": fg, "muted": muted, "hover": hover,
                    "border": border, "accent": accent, "pill": pill, "radius": radius, "padx": padx, "pady": pady}
        self._hit = []
        self.bind("<Motion>", self._on_motion, add="+")
        self.bind("<Leave>", lambda e: self._set_hover(None), add="+")
        self.bind("<ButtonRelease-1>", self._on_click, add="+")
        self.bind("<FocusIn>", lambda e: self._set_focus(True), add="+")
        self.bind("<FocusOut>", lambda e: self._set_focus(False), add="+")
        self.bind("<Left>", lambda e: (self._step(-1), "break")[1], add="+")
        self.bind("<Right>", lambda e: (self._step(1), "break")[1], add="+")
        self._draw()

    def keys(self):
        return [k for k, _ in self._tabs]

    def select(self, key, notify=False):
        if key in self.keys():
            self._sel = key
            self._draw()
            if notify and self._cb:
                self._cb(key)

    def selected(self):
        return self._sel

    def set_counts(self, counts):
        if counts != self._counts:
            self._counts = dict(counts or {})
            self._draw()

    def _step(self, d):
        ks = self.keys()
        self.select(ks[(ks.index(self._sel) + d) % len(ks)], notify=True)

    def _set_hover(self, k):
        if k != self._hover:
            self._hover = k
            self._draw()

    def _set_focus(self, v):
        self._focus = v
        self._draw()

    def _on_motion(self, e):
        for x1, x2, k in self._hit:
            if x1 <= e.x < x2:
                self.configure(cursor="hand2")
                return self._set_hover(k)
        self.configure(cursor="")
        self._set_hover(None)

    def _on_click(self, e):
        for x1, x2, k in self._hit:
            if x1 <= e.x < x2:
                self.focus_set()
                return self.select(k, notify=True)

    def _draw(self):
        st = self._st
        f, fs = _font(st["font"], self), _font(st["font_sel"], self)
        lh = max(_linespace(f), _linespace(fs))
        h = lh + 2 * st["pady"]
        self.delete("all")
        self._hit = []
        x = 0
        geo = []
        for k, label in self._tabs:
            sel = k == self._sel
            tw = _measure(fs if sel else f, label)
            n = self._counts.get(k)
            pw = (_measure(f, str(n)) + 12) if n else 0
            w = tw + 2 * st["padx"] + (pw + 7 if pw else 0)
            geo.append((k, label, x, w, sel, n, pw, tw))
            x += w
        total = x
        super().configure(width=total, height=h)
        sel_i = [g[4] for g in geo].index(True) if any(g[4] for g in geo) else -1
        for i, (k, label, x, w, sel, n, pw, tw) in enumerate(geo):
            if sel:
                draw_round(self, x, 0, w, h, st["radius"], st["panel"], top_only=True)
                self.create_rectangle(x + st["radius"], 0, x + w - st["radius"], 2, fill=st["accent"], width=0)
            elif self._hover == k:
                draw_round(self, x + 3, 4, w - 6, h - 4, st["radius"], st["hover"], top_only=True)
            tx = x + st["padx"]
            self.create_text(tx, h // 2 + 1, text=label, anchor="w", font=st["font_sel"] if sel else st["font"],
                             fill=st["fg"] if sel else st["muted"])
            if n:
                px = tx + tw + 7
                ph = _linespace(f) - 2
                draw_round(self, px, (h - ph) // 2 + 1, pw, ph, ph // 2, st["accent"] if sel else st["pill"])
                self.create_text(px + pw // 2, h // 2 + 1, text=str(n), font=st["font"], fill="white" if sel else st["fg"])
            # 구분선: 고른 탭과 그 바로 앞 탭 사이에는 긋지 않는다(크롬처럼)
            if i < len(geo) - 1 and not sel and i + 1 != sel_i and self._hover not in (k, geo[i + 1][0]):
                self.create_line(x + w, h * 0.3, x + w, h * 0.72, fill=st["border"])
            if sel and self._focus:
                draw_round(self, x + 2, 3, w - 4, h - 3, st["radius"] - 2, st["panel"], outline=FOCUS, top_only=True)
                self.create_text(tx, h // 2 + 1, text=label, anchor="w", font=st["font_sel"], fill=st["fg"])
            self._hit.append((x, x + w, k))


# ---------- 세그먼트 전환 (영상 / 음악) ----------
class Segmented(tk.Canvas):
    def __init__(self, parent, items, on_select, *, font, track, fg, muted, accent, bg=None, radius=9, padx=18, pady=7):
        super().__init__(parent, highlightthickness=0, bd=0, bg=bg or parent.cget("bg"), takefocus=1, cursor="hand2")
        self._items = list(items)
        self._sel = self._items[0][0]
        self._cb = on_select
        self._st = {"font": font, "track": track, "fg": fg, "muted": muted, "accent": accent, "radius": radius,
                    "padx": padx, "pady": pady}
        self._focus = False
        self._hit = []
        self.bind("<ButtonRelease-1>", self._on_click, add="+")
        self.bind("<FocusIn>", lambda e: (setattr(self, "_focus", True), self._draw()), add="+")
        self.bind("<FocusOut>", lambda e: (setattr(self, "_focus", False), self._draw()), add="+")
        for seq, d in (("<Left>", -1), ("<Right>", 1)):
            self.bind(seq, lambda e, d=d: (self._step(d), "break")[1], add="+")
        self._draw()

    def get(self):
        return self._sel

    def select(self, key, notify=False):
        if key in [k for k, _ in self._items]:
            self._sel = key
            self._draw()
            if notify and self._cb:
                self._cb(key)

    def _step(self, d):
        ks = [k for k, _ in self._items]
        self.select(ks[(ks.index(self._sel) + d) % len(ks)], notify=True)

    def _on_click(self, e):
        for x1, x2, k in self._hit:
            if x1 <= e.x < x2:
                self.focus_set()
                return self.select(k, notify=True)

    def _draw(self):
        st = self._st
        f = _font(st["font"], self)
        h = _linespace(f) + 2 * st["pady"] + 6
        ws = [_measure(f, lbl) + 2 * st["padx"] for _, lbl in self._items]
        w = sum(ws) + 6
        super().configure(width=w, height=h)
        self.delete("all")
        draw_round(self, 0, 0, w, h, st["radius"] + 2, st["track"], FOCUS if self._focus else None)
        self._hit = []
        x = 3
        for (k, lbl), sw in zip(self._items, ws):
            sel = k == self._sel
            if sel:
                draw_round(self, x, 3, sw, h - 6, st["radius"], st["accent"])
            self.create_text(x + sw // 2, h // 2, text=lbl, font=st["font"], fill="white" if sel else st["muted"])
            self._hit.append((x, x + sw, k))
            x += sw


# ---------- 얇은 진행 막대 ----------
class ThinBar(tk.Canvas):
    """하단 상태줄용 얇은 진행 막대 (ttk 막대는 테마에 따라 두껍게 그려진다). bar["value"]=n 호환."""
    def __init__(self, parent, track="#2b2b38", fill="#8f7ff5", height=4, maximum=100, **kw):
        bg = kw.pop("bg", None) or parent.cget("bg")
        super().__init__(parent, height=height, bg=bg, highlightthickness=0, bd=0, **kw)
        self._track, self._fill, self._max, self._v, self._h = track, fill, float(maximum), 0.0, height
        self.bind("<Configure>", lambda e: self._draw())

    def __setitem__(self, key, value):
        if key == "value":
            self.set(value)
        else:
            super().__setitem__(key, value)

    def __getitem__(self, key):
        return self._v if key == "value" else super().__getitem__(key)

    def set(self, value):
        try:
            v = max(0.0, min(self._max, float(value)))
        except (TypeError, ValueError):
            v = 0.0
        if v != self._v:
            self._v = v
            self._draw()

    def _draw(self):
        self.delete("all")
        w, h = max(1, self.winfo_width()), self._h
        r = h / 2
        self.create_rectangle(0, 0, w, h, fill=self._track, width=0)
        fw = int(w * self._v / self._max) if self._max else 0
        if fw > 0:
            self.create_rectangle(0, 0, fw, h, fill=self._fill, width=0)
