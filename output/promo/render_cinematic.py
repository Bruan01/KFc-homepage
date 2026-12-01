#!/usr/bin/env python3
"""发布会级逐帧渲染：真实 STL + 真实固件屏幕，含材质/光效/运镜/粒子。"""
import math
import os
import random
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageChops, ImageEnhance

OUT = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(OUT))
CASE = os.path.join(ROOT, "hardware/case")
sys.path.insert(0, OUT)
from render_stl import (  # noqa: E402
    CX, CY, CZ, WIN_X0, WIN_X1, WIN_Y0, WIN_Y1,
    load_stl, project, normalize, _homography,
)

W, H, FPS = 1152, 768, 24
DUR = 5.0
NF = int(DUR * FPS)
FOV = 38.0
FONT_CN = "/System/Library/Fonts/STHeiti Medium.ttc"
FONT_EN = os.path.join(OUT, "Montserrat-Regular.ttf")

KEY = normalize(np.array([-0.52, 0.90, -0.70]))
FILL = normalize(np.array([0.88, 0.18, -0.42]))
RIM = normalize(np.array([0.25, 0.42, 0.92]))
ENV_BOT = np.array([0.02, 0.06, 0.09])
ENV_TOP = np.array([0.30, 0.52, 0.62])

MAT = {
    # 亚克力前框：冷白磨砂，玻璃边缘与镜面反射明显
    "front_bezel": dict(base=(0.56, 0.67, 0.72), amb=0.42, env=0.88,
                        spec=1.00, fres=0.95, shin=55, tint=(0.62, 0.96, 0.92)),
    # 绝缘隔板：深色磨砂，压住层次
    "partition": dict(base=(0.09, 0.13, 0.18), amb=0.26, env=0.34,
                      spec=0.35, fres=0.30, shin=45, tint=(0.38, 0.68, 0.74)),
    # 后壳：烟灰半透，保留体积感
    "back_box": dict(base=(0.11, 0.18, 0.26), amb=0.28, env=0.52,
                     spec=0.70, fres=0.58, shin=70, tint=(0.46, 0.84, 0.82)),
}
PART_ORDER = ("back_box", "partition", "front_bezel")

_PARTS = None
_BG = None
_VIG = None
_SCREENS = None
_FONTS = None
_PARTICLES = None


def clamp01(x):
    return float(np.clip(x, 0.0, 1.0))


def smooth(a, b, x):
    u = clamp01((x - a) / max(b - a, 1e-6))
    return u * u * (3.0 - 2.0 * u)


def lerp(a, b, u):
    return a + (b - a) * u


def lerp3(a, b, u):
    return tuple(lerp(a[i], b[i], u) for i in range(3))


def get_parts():
    global _PARTS
    if _PARTS is None:
        _PARTS = {n: load_stl(os.path.join(CASE, n + ".stl")) for n in PART_ORDER}
        print("STL triangles:", {k: len(v) for k, v in _PARTS.items()}, flush=True)
    return _PARTS


def get_bg():
    global _BG
    if _BG is None:
        yy, xx = np.mgrid[0:H, 0:W]
        dx = (xx - W * 0.50) / (W * 0.78)
        dy = (yy - H * 0.44) / (H * 0.85)
        rr = np.sqrt(dx * dx + dy * dy)
        glow = np.exp(-rr * rr * 3.0)
        top = np.clip(1.0 - yy / H, 0, 1)
        arr = np.zeros((H, W, 3), dtype=np.float64)
        arr[:, :, 0] = 4 + 5 * top + 10 * glow
        arr[:, :, 1] = 7 + 10 * top + 24 * glow
        arr[:, :, 2] = 12 + 16 * top + 30 * glow
        # 顶部的细微冷色光带
        arr[:, :, 1] += 10 * np.exp(-((yy - H * 0.12) / (H * 0.20)) ** 2)
        arr[:, :, 2] += 14 * np.exp(-((yy - H * 0.12) / (H * 0.20)) ** 2)
        _BG = Image.fromarray(arr.astype(np.uint8), "RGB")
    return _BG.copy()


def get_vig():
    global _VIG
    if _VIG is None:
        yy, xx = np.mgrid[0:H, 0:W]
        d = np.sqrt(((xx - W / 2) / (W * 0.74)) ** 2 + ((yy - H / 2) / (H * 0.74)) ** 2)
        _VIG = np.clip(1.0 - 0.34 * d ** 2, 0.52, 1.0)[:, :, None]
    return _VIG


def get_screens():
    global _SCREENS
    if _SCREENS is None:
        names = ["screen-splash.png", "screen-home.png", "screen-stats.png",
                 "screen-notice.png", "screen-murmur.png", "screen-topic.png"]
        _SCREENS = [Image.open(os.path.join(OUT, n)).convert("RGB") for n in names]
    return _SCREENS


def get_fonts():
    global _FONTS
    if _FONTS is None:
        f = lambda p, s: ImageFont.truetype(p, s)
        _FONTS = dict(
            en_s=f(FONT_EN, 14), en_m=f(FONT_EN, 22), en_l=f(FONT_EN, 64),
            cn_s=f(FONT_CN, 16), cn_m=f(FONT_CN, 21), cn_l=f(FONT_CN, 30),
        )
    return _FONTS


def get_particles():
    global _PARTICLES
    if _PARTICLES is None:
        rnd = random.Random(20261201)
        _PARTICLES = [
            dict(x=rnd.uniform(0, W), y=rnd.uniform(0, H),
                 s=rnd.uniform(0.8, 2.6), v=rnd.uniform(4, 20),
                 a=rnd.randint(20, 85), ph=rnd.uniform(0, 6.28))
            for _ in range(110)
        ]
    return _PARTICLES


def shade_triangles(parts, eye, target, explode, offsets=None):
    """Blinn-Phong + Fresnel + 环境反射着色，返回可直接绘制的多边形/颜色。

    offsets: 可选，{部件名: (dx, dy, dz)}，按 explode 缩放的分离方向。
    默认沿 Z 轴展开（后壳 +Z、前框 -Z）。
    """
    eye = np.array(eye, dtype=np.float64)
    depths, polys, rgbs = [], [], []
    for name in PART_ORDER:
        t = parts[name].copy()
        if offsets is None:
            off = {"back_box": 1, "partition": 0, "front_bezel": -1}[name] * explode
            t[:, :, 2] += off
        else:
            dx, dy, dz = offsets[name]
            t[:, :, 0] += dx * explode
            t[:, :, 1] += dy * explode
            t[:, :, 2] += dz * explode
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        nn = normalize(n)
        cent = t.mean(axis=1)
        vv = normalize(eye[None, :] - cent)
        facing = np.sum(nn * vv, axis=1)
        keep = facing > 0.015
        if not keep.any():
            continue
        tv, nn, vv, cv = t[keep], nn[keep], vv[keep], cent[keep]
        p2, z = project(tv.reshape(-1, 3), eye, np.array(target), FOV)
        p2 = p2.reshape(-1, 3, 2)
        z = z.reshape(-1, 3)
        depth = z.mean(axis=1)

        hk = normalize(KEY[None, :] + vv)
        diff = np.clip(nn @ KEY, 0, 1)
        diff2 = np.clip(nn @ FILL, 0, 1)
        spec = np.clip(np.sum(nn * hk, axis=1), 0, 1) ** MAT[name]["shin"]
        fres = (1.0 - np.clip(np.sum(nn * vv, axis=1), 0, 1)) ** 4
        rv = 2.0 * np.sum(nn * vv, axis=1)[:, None] * nn - vv
        envt = np.clip((rv[:, 1] + 0.35) / 1.35, 0, 1)
        env = ENV_BOT[None, :] * (1 - envt[:, None]) + ENV_TOP[None, :] * envt[:, None]

        base = np.array(MAT[name]["base"])[None, :]
        col = base * (MAT[name]["amb"] + 0.70 * diff[:, None] + 0.24 * diff2[:, None])
        col += env * MAT[name]["env"] * (0.30 + 0.70 * spec[:, None])
        col += np.array(MAT[name]["tint"])[None, :] * (fres * MAT[name]["fres"])[:, None] * 0.85
        col += np.array([0.85, 0.96, 1.0])[None, :] * (spec * 0.62)[:, None]
        if len(depth) > 1:
            dn = (depth.max() - depth) / (depth.max() - depth.min() + 1e-6)
            col *= (0.80 + 0.20 * np.clip(dn, 0, 1))[:, None]
        rgbs.append((np.clip(col, 0, 1) * 255).astype(np.uint8))
        # col 形状 (N,3)，需要按三角重复 3 次顶点
        depths.append(depth)
        polys.append(p2)
    if not depths:
        return np.array([]), np.array([]), np.array([])
    d = np.concatenate(depths)
    p = np.concatenate(polys, axis=0)
    c = np.concatenate(rgbs, axis=0)
    order = np.argsort(-d)
    # 每个三角一个颜色，按深度排序后与多边形一一对应
    return d[order], p[order], c[order]


def paste_screen(img, eye, target, tex, explode, fov=FOV):
    """把真实屏幕按开窗坐标透视贴到前框，并叠加辉光。"""
    z0 = 3.05 - explode
    corners = np.array([
        [WIN_X1, WIN_Y1, z0], [WIN_X0, WIN_Y1, z0],
        [WIN_X0, WIN_Y0, z0], [WIN_X1, WIN_Y0, z0],
    ])
    p2, _ = project(corners, np.array(eye), np.array(target), fov)
    quad = [tuple(map(float, q)) for q in p2]
    xs = [q[0] for q in quad]
    ys = [q[1] for q in quad]
    bw, bh = int(max(xs) - min(xs)), int(max(ys) - min(ys))
    if not (bw > 8 and bh > 8 and min(xs) > -1200 and max(xs) < W + 1200):
        return img
    tex = ImageEnhance.Brightness(tex).enhance(0.96)
    resized = tex.resize((bw, bh), Image.LANCZOS)
    coeff = _homography([(0, 0), (bw, 0), (bw, bh), (0, bh)], quad)
    warped = resized.transform((W, H), Image.Transform.PERSPECTIVE, coeff,
                               Image.Resampling.BICUBIC)
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).polygon(quad, fill=255)
    img.paste(warped, (0, 0), mask)

    halo = Image.new("RGB", (W, H), (0, 0, 0))
    ImageDraw.Draw(halo).polygon(quad, fill=(30, 96, 92))
    halo = halo.filter(ImageFilter.GaussianBlur(26))
    # 挖掉屏幕内部，只保留外溢辉光，避免屏幕过曝
    ImageDraw.Draw(halo).polygon(quad, fill=(0, 0, 0))
    return ImageChops.add(img, halo)


def draw_glass_edge(img, eye, target, explode):
    """沿真实前框轮廓与开窗画一道冷色玻璃边缘高光。"""
    z = -explode
    outer = np.array([[0, 105, z], [63, 105, z], [63, 0, z], [0, 0, z]])
    inner = np.array([[WIN_X0, WIN_Y1, z], [WIN_X1, WIN_Y1, z],
                      [WIN_X1, WIN_Y0, z], [WIN_X0, WIN_Y0, z]])
    d = ImageDraw.Draw(img)
    for pts, color, width in ((outer, (150, 220, 224), 3), (inner, (96, 190, 190), 2)):
        p2, _ = project(pts, np.array(eye), np.array(target), FOV)
        q = [(float(a), float(b)) for a, b in p2]
        d.line(q + [q[0]], fill=color, width=width, joint="curve")
    return img


def add_effects(img, t, chapter):
    """地面光池、粒子、光扫、暗角。"""
    # 地面冷光池
    eye = (CX, CY, -210)
    p, _ = project(np.array([[CX, 0, CZ], [CX, 0, CZ + 26], [CX, 0, CZ - 26]]),
                   np.array(eye), np.array((CX, CY, CZ)), FOV)
    cx, cy = p[0]
    rw = max(60.0, abs(p[1][0] - p[2][0]) * 0.85)
    pool = Image.new("RGB", (W, H), (0, 0, 0))
    ImageDraw.Draw(pool).ellipse([cx - rw, cy - 20, cx + rw, cy + 24], fill=(6, 34, 38))
    pool = pool.filter(ImageFilter.GaussianBlur(34))
    img = ImageChops.add(img, pool)

    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for q in get_particles():
        yy = (q["y"] - t * q["v"]) % H
        xx = q["x"] + 7 * math.sin(t * 0.7 + q["ph"])
        a = int(q["a"] * (0.55 + 0.45 * math.sin(t * 1.4 + q["ph"])))
        d.ellipse([xx, yy, xx + q["s"], yy + q["s"]], fill=(150, 240, 228, max(0, a)))
    # 斜向光扫，每章一次
    sx = (t / DUR) * (W + 760) - 380
    sweep_alpha = int(5 * math.sin(math.pi * clamp01(t / DUR)))
    if sweep_alpha > 0:
        d.polygon([(sx, 0), (sx + 110, 0), (sx - 170, H), (sx - 280, H)],
                  fill=(190, 255, 245, sweep_alpha))
    img = Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")
    arr = np.asarray(img).astype(np.float32) * get_vig()
    return Image.fromarray(arr.astype(np.uint8), "RGB")


def draw_titles(img, chapter, title_cn, desc, tags, t):
    f = get_fonts()
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    enter = smooth(0.15, 0.95, t)
    leave = 1.0 - smooth(DUR - 0.55, DUR - 0.05, t)
    a = enter * leave
    if a > 0.01:
        x = int(70 - (1 - enter) * 260)
        y = H - 172
        d.rounded_rectangle([x, y, x + 1012, y + 132], radius=6,
                            fill=(5, 12, 18, int(178 * a)))
        d.rectangle([x, y, x + 3, y + 132], fill=(92, 231, 210, int(240 * a)))
        d.text((x + 56, y + 22), f"CHAPTER 0{chapter} / 04   ·   {title_cn}",
               font=f["cn_m"], fill=(150, 245, 228, int(255 * a)))
        d.text((x + 56, y + 58), desc, font=f["cn_s"], fill=(245, 250, 252, int(255 * a)))
        d.text((x + 56, y + 98), tags, font=f["en_s"], fill=(170, 220, 224, int(230 * a)))
    # 右上角章节编号（淡水印）
    wa = int(58 * min(1.0, t * 1.4) * leave)
    if wa > 0:
        d.text((W - 190, 54), f"0{chapter}", font=f["en_l"],
               fill=(130, 220, 215, wa))
    return Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB")


def camera(chapter, u):
    s = smooth(0, 1, u)
    if chapter == 1:
        eye = lerp3((205, 152, -252), (108, 74, -198), s)
        target = (CX, CY, CZ)
        explode = 0.0
    elif chapter == 2:
        eye = lerp3((162, 132, -258), (188, 108, -228), s)
        target = lerp3((CX, CY, 12), (CX, CY, 34), s)
        explode = 42.0 * smooth(0.02, 0.42, u)
    elif chapter == 3:
        eye = lerp3((CX + 26, CY + 14, -216), (CX - 26, CY - 8, -206), s)
        target = (CX, CY, CZ)
        explode = 0.0
    else:
        eye = lerp3((106, 72, -202), (172, 182, -268), s)
        target = lerp3((CX, CY + 4, CZ), (CX, CY + 14, CZ), s)
        explode = 0.0
    return eye, target, explode


def page_texture(u):
    sc = get_screens()
    pos = min(u * len(sc), len(sc) - 0.001)
    k = int(pos)
    frac = pos - k
    if k >= len(sc) - 1:
        return sc[-1]
    mix = smooth(0.68, 1.0, frac)
    return Image.blend(sc[k], sc[k + 1], mix)


def screen_for(chapter, u):
    if chapter == 3:
        return page_texture(u)
    return get_screens()[0]


CHAPTERS = [
    (1, "亮相", "一块只属于你的小屏。ESP32-S3 + ILI9341，240×320 竖屏，抬眼即见。",
     "REAL STL ENCLOSURE   /   63 × 105 × 68 mm   /   HI, I'M K"),
    (2, "解构", "前面板 / 绝缘隔板 / 后壳，全部来自项目真实 STL。隔板把两侧排针物理隔开。",
     "front_bezel.stl   /   partition.stl   /   back_box.stl"),
    (3, "渲染测试", "LVGL 脏区重绘，翻页不闪。右侧是固件真实五屏，逐页切换。",
     "240×320   /   60 FPS   /   1 PCT DIRTY   /   1bpp CJK"),
    (4, "收尾", "三个月不用管，抬头就能看到。一块屏，一个账号，一个安静的承诺。",
     "KFLOW TERMINAL   /   ONE SCREEN · ONE ACCOUNT   /   v0.15"),
]


def render_chapter(chapter):
    folder = os.path.join(OUT, "frames", f"ch{chapter}")
    os.makedirs(folder, exist_ok=True)
    parts = get_parts()
    ch = CHAPTERS[chapter - 1]
    for i in range(NF):
        t = i / FPS
        u = i / (NF - 1)
        eye, target, explode = camera(chapter, u)
        img = get_bg()
        d, p, c = shade_triangles(parts, eye, target, explode)
        if len(d):
            draw = ImageDraw.Draw(img)
            for j in np.argsort(-d):
                poly = [(float(a), float(b)) for a, b in p[j]]
                draw.polygon(poly, fill=tuple(int(v) for v in c[j]))
        img = draw_glass_edge(img, eye, target, explode)
        img = paste_screen(img, eye, target, screen_for(chapter, u), explode)
        img = add_effects(img, t, chapter)
        img = draw_titles(img, *ch, t)
        img.save(os.path.join(folder, f"{i:05d}.png"))
        if i % 24 == 0:
            print(f"ch{chapter} frame {i}/{NF}", flush=True)
    print(f"ch{chapter} DONE", flush=True)


if __name__ == "__main__":
    only = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    for c in range(1, 5):
        if only and c != only:
            continue
        render_chapter(c)
