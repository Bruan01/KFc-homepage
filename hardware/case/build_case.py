#!/usr/bin/env python3
"""KFlow Terminal 外壳生成器（零依赖）。

三个件：
  - front_bezel.stl  前面板（开窗 + 4 个 M3 沉头孔 + KFLOW 雕刻）
  - partition.stl    绝缘隔板（隔开屏幕排针与开发板排针）
  - back_box.stl     后壳（屏幕支撑台阶 + ESP32 定位口袋 + Type-C 口 + 散热缝）

结构（2026-12-01 改版）：
  * 外形 58 x 100 x 65.1mm —— 长宽高全部 <= 100mm。
    屏幕带板本身就是 58 x 100，所以外壳长宽与板齐平（无边框台阶）。
  * 屏幕板夹在【前面板】和【后壳前缘】之间：
    4 颗 M3 沉头螺丝 前面板 -> 屏幕板四孔 -> 后壳立柱 M3 螺纹。
  * ESP32-S3 无螺丝孔 -> 后壳内壁做出【定位口袋】：
    四壁限制 X/Y，袋底限制 Z，排针侧的轴向插拔力经口袋端壁传到外壳。
    板子放进去后被封闭的腔体夹住，不需要任何螺丝。

布尔运算采用「平面分割 + 点包含测试」：收集所有基本体表面所在的平面，
把空间切成单元，判断单元中心是否在 solids 内且不在 cuts 内，只输出边界面的三角片。
结果为闭合流形（每个边恰好被两个三角形共享），可直接上传嘉立创。

改尺寸：只改 PARAMETERS 区，然后 python3 build_case.py 重新生成。
"""

import math
import os
import shutil
import struct

# ---------------------------------------------------------------- PARAMETERS
# 实测（用户提供）：
#   屏幕带板 58 x 100mm；屏幕本体长 80mm；上边距 8mm、下边距 13mm
#   屏幕板四孔孔心距板角 4mm
#   ESP32-S3 板 75 x 35mm（竖放，长边沿 Y），无安装螺丝孔
#   两侧排针（含连接母线）各 25mm
# 未实测、按常见值暂取：屏幕宽 48mm、屏幕模块厚 4mm、ESP32 板厚 1.6mm

# ---- 外形：长宽高都必须 <= 100mm -------------------------------------------
CASE_W = 58.0          # = 屏幕板宽（齐平，无边框）
CASE_H = 100.0         # = 屏幕板长（齐平，无边框）
WALL = 2.0
FRONT_T = 3.0

# ---- 屏幕模块带板（夹在前面板与后壳前缘之间）-------------------------------
SCREEN_BOARD_W = 58.0
SCREEN_BOARD_H = 100.0
SCREEN_BOARD_T = 4.0                              # 未实测
BX0, BY0 = 0.0, 0.0
BX1, BY1 = BX0 + SCREEN_BOARD_W, BY0 + SCREEN_BOARD_H

# 屏幕本体：宽未实测暂取 48；长 80；下边距 13 -> 上边距 7
SCREEN_W = 48.0
SCREEN_H = 80.0

# 开窗：比屏幕本体四周各缩 0.2，避免压住显示区；
# 同时给四角 M3 沉头孔（⌀6.2）让出实心区，孔心 Y=4 / 96 均落在实心上。
WIN_X0, WIN_X1 = 5.2, 52.8
WIN_Y0, WIN_Y1 = 13.2, 92.8

# 屏幕板四孔（孔心距板角 4mm）—— 螺丝从这里穿过
SCREEN_POSTS = [(BX0 + 4, BY0 + 4), (BX1 - 4, BY0 + 4),
                (BX0 + 4, BY1 - 4), (BX1 - 4, BY1 - 4)]

M3_HOLE_R = 1.7          # ⌀3.4 过孔
# 沉孔 ⌀5.6（M3 盘头 ⌀5.5 / 沉头 ⌀5.6 都放得下）。
# 原 ⌀6.2 时沉孔外缘距板边只剩 0.9mm，低于嘉立创 1.2mm 最薄要求；缩到 ⌀5.6 后余量 1.2mm。
CBORE_R = 2.8            # ⌀5.6 沉孔
CBORE_D = 1.2
SCREEN_POST_R = 3.0      # 后壳立柱 ⌀6
POST_THREAD_R = 1.3      # M3 螺纹底孔 ⌀2.6
# 嘉立创《孔径要求》：孔深/孔径 建议 <= 3:1。7.5/2.6 = 2.88 达标。
POST_THREAD_DEPTH = 7.5
PARTITION_POST_HOLE_R = 3.5   # 隔板四角让位 ⌀7（与立柱同轴，形成缺口）
CIRCLE_SEGMENTS = 16

# ---- Z 布局（从前往后）-----------------------------------------------------
#   前面板      0   ~ 3
#   屏幕板      3   ~ 7      （厚 4，四角 M3 孔被螺丝穿过）
#   屏幕排针    7   ~ 32     （25mm）
#   净空        32  ~ 33.5
#   绝缘隔板    33.5~ 35.9   （厚 2.4，嘉立创壁厚规范）
#   净空        35.9~ 37.4
#   开发板排针  37.4~ 62.4   （25mm，朝屏）
#   开发板      62.4~ 64.0
#   后壁        64.0~ 66.0
SCREEN_BACK_Z = FRONT_T + SCREEN_BOARD_T                    # 7.0
SCREEN_PIN_LEN = 25.0
SCREEN_PIN_TIP = SCREEN_BACK_Z + SCREEN_PIN_LEN             # 32.0
PIN_GAP = 1.5                    # 排针尖端到隔板的空气间隙
PARTITION_Z0 = SCREEN_PIN_TIP + PIN_GAP                     # 33.5
# 嘉立创壁厚规范：50~100mm 尺寸件，树脂 1.5 / FDM 1.6 / 尼龙·工程塑料 2.0，
# 官方"推荐壁厚 2mm 效果较好"。隔板原来 1.5mm 被判定偏薄，取 2.4mm 留余量。
PARTITION_T = 2.4
PARTITION_Z1 = PARTITION_Z0 + PARTITION_T                   # 35.9
BOARD_PIN_FRONT_Z = PARTITION_Z1 + PIN_GAP                  # 37.4
BOARD_PIN_LEN = 25.0
BOARD_SURFACE_Z = BOARD_PIN_FRONT_Z + BOARD_PIN_LEN         # 62.4
BOARD_T = 1.6
BOARD_BACK_Z = BOARD_SURFACE_Z + BOARD_T                    # 64.0
CASE_D = BOARD_BACK_Z + WALL                                # 66.0

SCREEN_TO_PARTITION = PARTITION_Z0 - SCREEN_PIN_TIP         # 1.5
PARTITION_TO_BOARD = BOARD_PIN_FRONT_Z - PARTITION_Z1       # 1.5
PIN_TO_PIN_GAP = BOARD_PIN_FRONT_Z - SCREEN_PIN_TIP         # 4.5
# 立柱：从前缘 Z=7 到隔板前表面 33.5，前端攻 M3 螺纹（承接前面板螺丝）
SCREEN_POST_Z0, SCREEN_POST_Z1 = SCREEN_BACK_Z, PARTITION_Z0

# ---- ESP32-S3 定位口袋（无螺丝孔方案）--------------------------------------
BOARD_W = 35.0
BOARD_H = 75.0
DX0 = (CASE_W - BOARD_W) / 2.0                    # 11.5
DX1 = DX0 + BOARD_W                               # 46.5
DY1 = 96.5                                        # 板上端（USB-C 端）
DY0 = DY1 - BOARD_H                               # 21.5

POCKET_CLR = 0.15                                 # 单边间隙
POCKET_WALL = 2.0
POCKET_H = 2.4                                    # 口袋壁高（Z 61.6~64.0）
POCKET_X0 = DX0 - POCKET_CLR                      # 11.35
POCKET_X1 = DX1 + POCKET_CLR                      # 46.65
POCKET_Y0 = DY0 - POCKET_CLR                      # 21.35
POCKET_Y1 = DY1 + POCKET_CLR                      # 96.65
POCKET_Z0 = BOARD_BACK_Z - POCKET_H               # 61.6
POCKET_TOP_Y1 = CASE_H - WALL + 0.65              # 98.65，与外壳顶壁合并

# 口袋内腔与两级导入台阶（均从后壁内表面 BOARD_BACK_Z 往前推）
POCKET_CAV_D = 1.9                                # 内腔深度
POCKET_STEP_A = 0.25
POCKET_STEP_B = 0.35
POCKET_CAV_Z0 = BOARD_BACK_Z - POCKET_CAV_D
POCKET_STEP1_Z0 = POCKET_CAV_Z0 - POCKET_STEP_A
POCKET_STEP2_Z0 = POCKET_STEP1_Z0 - POCKET_STEP_B

# 口袋口部导入斜边（两级台阶近似 45° 倒角）
POCKET_LIP1 = 0.5
POCKET_LIP2 = 0.25

# Type-C 走线口：开在顶壁，正对板短边中央的座子。
# 座子焊在元件面（朝屏幕一侧），高约 3.2mm，占 Z 59.2~62.4，插头从 Y 方向插入。
# 口袋顶端壁（Y 96.65~98.65）+ 外壳顶壁（98~100）合成 3.5mm 深通道，
# 插头插进去 3.5mm 即到位；轴向插拔力由口袋底壁经板传到外壳，板子不会被顶进去。
USB_C_X = CASE_W / 2.0                            # 29.0，板中心
USB_C_W = 18.0                                    # 兼容粗外壳 / 90° 弯头
USB_C_Z0 = BOARD_SURFACE_Z - 3.6                  # 58.8，盖住座子
USB_C_Z1 = BOARD_BACK_Z                           # 64.0，高 5.2mm
USB_C_SLOT = (USB_C_X - USB_C_W / 2, DY1 + 0.1, USB_C_Z0,
              USB_C_X + USB_C_W / 2, CASE_H + 1.0, USB_C_Z1)

# 侧壁散热缝（避开顶壁 Type-C 通道与底部支撑面）
SIDE_VENTS = [(0.0, y, z, WALL, y + 14.0, z + 2.0)
              for z in (42.0, 48.0, 54.0) for y in (30.0, 64.0)]
SIDE_VENTS += [(CASE_W - WALL, y, z, CASE_W, y + 14.0, z + 2.0)
               for z in (42.0, 48.0, 54.0) for y in (30.0, 64.0)]

# 隔板过线孔（杜邦线穿过；避开两侧排针投影区）
PARTITION_HOLES = [(16.0, 32.0, 4.5), (42.0, 32.0, 4.5),
                   (16.0, 66.0, 4.5), (42.0, 66.0, 4.5)]

# ---- 品牌雕刻 --------------------------------------------------------------
# 嘉立创《字体/标识最小细节》表：最小宽度 0.8mm、最小深度 0.8mm、
# 且 宽度:深度 = 1.5:1。故取 单元 1.2mm × 深 0.8mm（比例正好 1.5:1）。
# 相邻格靠 glyph_cells() 补角形成面接触，不留缝（细缝会低于 0.8mm）。
ENGRAVE_D = 0.8
BRAND_TEXT = "KFLOW"
BRAND_X = 11.6                       # 5 字 29 单元 x 1.2 = 34.8mm，居中
BRAND_TOP = 12.0                     # 屏幕下方空白带（开窗下沿 13.2），字高 7x1.2=8.4
SERIAL_TEXT = "KF-001"               # 编号刻在后壳外表面
SERIAL_BACK_X = 8.0                  # 6 字 35 单元 x 1.2 = 42mm，居中
SERIAL_BACK_TOP = 76.0
TEXT_CELL = 1.2

MAX_SIZE = 100.0                     # 长宽高硬上限

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
EPS = 1e-7

# ---------------------------------------------------------------- primitives


class Box:
    def __init__(self, x0, y0, z0, x1, y1, z1):
        self.b = (x0, y0, z0, x1, y1, z1)

    def contains(self, x, y, z):
        x0, y0, z0, x1, y1, z1 = self.b
        return x0 < x < x1 and y0 < y < y1 and z0 < z < z1

    def planes(self):
        x0, y0, z0, x1, y1, z1 = self.b
        return [x0, x1], [y0, y1], [z0, z1]


class Prism:
    """沿 axis 拉伸的多边形柱；poly 为另外两轴的 (u, v) 顶点。"""

    def __init__(self, axis, a0, a1, poly):
        self.axis = axis
        self.a0, self.a1 = a0, a1
        self.poly = poly

    def contains(self, x, y, z):
        if self.axis == "z":
            if not (self.a0 < z < self.a1):
                return False
            u, v = x, y
        elif self.axis == "x":
            if not (self.a0 < x < self.a1):
                return False
            u, v = y, z
        else:
            if not (self.a0 < y < self.a1):
                return False
            u, v = x, z
        inside = False
        n = len(self.poly)
        for i in range(n):
            ui, vi = self.poly[i]
            uj, vj = self.poly[(i + 1) % n]
            if (vi > v) != (vj > v):
                cross = ui + (v - vi) * (uj - ui) / (vj - vi)
                if u < cross:
                    inside = not inside
        return inside

    def planes(self):
        us = [p[0] for p in self.poly]
        vs = [p[1] for p in self.poly]
        if self.axis == "z":
            return us, vs, [self.a0, self.a1]
        if self.axis == "x":
            return [self.a0, self.a1], us, vs
        return us, [self.a0, self.a1], vs


def cylinder(axis, c1, c2, a0, a1, r, segments=CIRCLE_SEGMENTS):
    poly = [
        (c1 + r * math.cos(2 * math.pi * i / segments),
         c2 + r * math.sin(2 * math.pi * i / segments))
        for i in range(segments)
    ]
    return Prism(axis, a0, a1, poly)


# ---------------------------------------------------------------- mesher


def mesh(solids, cuts):
    all_prims = solids + cuts
    xs, ys, zs = set(), set(), set()
    for prim in all_prims:
        px, py, pz = prim.planes()
        # 圆的多边形顶点会产生 1e-15 级重复坐标，必须量化去重，
        # 否则会生成零厚度单元和重复面，导致非流形边。
        xs.update(round(v, 6) for v in px)
        ys.update(round(v, 6) for v in py)
        zs.update(round(v, 6) for v in pz)
    xs, ys, zs = sorted(xs), sorted(ys), sorted(zs)
    nx, ny, nz = len(xs) - 1, len(ys) - 1, len(zs) - 1

    inside = bytearray(nx * ny * nz)
    for i in range(nx):
        x = (xs[i] + xs[i + 1]) / 2
        for j in range(ny):
            y = (ys[j] + ys[j + 1]) / 2
            for k in range(nz):
                z = (zs[k] + zs[k + 1]) / 2
                if any(p.contains(x, y, z) for p in solids) and not any(
                        p.contains(x, y, z) for p in cuts):
                    inside[(i * ny + j) * nz + k] = 1

    def is_in(i, j, k):
        if i < 0 or j < 0 or k < 0 or i >= nx or j >= ny or k >= nz:
            return False
        return inside[(i * ny + j) * nz + k]

    tris = []

    def quad(v0, v1, v2, v3):
        tris.append((v0, v1, v2))
        tris.append((v0, v2, v3))

    for i in range(nx):
        x0, x1 = xs[i], xs[i + 1]
        for j in range(ny):
            y0, y1 = ys[j], ys[j + 1]
            for k in range(nz):
                z0, z1 = zs[k], zs[k + 1]
                if not inside[(i * ny + j) * nz + k]:
                    continue
                if not is_in(i - 1, j, k):
                    quad((x0, y0, z1), (x0, y1, z1), (x0, y1, z0), (x0, y0, z0))
                if not is_in(i + 1, j, k):
                    quad((x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1))
                if not is_in(i, j - 1, k):
                    quad((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1))
                if not is_in(i, j + 1, k):
                    quad((x0, y1, z1), (x1, y1, z1), (x1, y1, z0), (x0, y1, z0))
                if not is_in(i, j, k - 1):
                    quad((x0, y1, z0), (x1, y1, z0), (x1, y0, z0), (x0, y0, z0))
                if not is_in(i, j, k + 1):
                    quad((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1))
    return tris, (xs[0], ys[0], zs[0], xs[-1], ys[-1], zs[-1])


def write_stl(path, tris):
    with open(path, "wb") as f:
        f.write(b"KFlow Terminal enclosure".ljust(80, b"\0"))
        f.write(struct.pack("<I", len(tris)))
        for a, b, c in tris:
            u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
            v = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
            n = (u[1] * v[2] - u[2] * v[1],
                 u[2] * v[0] - u[0] * v[2],
                 u[0] * v[1] - u[1] * v[0])
            length = math.sqrt(sum(t * t for t in n)) or 1.0
            n = tuple(t / length for t in n)
            values = n + a + b + c
            f.write(struct.pack("<12fH", *values, 0))


def mesh_bounds(tris):
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zs = [v[2] for t in tris for v in t]
    return min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)


def signed_volume(tris):
    """封闭曲面的有符号体积；法线朝外时为正。"""
    total = 0.0
    for a, b, c in tris:
        total += (a[0] * (b[1] * c[2] - b[2] * c[1])
                  - a[1] * (b[0] * c[2] - b[2] * c[0])
                  + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
    return total


def check_watertight(tris):
    edges = {}
    for a, b, c in tris:
        for p, q in ((a, b), (b, c), (c, a)):
            kp = tuple(round(t, 6) for t in p)
            kq = tuple(round(t, 6) for t in q)
            key = (kp, kq) if kp < kq else (kq, kp)
            edges[key] = edges.get(key, 0) + 1
    bad = [k for k, v in edges.items() if v != 2]
    return len(bad), len(edges)


# ---------------------------------------------------------------- engraving

# 5x7 点阵字体：只需要编号里会出现的字符（大写字母 + 数字 + 连字符）
FONT5x7 = {
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01111", "10000", "10000", "10111", "10001", "10001", "01111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "J": ("00111", "00010", "00010", "00010", "00010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
}


def glyph_cells(ch):
    """取字符点阵，并把"只在对角相接"的格子补成面接触。

    四连通补角是为了让 CSG 不产生只共享一条边的两个体，
    这样笔画可以不留缝地连在一起，最薄处就是 1 个单元（>=0.8mm）。
    """
    rows = FONT5x7.get(ch)
    if rows is None:
        return set()
    cells = {(r, c) for r, row in enumerate(rows)
             for c, bit in enumerate(row) if bit == "1"}
    changed = True
    while changed:
        changed = False
        for r, c in list(cells):
            for dr, dc in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
                r2, c2 = r + dr, c + dc
                if (r2, c2) in cells and (r + dr, c) not in cells \
                        and (r, c + dc) not in cells:
                    cells.add((r + dr, c))
                    changed = True
    return cells


def text_cuts(text, x0, y_top, cell, depth, side="front"):
    """把字符串刻成凹雕：每个亮点一个小方块。

    相邻格直接贴合（不留缝），靠 glyph_cells 的补角保证流形。
    side="front" 从正面切入；side="back" 从 CASE_D 表面往里切。
    """
    if side == "front":
        z0, z1 = -1.0, depth
    else:
        z0, z1 = CASE_D - depth, CASE_D + 1.0
    cuts = []
    for ci, ch in enumerate(text.upper()):
        for r, c in sorted(glyph_cells(ch)):
            px = x0 + (ci * 6 + c) * cell
            py = y_top - r * cell
            cuts.append(Box(px, py - cell, z0, px + cell, py, z1))
    return cuts


# ---------------------------------------------------------------- parts


def front_bezel():
    """前面板：压在屏幕板正面，四角 M3 沉头螺丝穿过屏幕板四孔进入立柱。"""
    solids = [Box(0, 0, 0, CASE_W, CASE_H, FRONT_T)]
    cuts = [Box(WIN_X0, WIN_Y0, -1, WIN_X1, WIN_Y1, FRONT_T + 1)]
    for cx, cy in SCREEN_POSTS:
        cuts.append(cylinder("z", cx, cy, -1, FRONT_T + 1, M3_HOLE_R))
        cuts.append(cylinder("z", cx, cy, -1, CBORE_D, CBORE_R))
    cuts.extend(text_cuts(BRAND_TEXT, BRAND_X, BRAND_TOP, TEXT_CELL, ENGRAVE_D))
    return solids, cuts


def partition():
    """绝缘隔板：四角缺口套在 4 根立柱上，中间 4 个过线孔。"""
    solids = [Box(WALL, WALL, PARTITION_Z0,
                  CASE_W - WALL, CASE_H - WALL, PARTITION_Z1)]
    cuts = []
    for cx, cy, r in PARTITION_HOLES:
        cuts.append(cylinder("z", cx, cy, PARTITION_Z0 - 1,
                             PARTITION_Z1 + 1, r))
    for cx, cy in SCREEN_POSTS:
        cuts.append(cylinder("z", cx, cy, PARTITION_Z0 - 1,
                             PARTITION_Z1 + 1, PARTITION_POST_HOLE_R))
    return solids, cuts


def back_box():
    """后壳：四壁 + 后壁 + 4 根立柱 + ESP32 定位口袋 + 开口。"""
    # 四壁从屏幕板背面 Z=7 起（前面板 0~3 + 屏幕板 3~7 叠在它前面）
    solids = [
        Box(0, 0, SCREEN_BACK_Z, WALL, CASE_H, CASE_D),                # 左壁
        Box(CASE_W - WALL, 0, SCREEN_BACK_Z, CASE_W, CASE_H, CASE_D),  # 右壁
        Box(WALL, 0, SCREEN_BACK_Z, CASE_W - WALL, WALL, CASE_D),      # 底壁
        Box(WALL, CASE_H - WALL, SCREEN_BACK_Z,
            CASE_W - WALL, CASE_H, CASE_D),                            # 顶壁
        Box(WALL, WALL, BOARD_BACK_Z,
            CASE_W - WALL, CASE_H - WALL, CASE_D),                     # 后壁
    ]
    # 4 根立柱：前端承接前面板螺丝，末端顶住隔板
    for cx, cy in SCREEN_POSTS:
        solids.append(cylinder("z", cx, cy, SCREEN_POST_Z0, SCREEN_POST_Z1,
                               SCREEN_POST_R))

    # ESP32 定位口袋四壁（从后壁内侧向前伸 2.4mm）
    px0, px1 = POCKET_X0 - POCKET_WALL, POCKET_X1 + POCKET_WALL
    py0 = POCKET_Y0 - POCKET_WALL
    solids.append(Box(px0, py0, POCKET_Z0, POCKET_X0, POCKET_TOP_Y1,
                      BOARD_BACK_Z))                                   # 左
    solids.append(Box(POCKET_X1, py0, POCKET_Z0, px1, POCKET_TOP_Y1,
                      BOARD_BACK_Z))                                   # 右
    solids.append(Box(px0, py0, POCKET_Z0, px1, POCKET_Y0,
                      BOARD_BACK_Z))                                   # 下
    solids.append(Box(px0, POCKET_Y1, POCKET_Z0, px1, POCKET_TOP_Y1,
                      BOARD_BACK_Z))                                   # 上

    cuts = []
    # 立柱 M3 螺纹底孔（只前端，用于前面板螺丝）
    for cx, cy in SCREEN_POSTS:
        cuts.append(cylinder("z", cx, cy, SCREEN_POST_Z0 - 1,
                             SCREEN_POST_Z0 + POST_THREAD_DEPTH, POST_THREAD_R))
    # 口袋内腔 + 两级导入台阶
    cuts.append(Box(POCKET_X0, POCKET_Y0, POCKET_CAV_Z0,
                    POCKET_X1, POCKET_Y1, BOARD_BACK_Z))
    cuts.append(Box(POCKET_X0 - POCKET_LIP2, POCKET_Y0 - POCKET_LIP2,
                    POCKET_STEP1_Z0,
                    POCKET_X1 + POCKET_LIP2, POCKET_Y1 + POCKET_LIP2,
                    POCKET_CAV_Z0))
    cuts.append(Box(POCKET_X0 - POCKET_LIP1, POCKET_Y0 - POCKET_LIP1,
                    POCKET_STEP2_Z0,
                    POCKET_X1 + POCKET_LIP1, POCKET_Y1 + POCKET_LIP1,
                    POCKET_STEP1_Z0))
    # Type-C 通道（穿过口袋顶端壁 + 外壳顶壁）
    cuts.append(Box(*USB_C_SLOT))
    # 侧壁散热缝
    for spec in SIDE_VENTS:
        cuts.append(Box(*spec))
    # 编号刻在后壁外表面（后壁 2mm，凹 0.8 后剩 1.2mm）
    cuts.extend(text_cuts(SERIAL_TEXT, SERIAL_BACK_X, SERIAL_BACK_TOP,
                          TEXT_CELL, ENGRAVE_D, side="back"))
    return solids, cuts


# 嘉立创《3D模型设计规范》数值（件尺寸 50~100mm 档，按最严材料取值）
JLC_MIN_WALL = 2.0          # 树脂1.5/全彩2.0/尼龙2.0/金属2.0/FDM1.6/工程塑料2.0；推荐2.0
JLC_MIN_ENGRAVE_W = 0.8     # 字体/标识最小宽度
JLC_MIN_ENGRAVE_D = 0.8     # 字体/标识最小深度
JLC_MAX_HOLE_RATIO = 3.0    # 孔深 / 孔径 建议 <= 3:1
JLC_MAX_POST_HD = 5.0       # D>=5mm 柱：高/径 <= 5 且 高 <= 30mm
JLC_MAX_POST_H = 30.0


def audit():
    """按嘉立创《3D模型设计规范》核对尺寸上限与最薄特征。"""
    print("一、外形尺寸（上限 100mm，长宽高都要满足）")
    bad = []
    for name, val in (("宽 X", CASE_W), ("长 Y", CASE_H), ("厚 Z", CASE_D)):
        ok = val <= MAX_SIZE + 1e-9
        print(f"  [{'OK ' if ok else 'NG '}] {name}: {val:.2f}mm")
        if not ok:
            bad.append(name)

    feats = [
        ("前后侧壁厚", WALL, ">=", JLC_MIN_WALL),
        ("前面板厚度", FRONT_T, ">=", JLC_MIN_WALL),
        ("后壁厚度", CASE_D - BOARD_BACK_Z, ">=", JLC_MIN_WALL),
        ("绝缘隔板厚", PARTITION_Z1 - PARTITION_Z0, ">=", JLC_MIN_WALL),
        ("ESP32 口袋壁厚", POCKET_WALL, ">=", JLC_MIN_WALL),
        ("ESP32 口袋壁高", POCKET_H, ">=", JLC_MIN_WALL),
        ("散热缝缝宽", 2.0, ">=", JLC_MIN_WALL),
        ("雕刻点阵单元(宽)", TEXT_CELL, ">=", JLC_MIN_ENGRAVE_W),
        ("雕刻深度", ENGRAVE_D, ">=", JLC_MIN_ENGRAVE_D),
        ("前面板雕刻后剩厚", FRONT_T - ENGRAVE_D, ">=", 1.2),
        ("后壁雕刻后剩厚", (CASE_D - BOARD_BACK_Z) - ENGRAVE_D, ">=", 1.2),
        ("螺纹孔深/孔径", POST_THREAD_DEPTH / (2 * POST_THREAD_R), "<=",
         JLC_MAX_HOLE_RATIO),
        ("立柱高/直径", (SCREEN_POST_Z1 - SCREEN_POST_Z0) / (2 * SCREEN_POST_R),
         "<=", JLC_MAX_POST_HD),
        ("立柱高度", SCREEN_POST_Z1 - SCREEN_POST_Z0, "<=", JLC_MAX_POST_H),
        ("沉孔外缘到板边余量", SCREEN_POSTS[0][0] - CBORE_R, ">=", 1.2),
    ]
    print("二、嘉立创工艺核对（壁厚/特征尺寸）")
    for name, val, op, limit in feats:
        ok = (val >= limit - 1e-9) if op == ">=" else (val <= limit + 1e-9)
        print(f"  [{'OK ' if ok else 'NG '}] {name}: {val:.2f} (要求 {op} {limit})")
        if not ok:
            bad.append(name)
    ratio = TEXT_CELL / ENGRAVE_D
    ok = abs(ratio - 1.5) < 0.3
    print(f"  [{'OK ' if ok else 'NG '}] 雕刻宽/深比: {ratio:.2f}:1 (要求 1.5:1)")
    if not ok:
        bad.append("雕刻宽深比")
    if bad:
        raise SystemExit("以下项不满足要求，请调整：" + "、".join(bad))


def shift_tris(tris, dx=0.0, dy=0.0, dz=0.0):
    """平移三角片（用于拼版排布）。"""
    return [tuple((p[0] + dx, p[1] + dy, p[2] + dz) for p in tri) for tri in tris]


def flip_tris_z(tris, plane):
    """关于 Z=plane 镜像，同时反转绕向，保持法线朝外。"""
    out = []
    for a, b, c in tris:
        out.append(((a[0], a[1], 2 * plane - a[2]),
                    (c[0], c[1], 2 * plane - c[2]),
                    (b[0], b[1], 2 * plane - b[2])))
    return out


COMBINED_GAP = 6.0     # 拼版时两件的间距（mm）


def combined_front_partition():
    """拼版文件：前面板 + 隔板并排放在同一平面（Z=0 贴平台），两个独立实体。

    只为了少传一个文件；两件之间不连接（物理上也不可能连成一件——
    中间隔着一整排 28mm 高的屏幕排针）。嘉立创可能按"拼接件"加收 0.5 元/个。
    """
    bezel = mesh(*front_bezel())[0]
    # 前面板：正面（雕刻面 Z=0）朝上，背面平贴平台
    bezel = flip_tris_z(bezel, FRONT_T / 2.0)
    part = shift_tris(mesh(*partition())[0],
                      dx=CASE_W + COMBINED_GAP, dz=-PARTITION_Z0)
    return bezel + part


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    audit()
    print(f"屏幕排针尖端 Z={SCREEN_PIN_TIP:.1f}, 隔板 "
          f"Z={PARTITION_Z0:.1f}~{PARTITION_Z1:.1f}, "
          f"板排针尖端 Z={BOARD_PIN_FRONT_Z:.1f}")
    print(f"净空：屏排针→隔板 {SCREEN_TO_PARTITION:.1f}mm, "
          f"隔板→板排针 {PARTITION_TO_BOARD:.1f}mm, "
          f"排针间距 {PIN_TO_PIN_GAP:.1f}mm")
    print(f"ESP32 口袋：X {POCKET_X0:.1f}~{POCKET_X1:.1f}, "
          f"Y {POCKET_Y0:.1f}~{POCKET_Y1:.1f}, 单边间隙 {POCKET_CLR}mm")
    if SCREEN_TO_PARTITION < 0.5 or PARTITION_TO_BOARD < 0.5:
        raise SystemExit("排针与隔板净空不足 0.5mm，请调整 Z 布局")
    jlc_dir = os.path.join(OUT_DIR, "for-jlc")
    os.makedirs(jlc_dir, exist_ok=True)
    for name, builder in (("front_bezel.stl", front_bezel),
                          ("partition.stl", partition),
                          ("back_box.stl", back_box)):
        solids, cuts = builder()
        tris, _ = mesh(solids, cuts)
        path = os.path.join(OUT_DIR, name)
        write_stl(path, tris)
        shutil.copy2(path, os.path.join(jlc_dir, name))
        bad, total = check_watertight(tris)
        bbox = mesh_bounds(tris)
        vol = signed_volume(tris)
        print(f"{name}: {len(tris)} triangles, bbox "
              f"{bbox[3]-bbox[0]:.1f}x{bbox[4]-bbox[1]:.1f}x{bbox[5]-bbox[2]:.1f}mm, "
              f"open edges={bad}/{total}, volume={vol:.0f}mm3")
        if bad:
            raise SystemExit(f"{name} 不是流形，请检查参数")
        if vol <= 0:
            raise SystemExit(f"{name} 三角片法线朝内，切片器可能识别为实体反转")

    # ---- 拼版文件：前面板 + 隔板同一个 STL --------------------------------
    combo_dir = os.path.join(OUT_DIR, "for-jlc-2件")
    os.makedirs(combo_dir, exist_ok=True)
    cname = "front_bezel+partition.stl"
    ctris = combined_front_partition()
    cpath = os.path.join(OUT_DIR, cname)
    write_stl(cpath, ctris)
    shutil.copy2(cpath, os.path.join(combo_dir, cname))
    shutil.copy2(os.path.join(OUT_DIR, "back_box.stl"),
                 os.path.join(combo_dir, "back_box.stl"))
    bad, total = check_watertight(ctris)
    bbox = mesh_bounds(ctris)
    vol = signed_volume(ctris)
    print(f"{cname}: {len(ctris)} triangles, bbox "
          f"{bbox[3]-bbox[0]:.1f}x{bbox[4]-bbox[1]:.1f}x{bbox[5]-bbox[2]:.1f}mm, "
          f"open edges={bad}/{total}, volume={vol:.0f}mm3, 2 个独立实体")
    if bad:
        raise SystemExit(f"{cname} 不是流形，请检查拼版排布")
    if vol <= 0:
        raise SystemExit(f"{cname} 三角片法线朝内")


if __name__ == "__main__":
    main()
