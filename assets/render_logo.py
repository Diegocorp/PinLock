"""PinLock artwork - final. Pillow only, no network.

Outputs (next to this script):
  logo.png            512x512 transparent mark, very light shadow
  logo_flat.png       512x512 transparent mark, no shadow (inline / README use)
  icon16.png, icon32.png  hand-tuned, pixel-snapped small icons
  pinlock.ico         multi-size icon (16, 20, 24, 32, 48, 256)
  banner.png          1280x400 rounded card (transparent outside corners)
  social.png          1280x640 opaque social preview
  _preview_*.png      inspection sheets
"""
import os
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageChops

OUT = os.path.dirname(os.path.abspath(__file__))
FONTS = r"C:\Windows\Fonts"


def font(name, size, variation=None):
    path = os.path.join(FONTS, name)
    if not os.path.exists(path):
        path = os.path.join(FONTS, "segoeui.ttf")
        variation = None
    f = ImageFont.truetype(path, size)
    if variation:
        try:
            f.set_variation_by_axes(list(variation))  # (weight, optical size)
        except Exception:
            pass
    return f


def lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(len(a)))


def hexc(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def vgrad(w, h, stops):
    """Vertical gradient with stops [(t, colour-tuple), ...]."""
    mode = "RGB" if len(stops[0][1]) == 3 else "L"
    col = Image.new(mode, (1, h))
    px = col.load()
    for y in range(h):
        t = y / max(1, h - 1)
        for i in range(len(stops) - 1):
            t0, c0 = stops[i]
            t1, c1 = stops[i + 1]
            if t0 <= t <= t1:
                v = lerp(c0, c1, (t - t0) / max(1e-9, t1 - t0))
                px[0, y] = v if mode == "RGB" else v[0]
                break
    return col.resize((w, h), Image.NEAREST)


def solid(S, rgb, alpha):
    im = Image.new("RGBA", (S, S), rgb + (0,))
    im.putalpha(alpha)
    return im


# ---------------------------------------------------------------- the mark (large)
# geometry in 512-space
BX0, BY0, BX1, BY1 = 84, 206, 428, 454   # body
BR = 64                                   # body corner radius
CX = 256
SH_OUT = 120                              # shackle outer radius
SH_TH = 48                                # shackle thickness
SH_CY = 182                               # shackle arc centre
LEG_BOTTOM = 250
VIS_BOX = (BX0, SH_CY - SH_OUT, BX1, BY1)  # visible bounds of the mark


def draw_mark(S, shadow=1.0, pin_dots=False):
    """RGBA S x S padlock (caller supersamples). shadow: 0 = none, 1 = full."""
    u = S / 512.0

    def U(v):
        return int(round(v * u))

    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # --- shackle mask
    sh = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(sh)
    d.ellipse([U(CX - SH_OUT), U(SH_CY - SH_OUT), U(CX + SH_OUT), U(SH_CY + SH_OUT)], fill=255)
    d.rectangle([U(CX - SH_OUT), U(SH_CY), U(CX + SH_OUT), U(LEG_BOTTOM)], fill=255)
    ri = SH_OUT - SH_TH
    d.ellipse([U(CX - ri), U(SH_CY - ri), U(CX + ri), U(SH_CY + ri)], fill=0)
    d.rectangle([U(CX - ri), U(SH_CY), U(CX + ri), U(LEG_BOTTOM + 10)], fill=0)

    # --- body mask
    body = Image.new("L", (S, S), 0)
    ImageDraw.Draw(body).rounded_rectangle([U(BX0), U(BY0), U(BX1), U(BY1)], radius=U(BR), fill=255)

    # --- drop shadow (tight and light so it never smudges on white)
    if shadow > 0:
        sm = ImageChops.lighter(body, sh).filter(ImageFilter.GaussianBlur(U(10)))
        sm = sm.point(lambda v: int(v * 0.38 * shadow))
        off = Image.new("L", (S, S), 0)
        off.paste(sm, (0, U(8)))
        img = Image.alpha_composite(img, solid(S, (8, 20, 60), off))

    # --- shackle: darker silver so the arch holds on white; lit from top-left
    sil = vgrad(S, S, [(0.0, hexc("#e6eaf1")), ((SH_CY - SH_OUT) / 512, hexc("#dfe4ec")),
                       (SH_CY / 512, hexc("#c3cad6")), (LEG_BOTTOM / 512, hexc("#aab3c2")),
                       (1.0, hexc("#aab3c2"))])
    sheen = Image.new("L", (S, 1))
    for x in range(S):
        sheen.putpixel((x, 0), int(255 * 0.16 * (x / (S - 1))))   # right leg a touch darker
    sil = Image.composite(Image.new("RGB", (S, S), hexc("#5d6779")), sil, sheen.resize((S, S)))
    img = Image.alpha_composite(img, Image.merge("RGBA", (*sil.split(), sh)))

    # outer rim: 1px-ish darker edge (#7c8696 @ ~60%)
    er = sh.filter(ImageFilter.MinFilter(max(3, (U(5) // 2) * 2 + 1)))
    rim = ImageChops.subtract(sh, er).point(lambda v: int(v * 0.6))
    img = Image.alpha_composite(img, solid(S, hexc("#7c8696"), rim))

    # top-left highlight on the arch
    hl = Image.new("L", (S, S), 0)
    r2 = SH_OUT - SH_TH * 0.42
    ImageDraw.Draw(hl).arc([U(CX - r2), U(SH_CY - r2), U(CX + r2), U(SH_CY + r2)], 196, 286,
                           fill=255, width=max(1, U(11)))
    hl = ImageChops.multiply(hl, er).filter(ImageFilter.GaussianBlur(U(3))).point(lambda v: int(v * 0.75))
    img = Image.alpha_composite(img, solid(S, (255, 255, 255), hl))

    # --- body: blue gradient (#4d8dff -> #1d4ed8), softened at the top
    blue = vgrad(S, S, [(0.0, hexc("#6aa2ff")), (BY0 / 512, hexc("#5e98ff")),
                        ((BY0 + 70) / 512, hexc("#4d8dff")), (BY1 / 512, hexc("#1d4ed8")),
                        (1.0, hexc("#1d4ed8"))])
    img = Image.alpha_composite(img, Image.merge("RGBA", (*blue.split(), body)))

    # contact shade where the shackle legs enter the body (very soft)
    cs = Image.new("L", (S, S), 0)
    cd = ImageDraw.Draw(cs)
    for lx in (CX - SH_OUT, CX + ri):
        cd.rectangle([U(lx), U(BY0), U(lx + SH_TH), U(BY0 + 10)], fill=255)
    cs = ImageChops.multiply(cs.filter(ImageFilter.GaussianBlur(U(8))), body).point(lambda v: int(v * 0.22))
    img = Image.alpha_composite(img, solid(S, (10, 30, 110), cs))

    # glass highlight: inset band fading downward
    inset = Image.new("L", (S, S), 0)
    ImageDraw.Draw(inset).rounded_rectangle([U(BX0 + 6), U(BY0 + 6), U(BX1 - 6), U(BY1 - 6)],
                                            radius=U(BR - 6), fill=255)
    fade = vgrad(S, S, [(0.0, (255,)), (BY0 / 512, (255,)), ((BY0 + 110) / 512, (0,)), (1.0, (0,))])
    glass = ImageChops.multiply(inset, fade).point(lambda v: int(v * 0.15))
    img = Image.alpha_composite(img, solid(S, (255, 255, 255), glass))

    # light rim along the top edge
    rim = ImageChops.subtract(body, inset)
    rim = ImageChops.multiply(rim, vgrad(S, S, [(0.0, (255,)), (BY0 / 512, (255,)),
                                                ((BY0 + 90) / 512, (0,)), (1.0, (0,))]))
    img = Image.alpha_composite(img, solid(S, (255, 255, 255), rim.point(lambda v: int(v * 0.5))))

    # --- keyhole (+ optional PIN dots)
    kh = Image.new("L", (S, S), 0)
    kd = ImageDraw.Draw(kh)
    if pin_dots:
        kcy, kr, kb = 292, 33, 362
    else:
        kcy, kr, kb = 306, 35, 390
    kd.ellipse([U(CX - kr), U(kcy - kr), U(CX + kr), U(kcy + kr)], fill=255)
    kd.rounded_rectangle([U(CX - 15), U(kcy), U(CX + 15), U(kb)], radius=U(15), fill=255)
    if pin_dots:
        dr, dy = 9, 408
        for i in range(4):
            dx = CX + (i - 1.5) * 36
            kd.ellipse([U(dx - dr), U(dy - dr), U(dx + dr), U(dy + dr)], fill=255)
    ks = kh.filter(ImageFilter.GaussianBlur(U(4))).point(lambda v: int(v * 0.35))
    ksi = Image.new("L", (S, S), 0)
    ksi.paste(ks, (0, U(4)))
    img = Image.alpha_composite(img, solid(S, (10, 30, 110), ImageChops.multiply(ksi, body)))
    img = Image.alpha_composite(img, solid(S, (250, 252, 255), kh))
    return img


def mark(size, **kw):
    return draw_mark(size * 4, **kw).resize((size, size), Image.LANCZOS)


# ---------------------------------------------------------------- hand-tuned small icons
# Geometry in whole pixels for each size.  shackle: (outer x0, x1, top y, thickness)
SMALL = {
    16: dict(body=(2, 7, 14, 15), r=2, sh=(4, 12, 1, 2), head=(6, 8, 10, 12), stem=(7, 10, 9, 14), rim=False),
    20: dict(body=(2, 9, 18, 19), r=3, sh=(5, 15, 1, 3), head=(8, 11, 12, 15), stem=(9, 13, 11, 17), rim=False),
    24: dict(body=(3, 11, 21, 23), r=3, sh=(6, 18, 2, 3), head=(9, 13, 15, 19), stem=(11, 16, 13, 20), rim=True),
    32: dict(body=(4, 14, 28, 30), r=4, sh=(8, 24, 3, 4), head=(12, 17, 20, 25), stem=(14, 21, 18, 27), rim=True),
}


def small_icon(N):
    g = SMALL[N]
    K = 16                       # supersample; all coords are whole pixels * K
    S = N * K
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    bx0, by0, bx1, by1 = g["body"]
    sx0, sx1, sty, th = g["sh"]
    rad_o = (sx1 - sx0) / 2
    cy = sty + rad_o
    cxp = (sx0 + sx1) / 2

    sh = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(sh)
    d.ellipse([sx0 * K, sty * K, sx1 * K - 1, (sty + 2 * rad_o) * K - 1], fill=255)
    d.rectangle([sx0 * K, cy * K, sx1 * K - 1, (by0 + 1) * K], fill=255)
    ri = rad_o - th
    d.ellipse([(cxp - ri) * K, (cy - ri) * K, (cxp + ri) * K - 1, (cy + ri) * K - 1], fill=0)
    d.rectangle([(cxp - ri) * K, cy * K, (cxp + ri) * K - 1, (by0 + 2) * K], fill=0)
    sil = vgrad(S, S, [(0.0, hexc("#dfe4ec")), (cy / N, hexc("#bcc4d1")), (1.0, hexc("#9aa4b5"))])
    img = Image.alpha_composite(img, Image.merge("RGBA", (*sil.split(), sh)))
    # outer rim, exactly ~1px at final size
    er = sh.filter(ImageFilter.MinFilter(2 * K + 1))
    rim = ImageChops.subtract(sh, er).point(lambda v: int(v * (0.55 if N >= 24 else 0.45)))
    img = Image.alpha_composite(img, solid(S, hexc("#6f7a8c"), rim))

    body = Image.new("L", (S, S), 0)
    ImageDraw.Draw(body).rounded_rectangle([bx0 * K, by0 * K, bx1 * K - 1, by1 * K - 1],
                                           radius=g["r"] * K, fill=255)
    blue = vgrad(S, S, [(0.0, hexc("#5b97ff")), (by0 / N, hexc("#5b97ff")),
                        (by1 / N, hexc("#1d4ed8")), (1.0, hexc("#1d4ed8"))])
    img = Image.alpha_composite(img, Image.merge("RGBA", (*blue.split(), body)))
    if g["rim"]:
        top = Image.new("L", (S, S), 0)
        ImageDraw.Draw(top).rounded_rectangle([bx0 * K, by0 * K, bx1 * K - 1, by1 * K - 1],
                                              radius=g["r"] * K, fill=255)
        inner = top.filter(ImageFilter.MinFilter(2 * K + 1))
        tr = ImageChops.multiply(ImageChops.subtract(top, inner),
                                 vgrad(S, S, [(0.0, (255,)), (by0 / N, (255,)), ((by0 + 3) / N, (0,)), (1.0, (0,))]))
        img = Image.alpha_composite(img, solid(S, (255, 255, 255), tr.point(lambda v: int(v * 0.45))))

    kh = Image.new("L", (S, S), 0)
    kd = ImageDraw.Draw(kh)
    hx0, hy0, hx1, hy1 = g["head"]
    kd.ellipse([hx0 * K, hy0 * K, hx1 * K - 1, hy1 * K - 1], fill=255)
    tx0, ty0, tx1, ty1 = g["stem"]
    kd.rectangle([tx0 * K, ty0 * K, tx1 * K - 1, ty1 * K - 1], fill=255)
    img = Image.alpha_composite(img, solid(S, (255, 255, 255), kh))
    return img.resize((N, N), Image.BOX)


# ---------------------------------------------------------------- backgrounds
STOPS = [hexc("#0a1330"), hexc("#13204f"), hexc("#1b2560")]   # navy -> deep indigo-navy


def diag_grad(w, h):
    sw, shh = 96, max(2, int(96 * h / w))
    small = Image.new("RGB", (sw, shh))
    px = small.load()
    for y in range(shh):
        for x in range(sw):
            t = (x / (sw - 1)) * 0.7 + (y / (shh - 1)) * 0.3
            if t < 0.5:
                px[x, y] = lerp(STOPS[0], STOPS[1], t / 0.5)
            else:
                px[x, y] = lerp(STOPS[1], STOPS[2], (t - 0.5) / 0.5)
    return small.resize((w, h), Image.BICUBIC)


def add_noise(im, sigma=2.0):
    """Monochrome noise (~1-2%) to dither the gradient against banding."""
    n = Image.effect_noise(im.size, sigma)
    r, g, b = im.convert("RGB").split()
    chans = [ImageChops.add(c, n, 1.0, -128) for c in (r, g, b)]
    return Image.merge("RGB", chans)


def background(w, h, glow_xy, glow_r):
    W, H = w * 2, h * 2
    bg = diag_grad(W, H).convert("RGBA")
    g = Image.new("L", (W, H), 0)
    gx, gy, R = glow_xy[0] * 2, glow_xy[1] * 2, glow_r * 2
    ImageDraw.Draw(g).ellipse([gx - R, gy - R, gx + R, gy + R], fill=255)
    g = g.filter(ImageFilter.GaussianBlur(R * 0.55)).point(lambda v: int(v * 0.56))
    glow = Image.new("RGBA", (W, H), (77, 141, 255, 0))
    glow.putalpha(g)
    bg = Image.alpha_composite(bg, glow)
    vig = vgrad(W, H, [(0.0, (0,)), (0.6, (0,)), (1.0, (60,))])
    dark = Image.new("RGBA", (W, H), (4, 8, 22, 0))
    dark.putalpha(vig)
    bg = Image.alpha_composite(bg, dark)
    return bg.resize((w, h), Image.LANCZOS)


def compose(w, h, mark_px, title_px, tag_px, gap_mark, gap_text, tagline, limit,
            radius=0, pin_dots=True, nudge_y=0):
    SS = 2
    tmp = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    ft = font("SegUIVar.ttf", title_px * SS, (600, 36))
    fg = font("SegUIVar.ttf", tag_px * SS, (400, 20))
    tb = tmp.textbbox((0, 0), "PinLock", font=ft)
    gb = tmp.textbbox((0, 0), tagline, font=fg)
    tw = max(tb[2] - tb[0], gb[2] - gb[0]) / SS
    # centre on the VISIBLE mark (its 512 box has padding), not the box
    vx0, vy0, vx1, vy1 = (v * mark_px / 512 for v in VIS_BOX)
    vis_w = vx1 - vx0
    group = vis_w + gap_mark + tw
    assert group <= limit, (group, limit)
    gx0 = (w - group) / 2
    mx = int(round(gx0 - vx0))
    my = int(round(h / 2 - (vy0 + vy1) / 2)) + nudge_y
    glow_c = (mx + (vx0 + vx1) / 2, my + (vy0 + vy1) / 2 + mark_px * 0.04)
    bg = background(w, h, glow_c, mark_px * 0.8)
    big = bg.resize((w * SS, h * SS), Image.LANCZOS)

    # text block, vertically centred on the canvas centre
    d = ImageDraw.Draw(big)
    th, gh = tb[3] - tb[1], gb[3] - gb[1]
    top = h * SS / 2 - (th + gap_text * SS + gh) / 2
    x = (gx0 + vis_w + gap_mark) * SS
    d.text((x - tb[0], top - tb[1]), "Pin", font=ft, fill=(255, 255, 255))
    pw = d.textlength("Pin", font=ft)
    d.text((x - tb[0] + pw, top - tb[1]), "Lock", font=ft, fill=hexc("#8fb6ff"))
    d.text((x - gb[0], top + th + gap_text * SS - gb[1]), tagline, font=fg, fill=hexc("#c3cce0"))
    out = big.resize((w, h), Image.LANCZOS)
    out = add_noise(out.convert("RGB")).convert("RGBA")
    out.alpha_composite(mark(mark_px, shadow=1.0, pin_dots=pin_dots), (mx, my))
    info = dict(group=round(group), left=round(gx0), right=round(w - gx0 - group),
                mark_top=round(my + vy0), mark_bottom=round(h - my - vy1))
    if radius:
        m = Image.new("L", (w * 4, h * 4), 0)
        ImageDraw.Draw(m).rounded_rectangle([0, 0, w * 4 - 1, h * 4 - 1], radius=radius * 4, fill=255)
        out.putalpha(m.resize((w, h), Image.LANCZOS))
        return out, info
    return out.convert("RGB"), info


if __name__ == "__main__":
    mark(512, shadow=0.45, pin_dots=True).save(os.path.join(OUT, "logo.png"))
    mark(512, shadow=0.0, pin_dots=True).save(os.path.join(OUT, "logo_flat.png"))

    icons = {n: small_icon(n) for n in SMALL}
    icons[48] = mark(48, shadow=0.0)
    icons[256] = mark(256, shadow=0.0, pin_dots=True)
    icons[16].save(os.path.join(OUT, "icon16.png"))
    icons[32].save(os.path.join(OUT, "icon32.png"))
    sizes = [16, 20, 24, 32, 48, 256]
    icons[256].save(os.path.join(OUT, "pinlock.ico"), sizes=[(s, s) for s in sizes],
                    append_images=[icons[s] for s in sizes if s != 256])

    # inspection sheet: light / mid / dark backgrounds, x8 zoom + 1:1
    bgs = [(255, 255, 255), (243, 243, 243), (32, 32, 32), (13, 17, 23)]
    sheet = Image.new("RGB", (4 * 300, 330), (0, 0, 0))
    for i, c in enumerate(bgs):
        ox = i * 300
        sheet.paste(c, (ox, 0, ox + 300, 330))
        sheet.paste(icons[32].resize((128, 128), Image.NEAREST), (ox + 10, 10), icons[32].resize((128, 128), Image.NEAREST))
        sheet.paste(icons[16].resize((128, 128), Image.NEAREST), (ox + 155, 10), icons[16].resize((128, 128), Image.NEAREST))
        x = ox + 10
        for s in sizes[:-1]:
            sheet.paste(icons[s], (x, 160), icons[s])
            x += s + 10
        lg = Image.open(os.path.join(OUT, "logo.png")).resize((96, 96), Image.LANCZOS)
        sheet.paste(lg, (ox + 10, 220), lg)
        lg = Image.open(os.path.join(OUT, "logo.png")).resize((48, 48), Image.LANCZOS)
        sheet.paste(lg, (ox + 120, 240), lg)
    sheet.save(os.path.join(OUT, "_preview_small.png"))

    tag = "Put any Windows app behind a PIN."
    banner, i1 = compose(1280, 400, 252, 96, 34, 52, 22, tag, 1280 - 2 * 140, radius=20)
    banner.save(os.path.join(OUT, "banner.png"))
    social, i2 = compose(1280, 640, 330, 124, 41, 64, 28, tag, 1100)
    social.save(os.path.join(OUT, "social.png"))
    # banner on GitHub light & dark page backgrounds
    pv = Image.new("RGB", (1360, 960), (255, 255, 255))
    pv.paste((13, 17, 23), (0, 480, 1360, 960))
    pv.paste(banner, (40, 40), banner)
    pv.paste(banner, (40, 520), banner)
    pv.save(os.path.join(OUT, "_preview_banner_themes.png"))
    print("banner", i1)
    print("social", i2)
