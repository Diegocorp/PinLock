"""PinLock's look: a Windows 11 style ttk theme, light or dark like Windows.

Everything is drawn here with Pillow (rounded buttons, text fields, toggle
switches, radio buttons, cards and tabs), so no image files or extra
packages are needed. When Windows switches between light and dark mode,
follow_system() redraws the images in place and every open window follows.
"""

from __future__ import annotations

import base64
import ctypes
import io
import os
import tkinter as tk
import tkinter.font as tkfont
import winreg
from dataclasses import dataclass, replace
from tkinter import ttk
from typing import Callable

THEME_NAME = "pinlock"


@dataclass(frozen=True)
class Palette:
    dark: bool
    surface: str  # window / dialog body
    footer: str  # the band with the buttons at the bottom of a dialog
    card_border: str
    text: str
    text2: str  # secondary text
    hint: str
    accent: str
    accent_hover: str
    accent_pressed: str
    on_accent: str
    control: str  # button face
    control_hover: str
    control_pressed: str
    control_border: str
    control_border_bottom: str
    field: str
    field_hover: str
    field_focus: str
    field_border: str
    field_line: str  # the line under a text field
    disabled: str  # disabled text
    disabled_fill: str
    select: str  # selected list row
    hover_row: str
    thumb: str  # scrollbar
    error: str
    warn: str
    success: str
    cover: str  # the lock screen behind the PIN card
    cover_text: str
    cover_text2: str


LIGHT = Palette(
    dark=False, surface="#ffffff", footer="#f3f3f3", card_border="#e5e5e5",
    text="#1b1b1b", text2="#5d5d5d", hint="#6b6b6b",
    accent="#005fb8", accent_hover="#196ebf", accent_pressed="#3380c6", on_accent="#ffffff",
    control="#fbfbfb", control_hover="#f5f5f5", control_pressed="#f0f0f0",
    control_border="#e0e0e0", control_border_bottom="#c4c4c4",
    field="#fbfbfb", field_hover="#f6f6f6", field_focus="#ffffff", field_border="#e0e0e0",
    field_line="#8a8a8a", disabled="#a0a0a0", disabled_fill="#f5f5f5",
    select="#e1ebf7", hover_row="#f2f2f2", thumb="#c2c2c2",
    error="#c42b1c", warn="#9d5d00", success="#0f7b0f",
    cover="#0d1117", cover_text="#ffffff", cover_text2="#b8bcc6",
)

DARK = Palette(
    dark=True, surface="#2b2b2b", footer="#202020", card_border="#3c3c3c",
    text="#ffffff", text2="#c9c9c9", hint="#a6a6a6",
    accent="#4cc2ff", accent_hover="#48b1e8", accent_pressed="#42a1d2", on_accent="#000000",
    control="#373737", control_hover="#3d3d3d", control_pressed="#323232",
    control_border="#434343", control_border_bottom="#4a4a4a",
    field="#323232", field_hover="#383838", field_focus="#1f1f1f", field_border="#424242",
    field_line="#9a9a9a", disabled="#7a7a7a", disabled_fill="#333333",
    select="#36414f", hover_row="#333333", thumb="#5a5a5a",
    error="#ff99a4", warn="#fce100", success="#6ccb5f",
    cover="#0d1117", cover_text="#ffffff", cover_text2="#b8bcc6",
)

# Segoe Fluent Icons (Windows 11) / Segoe MDL2 Assets (Windows 10) code points.
ICONS = {"add": "\ue710", "edit": "\ue70f", "delete": "\ue74d", "refresh": "\ue72c",
         "folder": "\ue8b7", "lock": "\ue72e", "warning": "\ue7ba", "shield": "\uea18",
         "apps": "\ue71d", "clock": "\ue823", "key": "\ue8d7"}
_ICON_FONTS = ("SegoeIcons.ttf", "segmdl2.ttf")

SS = 4  # supersampling for smooth edges


def system_dark() -> bool:
    """Is Windows set to dark mode for apps?"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _mix(a: str, b: str, t: float) -> str:
    """*a* moved a fraction *t* towards *b*."""
    return _hex(tuple(round(x + (y - x) * t) for x, y in zip(_rgb(a), _rgb(b))))


def _luminance(color: str) -> float:
    def lin(c: int) -> float:
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = _rgb(color)
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def system_accent(dark: bool) -> str | None:
    """Windows' accent colour, in the shade Windows 11 uses for buttons in
    this mode (lighter in dark mode, darker in light mode)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent") as key:
            data = winreg.QueryValueEx(key, "AccentPalette")[0]
    except OSError:
        return None
    if not isinstance(data, bytes) or len(data) < 32:
        return None
    # Light3, Light2, Light1, Accent, Dark1, Dark2, Dark3 (RGBA each)
    i = 1 if dark else 4
    return _hex((data[i * 4], data[i * 4 + 1], data[i * 4 + 2]))


def build_palette(dark: bool, accent: str | None = None) -> Palette:
    base = DARK if dark else LIGHT
    if not accent:
        return base
    # Like Windows 11: a light accent with black text in dark mode, a dark
    # accent with white text in light mode (unless the colour is extreme).
    on = "#000000" if dark else "#ffffff"
    if dark and _luminance(accent) < 0.12:
        on = "#ffffff"
    elif not dark and _luminance(accent) > 0.5:
        on = "#000000"
    toward = base.surface
    return replace(base, accent=accent, accent_hover=_mix(accent, toward, 0.10),
                   accent_pressed=_mix(accent, toward, 0.20), on_accent=on,
                   select=_mix(base.surface, accent, 0.16 if dark else 0.12))


def _rounded(w: int, h: int, r: float, fill: str, *, border: str | None = None,
             bw: float = 1, bottom: str | None = None, bottom_w: float = 1,
             corner: str | None = None, ring: str | None = None, ring_w: float = 0) -> object:
    """A rounded rectangle image (w x h px), drawn at SS x and scaled down."""
    from PIL import Image, ImageDraw

    W, H, R = w * SS, h * SS, r * SS
    base = Image.new("RGBA", (W, H), corner or (0, 0, 0, 0))
    shape = Image.new("L", (W, H), 0)
    ImageDraw.Draw(shape).rounded_rectangle((0, 0, W - 1, H - 1), R, fill=255)
    layer = Image.new("RGBA", (W, H), border or fill)
    d = ImageDraw.Draw(layer)
    inset = bw * SS if border else 0
    d.rounded_rectangle((inset, inset, W - 1 - inset, H - 1 - inset), max(0, R - inset), fill=fill)
    if bottom:
        d.rectangle((0, H - bottom_w * SS, W, H), fill=bottom)
    if ring:
        rw = ring_w * SS
        d.rounded_rectangle((rw / 2, rw / 2, W - 1 - rw / 2, H - 1 - rw / 2), R, outline=ring,
                            width=int(rw))
    base.paste(layer, (0, 0), shape)
    return base.resize((w, h), Image.LANCZOS)


def _switch(w: int, h: int, *, on: bool, p: Palette, hover: bool = False,
            disabled: bool = False) -> object:
    from PIL import Image, ImageDraw

    W, H = w * SS, h * SS
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    if on:
        fill = p.disabled if disabled else (p.accent_hover if hover else p.accent)
        d.rounded_rectangle((0, 0, W - 1, H - 1), H / 2, fill=fill)
        knob = p.disabled_fill if disabled else p.on_accent
        k = H * 0.30
        cx = W - H / 2
    else:
        line = p.disabled if disabled else p.text2
        d.rounded_rectangle((0, 0, W - 1, H - 1), H / 2,
                            fill=(p.field_hover if hover else p.field), outline=line, width=SS)
        knob = line
        k = H * (0.27 if hover else 0.23)
        cx = H / 2
    cy = H / 2
    d.ellipse((cx - k, cy - k, cx + k, cy + k), fill=knob)
    return im.resize((w, h), Image.LANCZOS)


def _radio(s: int, *, on: bool, p: Palette, hover: bool = False,
           disabled: bool = False) -> object:
    from PIL import Image, ImageDraw

    S = s * SS
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    if on:
        fill = p.disabled if disabled else (p.accent_hover if hover else p.accent)
        d.ellipse((0, 0, S - 1, S - 1), fill=fill)
        k = S * (0.24 if hover else 0.21)
        c = S / 2
        d.ellipse((c - k, c - k, c + k, c + k), fill=p.on_accent if not disabled else p.disabled_fill)
    else:
        line = p.disabled if disabled else p.text2
        d.ellipse((0, 0, S - 1, S - 1), fill=(p.field_hover if hover else p.field),
                  outline=line, width=SS)
    return im.resize((s, s), Image.LANCZOS)


def _tab(w: int, h: int, *, p: Palette, selected: bool, hover: bool) -> object:
    from PIL import Image, ImageDraw

    W, H = w * SS, h * SS
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    if hover and not selected:
        d.rounded_rectangle((0, 0, W - 1, H - 1), 4 * SS, fill=p.hover_row)
    if selected:
        bar_h = 3 * SS
        d.rounded_rectangle((2 * SS, H - bar_h - SS, W - 1 - 2 * SS, H - SS), bar_h / 2,
                            fill=p.accent)
    return im.resize((w, h), Image.LANCZOS)


def _glyph(char: str, size: int, color: str) -> object | None:
    from PIL import Image, ImageDraw, ImageFont

    for name in _ICON_FONTS:
        path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", name)
        if os.path.isfile(path):
            break
    else:
        return None
    font = ImageFont.truetype(path, size * SS)
    im = Image.new("RGBA", (size * SS, size * SS), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((size * SS / 2, size * SS / 2), char, font=font, fill=color,
                            anchor="mm")
    return im.resize((size, size), Image.LANCZOS)


def _png(img: object) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")  # type: ignore[attr-defined]
    return base64.b64encode(buf.getvalue()).decode("ascii")


_dwm = None


def dark_title_bar(win: tk.Misc, dark: bool) -> None:
    """Ask Windows for a dark (or light) title bar on *win*."""
    global _dwm
    try:
        if _dwm is None:
            _dwm = ctypes.WinDLL("dwmapi")
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        value = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (newer, older builds)
            if _dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value),
                                          ctypes.sizeof(value)) == 0:
                break
    except (OSError, AttributeError, tk.TclError):
        pass


class Theme:
    """The theme of one Tk root. Create it once, then call follow_system()
    now and then (it only redraws when Windows changed mode)."""

    def __init__(self, root: tk.Tk, dark: bool | None = None) -> None:
        self.root = root
        self.style = ttk.Style(root)
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        self._forced = dark
        self.palette = self._system_palette()
        self._images: dict[str, tk.PhotoImage] = {}
        self._font_objects: list[tkfont.Font] = []  # (a named font dies with its object)
        self._windows: list[tuple[tk.Misc, Callable[[], None] | None]] = []
        self._fonts()
        self._create()
        self._configure()

    # -- sizes ------------------------------------------------------------------
    def px(self, value: float) -> int:
        return max(1, round(value * self.scale))

    # -- fonts ------------------------------------------------------------------
    def _fonts(self) -> None:
        families = set(tkfont.families(self.root))

        def first(*names: str) -> str:
            return next((n for n in names if n in families), "Segoe UI")

        text = first("Segoe UI Variable Text", "Segoe UI")
        strong = first("Segoe UI Variable Text Semibold", "Segoe UI Semibold")
        display = first("Segoe UI Variable Display Semib", "Segoe UI Semibold")
        light = first("Segoe UI Variable Display Light", "Segoe UI Light")
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
                     "TkCaptionFont", "TkTooltipFont"):
            try:
                tkfont.nametofont(name, root=self.root).configure(family=text, size=10)
            except tk.TclError:
                pass
        specs = {
            "PinLockBody": (text, 10, "normal"),
            "PinLockBodyStrong": (strong, 10, "normal"),
            "PinLockCaption": (text, 9, "normal"),
            "PinLockSection": (strong, 12, "normal"),
            "PinLockTitle": (display, 18, "normal"),
            "PinLockPin": (text, 16, "normal"),
            "PinLockClock": (light, 64, "normal"),
            "PinLockDate": (text, 16, "normal"),
        }
        for name, (family, size, weight) in specs.items():
            if name in tkfont.names(self.root):
                tkfont.nametofont(name, root=self.root).configure(
                    family=family, size=size, weight=weight)
            else:
                self._font_objects.append(
                    tkfont.Font(self.root, name=name, family=family, size=size, weight=weight))

    # -- images -----------------------------------------------------------------
    def _image(self, name: str, img: object) -> tk.PhotoImage:
        data = _png(img)
        photo = self._images.get(name)
        if photo is None:
            photo = tk.PhotoImage(master=self.root, name=f"pinlock_{name}", data=data)
            self._images[name] = photo
        else:
            photo.configure(data=data)  # widgets using it redraw by themselves
        return photo

    def _draw(self) -> dict[str, object]:
        p, px = self.palette, self.px
        # Big source images: ttk tiles an element image's middle to fill the
        # widget, and every tile is an alpha blend - a 22 px image meant
        # thousands of them per card. Wide, control-height images need one or
        # two tiles. (The elements' minimum size is set separately.)
        w, b, r = px(320), px(26), px(4)
        btn = dict(bw=1, bottom_w=1)
        imgs: dict[str, object] = {
            "btn": _rounded(w, b, r, p.control, border=p.control_border,
                            bottom=p.control_border_bottom, **btn),
            "btn_hover": _rounded(w, b, r, p.control_hover, border=p.control_border,
                                  bottom=p.control_border_bottom, **btn),
            "btn_pressed": _rounded(w, b, r, p.control_pressed, border=p.control_border),
            "btn_disabled": _rounded(w, b, r, p.disabled_fill, border=p.control_border),
            "btn_focus": _rounded(w, b, r, p.control, border=p.control_border,
                                  ring=p.text, ring_w=px(2)),
            "acc": _rounded(w, b, r, p.accent, border=p.accent),
            "acc_hover": _rounded(w, b, r, p.accent_hover, border=p.accent_hover),
            "acc_pressed": _rounded(w, b, r, p.accent_pressed, border=p.accent_pressed),
            "acc_disabled": _rounded(w, b, r, p.disabled_fill, border=p.control_border),
            "acc_focus": _rounded(w, b, r, p.accent, border=p.accent, ring=p.text,
                                  ring_w=px(2)),
            "field": _rounded(w, b, r, p.field, border=p.field_border, bottom=p.field_line),
            "field_hover": _rounded(w, b, r, p.field_hover, border=p.field_border,
                                    bottom=p.field_line),
            "field_focus": _rounded(w, b, r, p.field_focus, border=p.field_border,
                                    bottom=p.accent, bottom_w=px(2)),
            "field_disabled": _rounded(w, b, r, p.disabled_fill, border=p.field_border),
            "card": _rounded(px(480), px(480), px(8), p.surface, border=p.card_border),
            "panel": _rounded(px(480), px(480), px(10), p.surface, border=p.card_border,
                              corner=p.cover),
            "tab": _tab(px(240), px(36), p=p, selected=False, hover=False),
            "tab_hover": _tab(px(240), px(36), p=p, selected=False, hover=True),
            "tab_selected": _tab(px(240), px(36), p=p, selected=True, hover=False),
        }
        sw, sh = px(40), px(20)
        for state, kw in {"off": {}, "off_hover": {"hover": True},
                          "off_disabled": {"disabled": True}}.items():
            imgs[f"switch_{state}"] = _switch(sw, sh, on=False, p=p, **kw)
            imgs[f"radio_{state}"] = _radio(px(20), on=False, p=p, **kw)
        for state, kw in {"on": {}, "on_hover": {"hover": True},
                          "on_disabled": {"disabled": True}}.items():
            imgs[f"switch_{state}"] = _switch(sw, sh, on=True, p=p, **kw)
            imgs[f"radio_{state}"] = _radio(px(20), on=True, p=p, **kw)
        for name, char in ICONS.items():
            glyph = _glyph(char, px(16), p.text)
            if glyph is not None:
                imgs[f"icon_{name}"] = glyph
            glyph = _glyph(char, px(16), p.on_accent)
            if glyph is not None:
                imgs[f"icon_{name}_on_accent"] = glyph
        warn = _glyph(ICONS["warning"], px(14), p.warn)
        if warn is not None:
            imgs["icon_warning_small"] = warn
        from .ui import make_icon  # (ui imports this module)
        imgs["logo"] = make_icon(px(40))
        imgs["logo_large"] = make_icon(px(64))
        return imgs

    def image(self, name: str) -> tk.PhotoImage | str:
        """A themed image by name ("icon_add", "logo", ...), or "" if missing."""
        return self._images.get(name, "")

    # -- ttk elements and styles ----------------------------------------------------
    def _create(self) -> None:
        imgs = {k: self._image(k, v) for k, v in self._draw().items()}
        st = self.style
        if THEME_NAME not in st.theme_names():
            st.theme_create(THEME_NAME, parent="clam")
        st.theme_use(THEME_NAME)
        bb = self.px(6)

        def element(name: str, base: str, *states: tuple[str, str], border: int = bb,
                    sticky: str = "nsew", **kw: object) -> None:
            if name in st.element_names():
                return  # images are updated in place
            spec = [imgs[base]] + [(state, imgs[img]) for state, img in states]
            if border:  # stretchable: as small as its corners, not the (big) image
                kw.setdefault("width", 2 * border)
                kw.setdefault("height", 2 * border)
            st.element_create(name, "image", *spec, border=border, sticky=sticky, **kw)

        element("PL.Button.border", "btn", ("disabled", "btn_disabled"),
                ("pressed", "btn_pressed"), ("active", "btn_hover"), ("focus", "btn_focus"))
        element("PL.Accent.border", "acc", ("disabled", "acc_disabled"),
                ("pressed", "acc_pressed"), ("active", "acc_hover"), ("focus", "acc_focus"))
        element("PL.Field", "field", ("disabled", "field_disabled"), ("focus", "field_focus"),
                ("hover", "field_hover"))
        element("PL.Card", "card", border=self.px(9))
        element("PL.Panel", "panel", border=self.px(12))
        element("PL.Tab", "tab", ("selected", "tab_selected"), ("active", "tab_hover"),
                border=self.px(6))
        element("PL.Switch", "switch_off",
                ("disabled selected", "switch_on_disabled"), ("disabled", "switch_off_disabled"),
                ("active selected", "switch_on_hover"), ("selected", "switch_on"),
                ("active", "switch_off_hover"), border=0, sticky="")
        element("PL.Radio", "radio_off",
                ("disabled selected", "radio_on_disabled"), ("disabled", "radio_off_disabled"),
                ("active selected", "radio_on_hover"), ("selected", "radio_on"),
                ("active", "radio_off_hover"), border=0, sticky="")

        def button_layout(border: str) -> list:
            return [(border, {"sticky": "nsew", "children": [
                ("Button.padding", {"sticky": "nsew", "children": [
                    ("Button.label", {"sticky": "nsew"})]})]})]

        st.layout("TButton", button_layout("PL.Button.border"))
        st.layout("Accent.TButton", button_layout("PL.Accent.border"))
        st.layout("TEntry", [("PL.Field", {"sticky": "nsew", "children": [
            ("Entry.padding", {"sticky": "nsew", "children": [
                ("Entry.textarea", {"sticky": "nsew"})]})]})])
        st.layout("TSpinbox", [("PL.Field", {"sticky": "nsew", "children": [
            ("null", {"side": "right", "sticky": "ns", "children": [
                ("Spinbox.uparrow", {"side": "top", "sticky": "e"}),
                ("Spinbox.downarrow", {"side": "bottom", "sticky": "e"})]}),
            ("Spinbox.padding", {"sticky": "nsew", "children": [
                ("Spinbox.textarea", {"sticky": "nsew"})]})]})])
        st.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nsew", "children": [
            ("PL.Switch", {"side": "left", "sticky": ""}),
            ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
                ("Checkbutton.label", {"sticky": "nsew"})]})]})])
        st.layout("TRadiobutton", [("Radiobutton.padding", {"sticky": "nsew", "children": [
            ("PL.Radio", {"side": "left", "sticky": ""}),
            ("Radiobutton.focus", {"side": "left", "sticky": "w", "children": [
                ("Radiobutton.label", {"sticky": "nsew"})]})]})])
        st.layout("Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {
            "sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
        st.layout("Card.TFrame", [("PL.Card", {"sticky": "nsew"})])
        st.layout("Panel.TFrame", [("PL.Panel", {"sticky": "nsew"})])
        st.layout("TNotebook.Tab", [("PL.Tab", {"sticky": "nsew", "children": [
            ("Notebook.padding", {"side": "top", "sticky": "nsew", "children": [
                ("Notebook.label", {"side": "top", "sticky": ""})]})]})])

    def _configure(self) -> None:
        p, px, st = self.palette, self.px, self.style
        body, strong, caption = "PinLockBody", "PinLockBodyStrong", "PinLockCaption"
        st.configure(".", background=p.surface, foreground=p.text, font=body,
                     bordercolor=p.card_border, lightcolor=p.surface, darkcolor=p.surface,
                     troughcolor=p.surface, focuscolor=p.accent, selectbackground=p.accent,
                     selectforeground=p.on_accent, insertcolor=p.text, fieldbackground=p.field,
                     arrowcolor=p.text2)
        st.map(".", foreground=[("disabled", p.disabled)])
        st.configure("TFrame", background=p.surface)
        st.configure("Footer.TFrame", background=p.footer)
        st.configure("Card.TFrame", background=p.surface, padding=px(16))
        st.configure("Panel.TFrame", background=p.surface, padding=px(28))
        # Buttons
        st.configure("TButton", padding=(px(14), px(5)), anchor="center", width=-10,
                     foreground=p.text, background=p.surface, font=body)
        st.map("TButton", foreground=[("disabled", p.disabled), ("pressed", p.text2)])
        st.configure("Accent.TButton", foreground=p.on_accent, font=body)
        st.map("Accent.TButton", foreground=[("disabled", p.disabled),
                                             ("pressed", p.on_accent)])
        for name in ("Footer.TButton", "Footer.Accent.TButton"):
            st.configure(name, background=p.footer)
        st.configure("Icon.TButton", padding=(px(10), px(5)), width=-1)
        # Text fields
        for name in ("TEntry", "TSpinbox"):
            st.configure(name, padding=(px(10), px(6)), foreground=p.text,
                         fieldbackground=p.field, insertcolor=p.text, insertwidth=px(1))
            st.map(name, foreground=[("disabled", p.disabled)])
        st.configure("TSpinbox", arrowsize=px(12), background=p.field,
                     bordercolor=p.field, lightcolor=p.field, darkcolor=p.field)
        st.map("TSpinbox", background=[("active", p.field_hover)],
               arrowcolor=[("disabled", p.disabled), ("pressed", p.accent)])
        # Switches and radio buttons
        for name in ("TCheckbutton", "TRadiobutton"):
            st.configure(name, background=p.surface, foreground=p.text, padding=(0, px(4)),
                         focusthickness=0, font=body)
            st.map(name, background=[("active", p.surface)])
        st.configure("TCheckbutton", indicatormargin=0)
        st.configure("TLabel", background=p.surface, foreground=p.text, font=body)
        labels = {
            "Title.TLabel": dict(font="PinLockTitle"),
            "Section.TLabel": dict(font="PinLockSection"),
            "Strong.TLabel": dict(font=strong),
            "Subtitle.TLabel": dict(foreground=p.text2),
            "Hint.TLabel": dict(foreground=p.hint, font=caption),
            "Warn.TLabel": dict(foreground=p.warn, font=caption),
            "Error.TLabel": dict(foreground=p.error),
            "Caps.TLabel": dict(foreground=p.warn, font=caption),
        }
        for name, opts in labels.items():
            st.configure(name, **opts)
        st.configure("Footer.TLabel", background=p.footer)
        st.configure("Footer.Error.TLabel", background=p.footer, foreground=p.error)
        # Lists
        st.configure("Treeview", background=p.surface, fieldbackground=p.surface,
                     foreground=p.text, rowheight=px(32), borderwidth=0, relief="flat",
                     bordercolor=p.surface, lightcolor=p.surface, darkcolor=p.surface,
                     font=body, padding=0)
        st.map("Treeview", background=[("selected", p.select)],
               foreground=[("selected", p.text)])
        st.configure("Treeview.Heading", background=p.surface, foreground=p.text2,
                     relief="flat", font=caption, padding=(px(8), px(6)),
                     bordercolor=p.card_border, lightcolor=p.surface, darkcolor=p.surface)
        st.map("Treeview.Heading", background=[("active", p.hover_row)],
               relief=[("pressed", "flat")])
        st.configure("Vertical.TScrollbar", background=p.thumb, troughcolor=p.surface,
                     bordercolor=p.surface, lightcolor=p.thumb, darkcolor=p.thumb,
                     arrowcolor=p.text2, gripcount=0, arrowsize=px(8), relief="flat")
        st.map("Vertical.TScrollbar", background=[("active", p.text2)],
               lightcolor=[("active", p.text2)], darkcolor=[("active", p.text2)])
        # Tabs
        st.configure("TNotebook", background=p.surface, borderwidth=0, tabmargins=0,
                     bordercolor=p.card_border, lightcolor=p.surface, darkcolor=p.surface)
        st.configure("TNotebook.Tab", padding=(px(16), px(8)), foreground=p.text2,
                     background=p.surface, font=body)
        st.map("TNotebook.Tab", foreground=[("selected", p.text)])
        # Plain tk widgets that pick up the option database (menus, the PIN of messageboxes)
        self.root.option_add("*Background", p.surface)
        self.root.option_add("*Foreground", p.text)
        self.root.option_add("*selectBackground", p.accent)
        self.root.option_add("*selectForeground", p.on_accent)

    # -- windows ----------------------------------------------------------------------
    def window(self, win: tk.Misc, *, on_change: Callable[[], None] | None = None,
               background: str | None = None) -> None:
        """Theme a Toplevel: background and title bar now and after a mode change."""
        self._windows.append((win, on_change))
        self._paint(win, background)

    def _paint(self, win: tk.Misc, background: str | None = None) -> None:
        """Background now; the title bar once the window exists on screen
        (a withdrawn Tk window has no frame yet - see ui._show)."""
        try:
            win.configure(background=background or self.palette.surface)  # type: ignore[call-arg]
            if win.winfo_ismapped():
                dark_title_bar(win, self.palette.dark)
        except tk.TclError:
            pass

    def _system_palette(self) -> Palette:
        dark = system_dark() if self._forced is None else self._forced
        return build_palette(dark, system_accent(dark))

    def set_palette(self, palette: Palette) -> bool:
        """Switch colours; returns True if anything changed."""
        if palette == self.palette:
            return False
        self.palette = palette
        self._create()
        self._configure()
        alive = []
        for win, on_change in self._windows:
            try:
                if not win.winfo_exists():
                    continue
            except tk.TclError:
                continue
            alive.append((win, on_change))
            self._paint(win)
            if on_change is not None:
                on_change()
        self._windows = alive
        return True

    def follow_system(self) -> bool:
        """Follow Windows' light/dark mode and accent colour."""
        return self.set_palette(self._system_palette())


_current: Theme | None = None


def install(root: tk.Tk, dark: bool | None = None) -> Theme | None:
    """Create the theme for *root* (once). Never fails: a missing theme only
    means the default look."""
    global _current
    try:
        _current = Theme(root, dark)
    except Exception:
        _current = None
        return None

    def forget(event: tk.Event) -> None:
        global _current
        if event.widget is root and _current is not None and _current.root is root:
            _current = None

    root.bind("<Destroy>", forget, add="+")
    return _current


def current() -> Theme | None:
    return _current


def palette() -> Palette:
    return _current.palette if _current is not None else LIGHT


def px(value: float) -> int:
    return _current.px(value) if _current is not None else round(value)


def image(name: str) -> tk.PhotoImage | str:
    return _current.image(name) if _current is not None else ""


def themed_window(win: tk.Misc, **kw: object) -> None:
    if _current is not None:
        _current.window(win, **kw)  # type: ignore[arg-type]


def title_bar(win: tk.Misc) -> None:
    """Dark or light title bar for *win*, matching the theme."""
    if _current is not None:
        dark_title_bar(win, _current.palette.dark)


def follow_system() -> bool:
    try:
        return _current.follow_system() if _current is not None else False
    except Exception:
        return False
