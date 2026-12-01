#!/usr/bin/env python3
"""生成外壳预览图（需要 Pillow）。

按 build_case.py 的同一组参数画工程示意图：
  1. 前面板正视（开窗 / 4 个沉头孔 / KFLOW 雕刻）
  2. 侧视剖面（叠层关系 / 排针隔离 / ESP32 定位口袋）
  3. 后壳内腔正视（ESP32 从前方放进口袋 / 4 根立柱 / Type-C 通道）
  4. 绝缘隔板正视（四角让位缺口 / 过线孔）

用法：.venv/bin/python render_preview.py
输出：preview.png
"""

import os

from PIL import Image, ImageDraw, ImageFont

import build_case as bc

HERE = os.path.dirname(os.path.abspath(__file__))

FONT_SM = None
FONT_LG = None
FONT_TINY = None

INK = (40, 47, 55)
MUTED = (100, 110, 120)
WARN = (176, 74, 58)


def load_fonts():
    global FONT_SM, FONT_LG, FONT_TINY
    for path in ("/System/Library/Fonts/PingFang.ttc",
                 "/System/Library/Fonts/STHeiti Light.ttc"):
        if os.path.exists(path):
            FONT_TINY = ImageFont.truetype(path, 12)
            FONT_SM = ImageFont.truetype(path, 15)
            FONT_LG = ImageFont.truetype(path, 21)
            return
    FONT_TINY = FONT_SM = FONT_LG = ImageFont.load_default()


# ------------------------------------------------------------------ panel 1


def draw_front(draw, ox, oy, s):
    """前面板正视（Y 向上）。"""
    H = bc.CASE_H

    def box(x0, y0, x1, y1, fill, outline=None, width=2):
        draw.rectangle([ox + x0 * s, oy + (H - y1) * s,
                        ox + x1 * s, oy + (H - y0) * s],
                       fill=fill, outline=outline, width=width)

    box(0, 0, bc.CASE_W, H, (198, 214, 233), (105, 125, 150))
    box(bc.WIN_X0, bc.WIN_Y0, bc.WIN_X1, bc.WIN_Y1, (250, 251, 253),
        (120, 140, 165))

    # 4 个 M3 沉头孔
    for cx, cy in bc.SCREEN_POSTS:
        r = bc.CBORE_R * s
        px, py = ox + cx * s, oy + (H - cy) * s
        draw.ellipse([px - r, py - r, px + r, py + r],
                     fill=(245, 246, 248), outline=(110, 130, 155), width=2)
        r2 = bc.M3_HOLE_R * s
        draw.ellipse([px - r2, py - r2, px + r2, py + r2],
                     fill=(255, 255, 255), outline=(110, 130, 155), width=1)

    # KFLOW 雕刻
    def cell(x, y):
        draw.rectangle([ox + x * s, oy + (H - y - bc.TEXT_CELL) * s,
                        ox + (x + bc.TEXT_CELL) * s, oy + (H - y) * s],
                       fill=(72, 86, 102))

    for ci, ch in enumerate(bc.BRAND_TEXT.upper()):
        for r, c in bc.glyph_cells(ch):
            cell(bc.BRAND_X + (ci * 6 + c) * bc.TEXT_CELL,
                 bc.BRAND_TOP - (r + 1) * bc.TEXT_CELL)

    draw.text((ox, oy + H * s + 14),
              f"前面板 {bc.CASE_W:.0f} x {H:.0f} x {bc.FRONT_T:.0f}",
              fill=INK, font=FONT_SM)
    draw.text((ox, oy + H * s + 34),
              f"开窗 {bc.WIN_X1-bc.WIN_X0:.0f} x {bc.WIN_Y1-bc.WIN_Y0:.0f}；"
              "四角 M3 沉头孔穿过屏幕板四孔",
              fill=MUTED, font=FONT_TINY)
    draw.text((ox, oy + H * s + 52), "屏幕下方刻 KFLOW",
              fill=MUTED, font=FONT_TINY)


# ------------------------------------------------------------------ panel 2


def draw_section(draw, ox, oy, s):
    """侧视剖面：横轴 Z（0 = 正面），纵轴 Y。断面取在排针列上（X≈13）。"""
    H = bc.CASE_H
    D = bc.CASE_D

    def box_z(z0, y0, z1, y1, fill, outline=None, width=1):
        draw.rectangle([ox + z0 * s, oy + (H - y1) * s,
                        ox + z1 * s, oy + (H - y0) * s],
                       fill=fill, outline=outline, width=width)

    def band(z0, y0, z1, y1, fill, line, step=6.0):
        """排针区：底色 + 若干横线表示线束。"""
        box_z(z0, y0, z1, y1, fill, line, 1)
        y = y0 + step / 2
        while y < y1:
            draw.line([(ox + z0 * s + 2, oy + (H - y) * s),
                       (ox + z1 * s - 2, oy + (H - y) * s)],
                      fill=line, width=1)
            y += step

    # 外壳（内腔）
    box_z(bc.SCREEN_BACK_Z, 0, D, H, (252, 253, 255), (95, 108, 122), 2)
    # 后壁
    box_z(bc.BOARD_BACK_Z, 0, D, H, (198, 214, 233), (105, 125, 150), 2)
    # 顶壁 / 底壁
    box_z(bc.SCREEN_BACK_Z, H - bc.WALL, D, H, (198, 214, 233),
          (105, 125, 150), 1)
    box_z(bc.SCREEN_BACK_Z, 0, D, bc.WALL, (198, 214, 233), (105, 125, 150), 1)

    # 前面板
    box_z(0, 0, bc.FRONT_T, H, (198, 214, 233), (105, 125, 150), 2)
    # 屏幕带板
    box_z(bc.FRONT_T, 0, bc.SCREEN_BACK_Z, H, (150, 182, 218), (70, 100, 140), 2)
    # 屏幕排针（板下缘）
    band(bc.SCREEN_BACK_Z, 2.0, bc.SCREEN_PIN_TIP, 11.0,
         (226, 196, 160), (168, 112, 62))
    # 隔板
    box_z(bc.PARTITION_Z0, bc.WALL, bc.PARTITION_Z1, H - bc.WALL,
          (94, 152, 132), (40, 95, 75), 2)
    # ESP32 排针带（25mm 线束区）
    band(bc.BOARD_PIN_FRONT_Z, bc.DY0, bc.BOARD_SURFACE_Z, bc.DY1,
         (233, 219, 196), (170, 130, 90))
    # ESP32 板
    box_z(bc.BOARD_SURFACE_Z, bc.DY0, bc.BOARD_BACK_Z, bc.DY1,
          (176, 206, 166), (70, 110, 60), 2)
    # 定位口袋壁（上、下各一段）
    for y0, y1 in ((bc.POCKET_Y0 - bc.POCKET_WALL, bc.POCKET_Y0),
                   (bc.POCKET_Y1, bc.POCKET_TOP_Y1)):
        box_z(bc.POCKET_Z0, y0, bc.BOARD_BACK_Z, y1,
              (150, 158, 168), (95, 104, 114), 1)
    # USB-C 座（元件面，朝屏幕一侧）
    box_z(bc.USB_C_Z0, bc.DY1 - 2.0, bc.BOARD_SURFACE_Z, bc.DY1,
          (232, 126, 82), (160, 70, 40), 2)
    # 顶壁 Type-C 通道（开口处涂白）
    draw.rectangle([ox + bc.USB_C_Z0 * s, oy + (H - bc.CASE_H) * s,
                    ox + bc.BOARD_BACK_Z * s,
                    oy + (H - (bc.CASE_H - bc.WALL)) * s],
                   fill=(252, 253, 255), outline=(200, 120, 80), width=1)

    # 排针净空标注（两侧各 1.5，标一次即可，避免叠字）
    y_a = oy + (H - 16.0) * s
    draw.line([(ox + bc.SCREEN_PIN_TIP * s, y_a),
               (ox + bc.PARTITION_Z0 * s, y_a)], fill=(200, 60, 50), width=2)
    draw.line([(ox + bc.PARTITION_Z1 * s, y_a),
               (ox + bc.BOARD_PIN_FRONT_Z * s, y_a)],
              fill=(200, 60, 50), width=2)
    draw.text((ox + bc.SCREEN_PIN_TIP * s - 4, y_a + 5),
              f"净空 {bc.SCREEN_TO_PARTITION:.1f} + {bc.PARTITION_TO_BOARD:.1f}",
              fill=(200, 60, 50), font=FONT_TINY)

    draw.text((ox - 10, oy - 30),
              f"侧视剖面（外观厚 {D:.0f}mm，断面过排针列）", fill=INK, font=FONT_SM)
    draw.text((ox - 10, oy - 12),
              f"屏排针尖 {bc.SCREEN_PIN_TIP:.0f} / 隔板 "
              f"{bc.PARTITION_Z0:.0f}~{bc.PARTITION_Z1:.0f} / "
              f"板排针尖 {bc.BOARD_PIN_FRONT_Z:.0f}",
              fill=MUTED, font=FONT_TINY)

    # 图例放在剖面下方
    legend = [
        ((198, 214, 233), f"外壳 壁厚 {bc.WALL:.0f}"),
        ((150, 182, 218), f"屏幕带板 {bc.SCREEN_BOARD_W:.0f}×{bc.SCREEN_BOARD_H:.0f}×{bc.SCREEN_BOARD_T:.0f}"),
        ((216, 172, 122), f"屏排针 {bc.SCREEN_PIN_LEN:.0f}（含母线）"),
        ((94, 152, 132), f"绝缘隔板 {bc.PARTITION_Z1-bc.PARTITION_Z0:.1f}"),
        ((238, 214, 180), f"板排针 {bc.BOARD_PIN_LEN:.0f}（含母线）"),
        ((176, 206, 166), f"ESP32-S3 {bc.BOARD_W:.0f}×{bc.BOARD_H:.0f}×{bc.BOARD_T:.1f}"),
        ((150, 158, 168), f"定位口袋壁 厚 {bc.POCKET_WALL:.0f} 高 {bc.POCKET_H:.1f}"),
        ((232, 126, 82), "USB-C 座（元件面）"),
    ]
    ly = oy + H * s + 20
    for i, (col, text) in enumerate(legend):
        col_x = ox - 10 + (i % 2) * 152
        row = i // 2
        yy = ly + row * 21
        draw.rectangle([col_x, yy, col_x + 12, yy + 12], fill=col,
                       outline=(110, 120, 130))
        draw.text((col_x + 17, yy - 2), text, fill=INK, font=FONT_TINY)


# ------------------------------------------------------------------ panel 3


def draw_interior(draw, ox, oy, s):
    """后壳内腔正视（从前方看进去）：口袋 / 立柱 / Type-C 通道。"""
    H = bc.CASE_H

    def rect(x0, y0, x1, y1, fill=None, outline=None, width=2):
        draw.rectangle([ox + x0 * s, oy + (H - y1) * s,
                        ox + x1 * s, oy + (H - y0) * s],
                       fill=fill, outline=outline, width=width)

    def dashed(x0, y0, x1, y1, col):
        step = 5.0
        x = x0
        while x < x1:
            draw.line([(ox + x * s, oy + (H - y0) * s),
                       (ox + min(x + step, x1) * s, oy + (H - y0) * s)],
                      fill=col, width=1)
            x += step * 2
        x = x0
        while x < x1:
            draw.line([(ox + x * s, oy + (H - y1) * s),
                       (ox + min(x + step, x1) * s, oy + (H - y1) * s)],
                      fill=col, width=1)
            x += step * 2
        y = y0
        while y < y1:
            draw.line([(ox + x0 * s, oy + (H - y) * s),
                       (ox + x0 * s, oy + (H - min(y + step, y1)) * s)],
                      fill=col, width=1)
            draw.line([(ox + x1 * s, oy + (H - y) * s),
                       (ox + x1 * s, oy + (H - min(y + step, y1)) * s)],
                      fill=col, width=1)
            y += step * 2

    rect(0, 0, bc.CASE_W, H, (252, 253, 255), (95, 108, 122))
    rect(0, 0, bc.CASE_W, bc.WALL, (198, 214, 233), None, 0)
    rect(0, H - bc.WALL, bc.CASE_W, H, (198, 214, 233), None, 0)
    rect(0, 0, bc.WALL, H, (198, 214, 233), None, 0)
    rect(bc.CASE_W - bc.WALL, 0, bc.CASE_W, H, (198, 214, 233), None, 0)

    # ESP32 定位口袋
    rect(bc.POCKET_X0 - bc.POCKET_WALL, bc.POCKET_Y0 - bc.POCKET_WALL,
         bc.POCKET_X1 + bc.POCKET_WALL, bc.POCKET_TOP_Y1,
         (176, 206, 166), (70, 110, 60), 2)
    rect(bc.POCKET_X0, bc.POCKET_Y0, bc.POCKET_X1, bc.POCKET_Y1,
         (232, 242, 228), (70, 110, 60), 1)
    draw.text((ox + bc.POCKET_X0 * s + 8, oy + (H - 62) * s),
              "ESP32-S3\n75 × 35", fill=(35, 75, 35), font=FONT_TINY)

    # Type-C 通道（顶壁开口）
    rect(bc.USB_C_SLOT[0], bc.DY1, bc.USB_C_SLOT[3], H,
         (232, 126, 82), (160, 70, 40), 2)

    # 4 根立柱
    for cx, cy in bc.SCREEN_POSTS:
        r = bc.SCREEN_POST_R * s
        px, py = ox + cx * s, oy + (H - cy) * s
        draw.ellipse([px - r, py - r, px + r, py + r],
                     fill=(206, 216, 228), outline=(90, 105, 120), width=2)
        draw.ellipse([px - 1.3 * s, py - 1.3 * s, px + 1.3 * s, py + 1.3 * s],
                     fill=(255, 255, 255), outline=(90, 105, 120), width=1)

    # 隔板位置（虚线）
    dashed(bc.WALL, bc.WALL, bc.CASE_W - bc.WALL, bc.WALL, (120, 160, 140))

    draw.text((ox, oy + H * s + 14),
              f"后壳内腔（从前方看）{bc.CASE_W:.0f} × {H:.0f}", fill=INK,
              font=FONT_SM)
    draw.text((ox, oy + H * s + 34),
              f"绿框 = ESP32 定位口袋 {bc.POCKET_X1-bc.POCKET_X0:.0f}×"
              f"{bc.POCKET_Y1-bc.POCKET_Y0:.0f}，单边 {bc.POCKET_CLR}，无螺丝",
              fill=MUTED, font=FONT_TINY)
    draw.text((ox, oy + H * s + 52),
              f"橙 = 顶部 Type-C {bc.USB_C_W:.0f}×{bc.USB_C_Z1-bc.USB_C_Z0:.1f}；"
              "圆 = 4 根 M3 立柱",
              fill=MUTED, font=FONT_TINY)


# ------------------------------------------------------------------ panel 4


def draw_partition(draw, ox, oy, s):
    """隔板正视：四角让位缺口 + 4 个过线孔。"""
    W = bc.CASE_W - 2 * bc.WALL
    H = bc.CASE_H - 2 * bc.WALL

    draw.rectangle([ox, oy, ox + W * s, oy + H * s],
                   fill=(94, 152, 132), outline=(40, 95, 75), width=2)

    # 四角让位缺口：⌀7 圆套过 ⌀6 立柱，表现为切掉的角
    r = bc.PARTITION_POST_HOLE_R
    for cx, cy in bc.SCREEN_POSTS:
        x, y = cx - bc.WALL, cy - bc.WALL
        x0 = ox + (x - r) * s
        x1 = ox + (x + r) * s
        y1 = oy + (H - (y - r)) * s
        y0 = oy + (H - (y + r)) * s
        draw.rectangle([max(ox, x0), max(oy, y0),
                        min(ox + W * s, x1), min(oy + H * s, y1)],
                       fill=(247, 248, 250), outline=(200, 100, 60), width=2)

    for cx, cy, r in bc.PARTITION_HOLES:
        x = cx - bc.WALL
        y = cy - bc.WALL
        rr = r * s
        draw.ellipse([ox + x * s - rr, oy + (H - y) * s - rr,
                      ox + x * s + rr, oy + (H - y) * s + rr],
                     fill=(250, 251, 253), outline=(40, 95, 75), width=2)

    draw.text((ox, oy + H * s + 14),
              f"隔板 {W:.0f} × {H:.0f} × {bc.PARTITION_Z1-bc.PARTITION_Z0:.1f}",
              fill=INK, font=FONT_SM)
    draw.text((ox, oy + H * s + 34), "橙框=四角让位缺口（套过立柱）",
              fill=MUTED, font=FONT_TINY)
    draw.text((ox, oy + H * s + 52), "绿圈=4 个过线孔",
              fill=MUTED, font=FONT_TINY)


# ------------------------------------------------------------------ main


def main():
    load_fonts()
    W, H = 1150, 830
    img = Image.new("RGB", (W, H), (247, 248, 250))
    draw = ImageDraw.Draw(img)

    draw.text((36, 20), "KFlow Terminal 外壳（全部尺寸 ≤ 100mm）", fill=(28, 35, 43),
              font=FONT_LG)
    draw.text((36, 52),
              f"{bc.CASE_W:.0f} × {bc.CASE_H:.0f} × {bc.CASE_D:.1f} mm　"
              f"屏幕带板 58×100　ESP32-S3 75×35（无螺丝孔，口袋定位）",
              fill=MUTED, font=FONT_SM)

    s = 3.2
    draw_front(draw, 36, 118, s)
    draw_section(draw, 300, 140, 4.2)
    draw_interior(draw, 620, 118, s)
    draw_partition(draw, 900, 118, s)

    draw.text((36, H - 30),
              "未实测项：屏幕可视宽度、屏幕模块厚度、ESP32 板厚与 USB-C 所在面 —— 打印前请用卡尺核对",
              fill=WARN, font=FONT_TINY)

    out = os.path.join(HERE, "preview.png")
    img.save(out)
    print(f"已生成 {out}")


if __name__ == "__main__":
    main()
