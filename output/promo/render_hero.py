#!/usr/bin/env python3
"""为 HyperFrames 工程渲染真实 3D 素材：1920x1080 / 30fps，只出画面，不烧字幕。

画面仍然是真实 STL 外壳 + 真实固件屏幕，文字与转场交给 HyperFrames 的 GSAP 时间线。
"""
import math
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import render_stl as RS  # noqa: E402
import render_cinematic as RC  # noqa: E402

W, H, FPS = 1920, 1080, 30
OUT = os.path.join(HERE, "film", "assets", "hero")

# 让所有依赖模块级 W/H 的函数都跟着换分辨率
for mod in (RS, RC):
    mod.W, mod.H = W, H

CX, CY, CZ = RS.CX, RS.CY, RS.CZ
FOV = 23.5
# 着色与贴图必须用同一个焦距，否则屏幕会错位
RC.FOV = FOV

# 章节时长（秒）；总长由 HyperFrames 时间线决定
CH_DUR = {1: 4.4, 2: 4.6, 3: 5.0, 4: 4.4}

# 解构章节的分离方向（按 explode 缩放）：后壳后退、隔板上抬、前框前移
OFFSETS = {
    "back_box": (0.0, 0.0, 1.0),
    "partition": (0.0, 0.62, 0.30),
    "front_bezel": (0.0, 0.0, -1.0),
}


def smooth(a, b, x):
    u = min(1.0, max(0.0, (x - a) / max(b - a, 1e-6)))
    return u * u * (3.0 - 2.0 * u)


def lerp3(a, b, u):
    return tuple(a[i] + (b[i] - a[i]) * u for i in range(3))


def camera(chapter, u):
    """每章一个真实运镜；机位由包围盒求解，保证主体始终完整在画内。

    返回 (视点, 目标, 爆炸距离, 焦距)。
    """
    s = smooth(0, 1, u)
    if chapter == 1:
        # 缓慢推近，主体偏右，左侧留给标题
        eye = lerp3((296.3, 172.1, -337.9), (185.5, 83.9, -263.7), s)
        target = lerp3((62.2, 45.4, 54.4), (60.2, 47.4, 54.4), s)
        explode, fov = 0.0, 23.5
    elif chapter == 2:
        # 解构：后壳后退、前框前移、隔板向上抬出（隔板藏在壳内，只沿 Z 会看不见）
        eye = lerp3((222.9, 136.3, -326.4), (250.8, 112.7, -295.6), s)
        target = lerp3((80.9, 51.1, 33.8), (78.9, 51.1, 53.8), s)
        explode, fov = 34.0 * smooth(0.02, 0.40, u), 27.0
    elif chapter == 3:
        # 屏幕特写，主体偏左，右侧留给遥测面板
        eye = lerp3((8.6, 63.5, -291.4), (3.9, 56.5, -277.3), s)
        target = (-30.0, 51.8, 26.7)
        explode, fov = 0.0, 25.0
    else:
        # 拉远收束
        eye = lerp3((176.8, 72.9, -278.0), (265.5, 207.3, -371.4), s)
        target = lerp3((63.4, 43.4, 49.1), (61.4, 51.4, 49.1), s)
        explode, fov = 0.0, 24.0
    return eye, target, explode, fov


def screen_for(chapter, u):
    """第三章按真实翻页节奏硬切换屏幕（固件本身就是整页重绘，不叠化）。"""
    sc = RC.get_screens()
    if chapter != 3:
        return sc[0]
    k = int(min(u * len(sc), len(sc) - 1))
    return sc[k]


def frame(chapter, i, n):
    t = i / FPS
    u = i / max(n - 1, 1)
    eye, target, explode, fov = camera(chapter, u)
    # 着色与贴图共用同一焦距
    RC.FOV = fov
    img = RC.get_bg()
    d, p, c = RC.shade_triangles(RC.get_parts(), eye, target, explode, offsets=OFFSETS)
    if len(d):
        draw = ImageDraw.Draw(img)
        for j in np.argsort(-d):
            poly = [(float(a), float(b)) for a, b in p[j]]
            draw.polygon(poly, fill=tuple(int(v) for v in c[j]))
    img = RC.draw_glass_edge(img, eye, target, explode)
    img = RC.paste_screen(img, eye, target, screen_for(chapter, u), explode, fov=fov)
    RC.DUR = CH_DUR[chapter]
    img = RC.add_effects(img, t, chapter)
    return img


def main(only=0):
    for ch in sorted(CH_DUR):
        if only and ch != only:
            continue
        dur = CH_DUR[ch]
        n = int(round(dur * FPS))
        folder = os.path.join(OUT, f"ch{ch}")
        os.makedirs(folder, exist_ok=True)
        for i in range(n):
            frame(ch, i, n).save(os.path.join(folder, f"{i:05d}.png"))
            if i % 30 == 0:
                print(f"ch{ch} {i}/{n}", flush=True)
        print(f"ch{ch} DONE {n} frames", flush=True)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
