#!/usr/bin/env python3
"""KFlow Terminal 外壳生成器（零依赖）。

按 PARAMETERS 区的尺寸生成三个流形 STL：
  - front_bezel.stl  前面板（开窗 + 4 个 M3 通孔）
  - partition.stl    绝缘隔板（把屏幕排针与开发板排针物理隔开，带过线孔）
  - back_box.stl     后壳（屏/板支柱、走线腔、侧面开口、散热槽）

布尔运算采用「平面分割 + 点包含测试」：收集所有基本体表面所在的平面，
把空间切成单元，判断单元中心是否在 solids 内且不在 cuts 内，只输出边界面的三角片。
结果为闭合流形（每个边恰好被两个三角形共享），可直接上传嘉立创。

改尺寸：只改 PARAMETERS 区，然后 python3 build_case.py 重新生成。
"""

import math
import os
import struct

# ---------------------------------------------------------------- PARAMETERS
# 实测尺寸（用户提供 2026-11-27）：
#   屏幕带板 58 x 100mm；屏幕本体长 80mm；上边距板 8mm、下边距板 13mm
#   屏幕板四孔中心距板角 4mm（水平、垂直各 4mm）
#   ESP32-S3 板 75 x 35mm（竖放，长边沿 Y）；排针 + 连接母线共 25mm
# 未实测、按常见值暂取：屏幕宽 48mm、屏幕模块厚 4mm、板厚 1.6mm、板孔距角 3mm

# 外壳外形（X=宽，Y=高，Z=厚；Z=0 为正面，向背面增大）
CASE_W = 63.0          # 58 板宽 + 2x0.5 间隙 + 2x2 壁厚
CASE_H = 105.0         # 100 板长 + 2x0.5 间隙 + 2x2 壁厚
WALL = 2.0
FRONT_T = 3.0

# 屏幕模块带板：在外壳内腔居中
SCREEN_BOARD_W = 58.0
SCREEN_BOARD_H = 100.0
SCREEN_BOARD_T = 4.0                              # 未实测
BX0 = (CASE_W - SCREEN_BOARD_W) / 2.0             # 2.5
BY0 = (CASE_H - SCREEN_BOARD_H) / 2.0             # 2.5
BX1, BY1 = BX0 + SCREEN_BOARD_W, BY0 + SCREEN_BOARD_H   # 60.5, 102.5

# 屏幕本体：宽未实测暂取 48；长 80；下边距板 13 -> 上边距板 7~8（自洽）
SCREEN_W = 48.0                                   # 未实测
SCREEN_H = 80.0
SX0 = BX0 + (SCREEN_BOARD_W - SCREEN_W) / 2.0     # 7.5
SY0 = BY0 + 13.0                                  # 15.5
SX1, SY1 = SX0 + SCREEN_W, SY0 + SCREEN_H         # 55.5, 95.5

# 开窗 = 屏幕本体外框（不能压住屏幕四边，否则触摸四边校准失败）
WIN_X0, WIN_X1 = SX0, SX1
WIN_Y0, WIN_Y1 = SY0, SY1

# 屏幕板四孔：孔心距板角 4mm
SCREEN_POSTS = [(BX0 + 4, BY0 + 4), (BX1 - 4, BY0 + 4),
                (BX0 + 4, BY1 - 4), (BX1 - 4, BY1 - 4)]
# -> (6.5,6.5) (56.5,6.5) (6.5,98.5) (56.5,98.5)

# ESP32-S3 板 75x35 竖放（长边沿 Y，否则 75>58 装不进屏幕投影）
# 关键：板短边（USB-C 所在端）必须贴住顶壁内侧 Y=103，座子口正对顶开口。
# 这样插头穿过 2mm 壁厚就到位，插拔力由顶壁直接承受，不靠 M2 螺丝硬扛。
# 板四孔关于中心 180° 对称 —— 若你的 USB-C 在另一端，把板翻转 180° 即可，孔位不变。
BOARD_W = 35.0
BOARD_H = 75.0
BOARD_T = 1.6
DX0 = (CASE_W - BOARD_W) / 2.0                    # 14
DY1 = CASE_H - WALL - 0.5                         # 102.5（板上端距顶壁内侧 0.5mm 装配间隙）
DY0 = DY1 - BOARD_H                               # 27.5（板下端）
DX1 = DX0 + BOARD_W                               # 49
BOARD_POSTS = [(DX0 + 3, DY0 + 3), (DX1 - 3, DY0 + 3),
               (DX0 + 3, DY1 - 3), (DX1 - 3, DY1 - 3)]  # 孔位未实测

M3_HOLE_R = 1.6          # M3 通孔，含光固化打印余量
M2_HOLE_R = 1.2          # 开发板 M2 孔
SCREEN_POST_R = 3.0
BOARD_POST_R = 2.8
CIRCLE_SEGMENTS = 16     # 圆孔多边形近似段数

# Z 布局（从前往后；两侧排针各 25mm，隔板完全隔开）
#   前面板     Z = 0 ~ 3
#   屏幕模块   Z = 3 ~ 7     （厚 4）
#   屏幕排针   Z = 7 ~ 32    （25mm，含连接母线）
#   净空       Z = 32 ~ 33.5
#   绝缘隔板   Z = 33.5 ~ 35 （1.5mm 实心）
#   净空       Z = 35 ~ 36.5
#   开发板排针 Z = 36.5 ~ 61.5（25mm，朝屏）
#   开发板     Z = 61.5 ~ 63.1
#   后壁       Z = 66 ~ 68
# 两侧排针尖端相距 36.5 - 32 = 4.5mm，中间有 1.5mm 实心隔板，绝不会接触。
SCREEN_BACK_Z = FRONT_T + SCREEN_BOARD_T                    # 7.0
SCREEN_PIN_LEN = 25.0                                       # 实测：含连接母线
SCREEN_PIN_TIP = SCREEN_BACK_Z + SCREEN_PIN_LEN             # 32.0
PARTITION_Z0, PARTITION_Z1 = 33.5, 35.0                     # 绝缘隔板
BOARD_PIN_FRONT_Z = PARTITION_Z1 + 1.5                      # 36.5 板排针尖端
BOARD_PIN_LEN = 25.0                                        # 实测：含连接母线
BOARD_SURFACE_Z = BOARD_PIN_FRONT_Z + BOARD_PIN_LEN         # 61.5 板正面
BOARD_BACK_Z = BOARD_SURFACE_Z + BOARD_T                    # 63.1
CASE_D = 68.0                                               # 后壁内表面 66

# 净空校验值
SCREEN_TO_PARTITION = PARTITION_Z0 - SCREEN_PIN_TIP        # 1.5mm
PARTITION_TO_BOARD = BOARD_PIN_FRONT_Z - PARTITION_Z1      # 1.5mm
PIN_TO_PIN_GAP = BOARD_PIN_FRONT_Z - SCREEN_PIN_TIP        # 4.5mm

# 支柱：屏支柱从屏幕背面起（不穿屏幕板孔），到隔板后表面止；两端攻 M3 内螺纹
#   前端 Z=7：螺丝穿过屏幕板孔拧入，固定屏幕
#   后端 Z=35：隔板四角 ⌀7 孔从前往后套过 ⌀6 支柱，推到底后
#              用 M3 螺丝 + ⌀10 大垫片从隔板前方压紧（垫片大于让位孔）
# 装配顺序：隔板先套入压紧 -> 屏幕板 -> 前面板 -> 开发板（后装不挡隔板路径）
SCREEN_POST_Z0, SCREEN_POST_Z1 = SCREEN_BACK_Z, PARTITION_Z1   # 7 -> 35
POST_THREAD_R = 1.3                                            # M3 螺纹底孔 ⌀2.6
POST_THREAD_DEPTH = 10.0                                       # 两端螺纹深度
PARTITION_POST_HOLE_R = SCREEN_POST_R + 0.5                    # ⌀7 隔板让位孔
BOARD_POST_Z0, BOARD_POST_Z1 = BOARD_SURFACE_Z, CASE_D - WALL

# 隔板过线孔（杜邦线穿过）。屏幕排针在屏幕板边缘，过线孔走中间避开。
PARTITION_HOLES = [(16.0, 40.0, 4.5), (47.0, 40.0, 4.5),
                   (16.0, 65.0, 4.5), (47.0, 65.0, 4.5)]  # (x, y, r)

# 侧面开口（跟随 Z 布局）
LEFT_CABLE = (0.0, 10.0, 12.0, WALL, 26.0, 31.0)           # 屏幕侧走线
RIGHT_ACCESS = (CASE_W - WALL, 10.0, 12.0, CASE_W, 36.0, 31.0)
BOARD_BUTTON = (CASE_W - WALL, 10.0, 56.0, CASE_W, 36.0, 66.0)  # BOOT/EN（下端）
BOARD_BUTTON_TOP = (CASE_W - WALL, CASE_H - 18.0, 56.0, CASE_W,
                    CASE_H, 66.0)  # 板上端贴顶壁，BOOT/EN 口跟着上移到 Y=87~105
BACK_POWER_SLOT = (22.0, 2.0, CASE_D - WALL, 41.0, 7.0, CASE_D)
BACK_VENTS = [(22.0, 48.0, 51.0), (22.0, 58.0, 61.0)]      # (x0, y0, y1)
# 底壁散热缝避开底部 Type-C 口（Z=56.5~67）
BOTTOM_VENTS = [(20.0, 46.0, z) for z in (10.0, 14.0, 18.0, 48.0, 52.0)]

# Type-C 供电/烧录口：ESP32-S3 板竖放（35宽 x 75长），USB-C 座焊在板短边中央。
# 座子在上端（Y=DY1=90）还是下端（Y=DY0=15）未实测 -> 上下壁各开一个口：
#   顶部口 = 主走线口，线从上方出，桌面摆放不顶住（推荐接法）
#   底部口 = 兼容预留，座子在下端时从底部插（此时设备需垫高或侧躺）
# 之前开在左侧壁 X=0 是错的，方向差 90°，插头够不到座子。
USB_C_X = (DX0 + DX1) / 2.0          # 31.5，板中心
USB_C_W = 18.0                       # 开口宽：13 -> 18mm，兼容粗外壳/90°弯头
USB_C_Z0, USB_C_Z1 = 56.5, 67.0      # 高度 10.5mm（原 9.5），覆盖板区 61.5~63.1 + 插头
USB_C_SLOT_TOP = (USB_C_X - USB_C_W / 2, CASE_H - WALL, USB_C_Z0,
                  USB_C_X + USB_C_W / 2, CASE_H, USB_C_Z1)   # 顶壁开口
USB_C_SLOT_BOTTOM = (USB_C_X - USB_C_W / 2, 0.0, USB_C_Z0,
                     USB_C_X + USB_C_W / 2, WALL, USB_C_Z1)  # 底壁兼容口

# 座子背托：顶壁内侧往前伸两块托板，紧贴板顶端背面（Z=63.1）。
# 左右各一块，中间 X=22.5~40.5 留空给 USB-C 座本体（座子从板背面凸出 ~2mm，
# 整块背托会撞座子）。顶住板顶端不后仰；轴向插拔力仍由 4 颗 M2 螺丝承担。
USB_BACKSTOP_Y0 = DY1 - 8.0                       # 94.5，托住板顶端 8mm
USB_BACKSTOP_Y1 = CASE_H - WALL                   # 103，与顶壁连成一体
USB_BACKSTOP_Z0 = BOARD_BACK_Z                    # 63.1，紧贴板背面
USB_BACKSTOP_Z1 = BOARD_BACK_Z + 2.0              # 65.1，厚 2mm
USB_BACKSTOPS = [
    (DX0 + 4.0, USB_BACKSTOP_Y0, USB_BACKSTOP_Z0,
     USB_C_X - USB_C_W / 2, USB_BACKSTOP_Y1, USB_BACKSTOP_Z1),   # 左 18~22.5
    (USB_C_X + USB_C_W / 2, USB_BACKSTOP_Y0, USB_BACKSTOP_Z0,
     DX1 - 4.0, USB_BACKSTOP_Y1, USB_BACKSTOP_Z1),               # 右 40.5~45
]

# 前面板 logo + 编号：刻在屏幕下方空白带（Y=9~15.5），凹雕 0.6mm
ENGRAVE_D = 0.6
LOGO_X, LOGO_Y = 10.0, 9.5           # 徽章框左下角
LOGO_W, LOGO_H = 9.0, 5.5
FRAME_T = 0.7                        # 徽章边框宽度
SERIAL_TEXT = "KF-001"               # 编号，可改
TEXT_X, TEXT_TOP = 21.5, 14.8        # 文字左上角（点阵 Y 从上往下）
TEXT_CELL = 0.72                     # 点阵单元 mm
CHAR_GAP = 1                         # 字符间距（单元数）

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


def text_cuts(text, x0, y_top, cell, depth):
    """把字符串刻成凹雕：每个亮点一个小方块，从正面切入 depth。"""
    cuts = []
    for ci, ch in enumerate(text.upper()):
        rows = FONT5x7.get(ch)
        if rows is None:
            continue
        for r, row in enumerate(rows):
            for c, bit in enumerate(row):
                if bit != "1":
                    continue
                px = x0 + (ci * 6 + c) * cell
                py = y_top - r * cell
                # 点阵方块四周留细缝，避免对角相邻的两块只共享一个角点，
                # 那种点接触在 CSG 里会产生 4 面共一条边的非流形。
                gap = cell * 0.06
                cuts.append(Box(px + gap, py - cell + gap, -1,
                                px + cell - gap, py - gap, depth))
    return cuts


def logo_cuts(x0, y0, w, h, depth):
    """KFlow 徽章：圆角方框 + 大 K（对应 static/brand-k.png）。"""
    cuts = []
    # 方框四边
    cuts.append(Box(x0, y0, -1, x0 + w, y0 + FRAME_T, depth))
    cuts.append(Box(x0, y0 + h - FRAME_T, -1, x0 + w, y0 + h, depth))
    cuts.append(Box(x0, y0 + FRAME_T, -1, x0 + FRAME_T, y0 + h - FRAME_T, depth))
    cuts.append(Box(x0 + w - FRAME_T, y0 + FRAME_T, -1,
                    x0 + w, y0 + h - FRAME_T, depth))
    # 框内 K：5x7 点阵放大到内框高度
    inner_h = h - 2 * FRAME_T
    cell = inner_h / 7.0
    kx = x0 + FRAME_T + (w - 2 * FRAME_T - 5 * cell) / 2.0
    ky = y0 + h - FRAME_T
    cuts.extend(text_cuts("K", kx, ky, cell, depth))
    return cuts


# ---------------------------------------------------------------- parts


def front_bezel():
    solids = [Box(0, 0, 0, CASE_W, CASE_H, FRONT_T)]
    cuts = [Box(WIN_X0, WIN_Y0, -1, WIN_X1, WIN_Y1, FRONT_T + 1)]
    for cx, cy in SCREEN_POSTS:
        cuts.append(cylinder("z", cx, cy, -1, FRONT_T + 1, M3_HOLE_R))
    # 品牌雕刻：屏幕下方空白带
    cuts.extend(logo_cuts(LOGO_X, LOGO_Y, LOGO_W, LOGO_H, ENGRAVE_D))
    cuts.extend(text_cuts(SERIAL_TEXT, TEXT_X, TEXT_TOP, TEXT_CELL, ENGRAVE_D))
    return solids, cuts


def partition():
    """绝缘隔板：填满内腔截面，4 个过线孔 + 四角支柱让位孔。"""
    solids = [Box(WALL, WALL, PARTITION_Z0,
                  CASE_W - WALL, CASE_H - WALL, PARTITION_Z1)]
    cuts = []
    for cx, cy, r in PARTITION_HOLES:
        cuts.append(cylinder("z", cx, cy, PARTITION_Z0 - 1,
                             PARTITION_Z1 + 1, r))
    # 四角让位孔：⌀7 套过 ⌀6 屏支柱，隔板从前往后推到位
    for cx, cy in SCREEN_POSTS:
        cuts.append(cylinder("z", cx, cy, PARTITION_Z0 - 1,
                             PARTITION_Z1 + 1, PARTITION_POST_HOLE_R))
    return solids, cuts


def back_box():
    solids = [
        Box(0, 0, FRONT_T, WALL, CASE_H, CASE_D),
        Box(CASE_W - WALL, 0, FRONT_T, CASE_W, CASE_H, CASE_D),
        Box(WALL, 0, FRONT_T, CASE_W - WALL, WALL, CASE_D),
        Box(WALL, CASE_H - WALL, FRONT_T, CASE_W - WALL, CASE_H, CASE_D),
        Box(WALL, WALL, CASE_D - WALL, CASE_W - WALL, CASE_H - WALL, CASE_D),
    ]
    for cx, cy in SCREEN_POSTS:
        solids.append(cylinder("z", cx, cy, SCREEN_POST_Z0, SCREEN_POST_Z1,
                               SCREEN_POST_R))
    for cx, cy in BOARD_POSTS:
        solids.append(cylinder("z", cx, cy, BOARD_POST_Z0, BOARD_POST_Z1,
                               BOARD_POST_R))
    for spec in USB_BACKSTOPS:
        solids.append(Box(*spec))  # USB-C 座左右背托，与顶壁一体，顶住板子
    # 屏支柱 Z=7~35：前端固定屏幕，后端固定隔板（隔板套在柱上，垫片压紧）

    cuts = []
    for cx, cy in SCREEN_POSTS:
        # 前端 M3 螺纹底孔（固定屏幕）
        cuts.append(cylinder("z", cx, cy, SCREEN_POST_Z0 - 1,
                             SCREEN_POST_Z0 + POST_THREAD_DEPTH, POST_THREAD_R))
        # 后端 M3 螺纹底孔（压紧隔板）
        cuts.append(cylinder("z", cx, cy,
                             SCREEN_POST_Z1 - POST_THREAD_DEPTH,
                             SCREEN_POST_Z1 + 1, POST_THREAD_R))
    for cx, cy in BOARD_POSTS:
        cuts.append(cylinder("z", cx, cy, BOARD_POST_Z0 - 1, CASE_D + 1,
                             M2_HOLE_R))
    for spec in (LEFT_CABLE, RIGHT_ACCESS, BOARD_BUTTON, BOARD_BUTTON_TOP,
                 BACK_POWER_SLOT, USB_C_SLOT_TOP, USB_C_SLOT_BOTTOM):
        cuts.append(Box(*spec))
    for x0, y0, y1 in BACK_VENTS:
        cuts.append(Box(x0, y0, CASE_D - WALL, x0 + 30.0, y1, CASE_D + 1))
    for x0, x1, z in BOTTOM_VENTS:
        cuts.append(Box(x0, 0, z, x1, WALL, z + 2.0))
    return solids, cuts


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    print(f"屏排针尖端 Z={SCREEN_PIN_TIP:.1f}, 隔板 "
          f"Z={PARTITION_Z0:.1f}~{PARTITION_Z1:.1f}, "
          f"板排针尖端 Z={BOARD_PIN_FRONT_Z:.1f}")
    print(f"净空：屏排针→隔板 {SCREEN_TO_PARTITION:.1f}mm, "
          f"隔板→板排针 {PARTITION_TO_BOARD:.1f}mm, "
          f"排针间距 {PIN_TO_PIN_GAP:.1f}mm")
    if SCREEN_TO_PARTITION < 0.5 or PARTITION_TO_BOARD < 0.5:
        raise SystemExit("排针与隔板净空不足 0.5mm，请调整 Z 布局")
    for name, builder in (("front_bezel.stl", front_bezel),
                          ("partition.stl", partition),
                          ("back_box.stl", back_box)):
        solids, cuts = builder()
        tris, _ = mesh(solids, cuts)
        path = os.path.join(OUT_DIR, name)
        write_stl(path, tris)
        bad, total = check_watertight(tris)
        bbox = mesh_bounds(tris)
        vol = signed_volume(tris)
        print(f"{name}: {len(tris)} triangles, bbox "
              f"{bbox[3]-bbox[0]:.0f}x{bbox[4]-bbox[1]:.0f}x{bbox[5]-bbox[2]:.0f}mm, "
              f"open edges={bad}/{total}, volume={vol:.0f}mm3")
        if bad:
            raise SystemExit(f"{name} 不是流形，请检查参数")
        if vol <= 0:
            raise SystemExit(f"{name} 三角片法线朝内，切片器可能识别为实体反转")


if __name__ == "__main__":
    main()
